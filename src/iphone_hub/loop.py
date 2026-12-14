from __future__ import annotations

import sys
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable

from .brain import OpenAIBrain, BrainReply, ParsedAction, is_high_risk
from .cache import ActionCache
from .decisions import LunaDecisionJev
from .hid import HIDBackend
from .screen import Frame, FrameTimeout, ScreenBackend, ScreenUnavailable, encode_jpeg, frames_changed, require_live_screen
from .telemetry import RunLogger
from .uitree import UITree, UITreeBuilder, annotate_som


@dataclass
class LoopConfig:
    max_steps: int = 20
    screen_width: int = 540
    safety_confirm: bool = True
    settle_timeout_s: float = 1.8
    open_pause_s: float = 0.55
    auto_orient: bool = True
    landscape_orient: int = 1


def _same_sig(a: tuple | None, b: tuple | None) -> bool:
    if a is None or b is None or a[0] != b[0]:
        return False
    if a[0] == "tap":
        return abs(a[1] - b[1]) <= 35 and abs(a[2] - b[2]) <= 35
    if a[0] == "swipe":
        return all(abs(a[i] - b[i]) <= 50 for i in range(1, 5))
    return a == b


class AgentLoop:
    """Fast closed-loop iPhone/iPad agent: auto-orient -> background UITree -> Cloud Jev/planner -> Multi-DO."""

    def __init__(
        self,
        screen: ScreenBackend,
        hid: HIDBackend,
        brain: OpenAIBrain,
        tree_builder: UITreeBuilder,
        logger: RunLogger,
        cfg: LoopConfig | None = None,
        jev: LunaDecisionJev | None = None,
        stop_event: threading.Event | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        confirm_fn: Callable[[ParsedAction, str], bool] | None = None,
    ) -> None:
        self.screen = screen
        self.hid = hid
        self.brain = brain
        self.tree_builder = tree_builder
        self.logger = logger
        self.cfg = cfg or LoopConfig()
        self.jev = jev
        self.stop_event = stop_event
        self.on_event = on_event
        self.confirm_fn = confirm_fn
        self.cache = ActionCache()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="uitree-prep")
        self._prep: tuple[Frame, Future[UITree]] | None = None
        self._known_orient: int | None = None
        self._generation: str | None = None

    def _emit(self, event: str, **payload: Any) -> None:
        if self.on_event is not None:
            try:
                self.on_event({"event": event, "ts": round(time.time(), 3), **payload})
            except Exception:
                pass

    def _is_stopped(self) -> bool:
        return self.stop_event is not None and self.stop_event.is_set()

    def _check_input(self, reference: Frame | None = None, *, threshold: float = 12) -> None:
        if reference is not None:
            current = self.screen.grab(target_width=reference.bgr.shape[1])
            if (reference.bgr.shape != current.bgr.shape or
                    frames_changed(reference.bgr, current.bgr, threshold=threshold)[0]):
                raise ScreenUnavailable("识别期间画面已改变，已停止旧指令。请确认屏幕后重试。")
        require_live_screen(self.screen, self._generation)
        if self._is_stopped():
            raise ScreenUnavailable("Stopped by user")

    def _sync_orientation(self, frame: Frame) -> None:
        """Auto-match ESP32-S3 touch orientation (0 portrait vs landscape_orient) to live AirPlay aspect ratio."""
        if not self.cfg.auto_orient:
            return
        h, w = frame.bgr.shape[:2]
        want_landscape = w > h
        if self._known_orient is None:
            try:
                info = self.hid.status_info()
                self._known_orient = info.get("orient")
            except Exception:
                return
        if self._known_orient is None:
            return
        is_landscape = self._known_orient in (1, 3)
        if want_landscape and not is_landscape:
            target = int(self.cfg.landscape_orient) % 4
            if target not in (1, 3):
                target = 1
            self._check_input(frame)
            res = self.hid.set_orient(target)
            if res.ok:
                self._known_orient = target
                self.logger.log("auto_orient", frame_w=w, frame_h=h, orient=target)
                self._emit("auto_orient", frame_w=w, frame_h=h, orient=target)
        elif not want_landscape and is_landscape:
            self._check_input(frame)
            res = self.hid.set_orient(0)
            if res.ok:
                self._known_orient = 0
                self.logger.log("auto_orient", frame_w=w, frame_h=h, orient=0)
                self._emit("auto_orient", frame_w=w, frame_h=h, orient=0)

    def _start_prep(self, frame: Frame) -> None:
        self._prep = (frame, self._pool.submit(self.tree_builder.build, frame.bgr))

    def _record_tree(self, tree: UITree) -> None:
        if tree.cached:
            self.logger.counters["uitree_cache_hits"] = self.logger.counters.get("uitree_cache_hits", 0) + 1
        self.logger.record_stage("uitree_ocr", tree.ocr_ms, elements=len(tree.elements), cached=tree.cached)
        self.logger.record_stage("uitree_cv", tree.cv_ms, cached=tree.cached)
        self.logger.record_stage("uitree_total", tree.total_ms, cached=tree.cached)

    def _get_frame_and_tree(self) -> tuple[Frame, UITree]:
        if self._prep is not None:
            frame, fut = self._prep
            self._prep = None
            tree = fut.result()
            self._record_tree(tree)
            return frame, tree
        frame = self.screen.grab(target_width=self.cfg.screen_width)
        self.logger.record_stage("frame_capture", frame.capture_ms)
        tree = self.tree_builder.build(frame.bgr)
        self._record_tree(tree)
        return frame, tree

    def _resolve_target(self, act: ParsedAction, tree: UITree) -> tuple[tuple[int, int] | None, str, str | None]:
        if act.kind == "tap_id":
            elem = tree.by_id(int(act.args["id"]))
            if not elem:
                return None, "", f"element #{act.args['id']} not found"
            return (elem.cx, elem.cy), elem.label, None
        if act.kind == "tap_text":
            target = str(act.args["text"])
            status, pairs = tree.find_text_elements(target)
            if status == "at":
                return pairs[0][1], target, None
            if status == "several":
                locs = ", ".join(f"#{e.id} at ({spot[0]}, {spot[1]})" for e, spot in pairs)
                return None, target, f'"{target}" found in several places: {locs} (pick one by tap #ID or tap X Y)'
            return None, target, f'"{target}" not visible on screen'
        if act.kind in {"tap", "tap_twice"}:
            return (int(act.args["x"]), int(act.args["y"])), "", None
        return None, "", None

    def _action_sig(self, act: ParsedAction, tree: UITree) -> tuple | None:
        if act.kind in {"tap_id", "tap_text", "tap", "tap_twice"}:
            spot, _, err = self._resolve_target(act, tree)
            if spot and not err:
                return ("tap", spot[0], spot[1])
            return None
        if act.kind == "back":
            return ("back",)
        if act.kind == "key":
            return ("key", str(act.args.get("combo", "")).lower())
        if act.kind == "open":
            return ("open", str(act.args.get("app", "")).strip().lower())
        if act.kind == "swipe":
            return (
                "swipe",
                int(act.args["x1"]),
                int(act.args["y1"]),
                int(act.args["x2"]),
                int(act.args["y2"]),
            )
        return None

    def _confirm_high_risk(self, act: ParsedAction, label: str) -> bool:
        if self.confirm_fn is not None:
            return bool(self.confirm_fn(act, label))
        if not sys.stdin.isatty():
            # Never hang headless/web runs on stdin; block high-risk action by default.
            return False
        ans = input(f"[SAFETY] Confirm high-risk tap ({act.raw} / '{label}')? [y/N]: ").strip().lower()
        return ans == "y"

    def _open_app(self, app_name: str) -> tuple[bool, str]:
        """Code-driven Spotlight app launcher adapted from esp32-iphone-agent AppOpener.swift."""
        t0 = time.perf_counter()
        pause = self.cfg.open_pause_s
        self._check_input()
        r_home = self.hid.home()
        if not r_home.ok:
            return False, f"open {app_name} -> home failed"
        if pause > 0:
            time.sleep(pause)
        self._check_input()
        r_spot = self.hid.key("cmd+space")
        if not r_spot.ok:
            return False, f"open {app_name} -> Spotlight shortcut failed"
        if pause > 0:
            time.sleep(pause)
        self._check_input()
        r_type = self.hid.type_text(app_name)
        if not r_type.ok:
            return False, f"open {app_name} -> type failed"
        if pause > 0:
            time.sleep(pause * 1.2)

        spot_frame = self.screen.grab(target_width=self.cfg.screen_width)
        # Never trust a cached search field or Safari suggestion as the Top Hit.
        spot_tree = self.tree_builder.build(spot_frame.bgr, use_cache=False)
        hits = [e for e in spot_tree.elements
                if 140 < e.cy < 250 and e.label.strip().casefold() == app_name.strip().casefold()]
        if len(hits) != 1:
            self.logger.record_stage("open_app", (time.perf_counter() - t0) * 1000,
                                     app=app_name, via="unconfirmed")
            return False, f"open {app_name}: no unique Top Hit. Check the app's display language."
        elem = hits[0]
        self._check_input(spot_frame, threshold=8)
        result = self.hid.tap(elem.cx, elem.cy)
        if not result.ok:
            return False, f"open {app_name}: tap failed"
        tapped_info = f"tapped #{elem.id} at {elem.cx} {elem.cy}"
        if pause > 0:
            time.sleep(0.85)

        ms = (time.perf_counter() - t0) * 1000.0
        self.logger.record_stage("open_app", ms, app=app_name, via=tapped_info)
        return True, f"open {app_name} ({tapped_info})"

    def _find_text(self, target: str, cur_tree: UITree) -> tuple[bool, str]:
        """Scroll down up to 5 times until target text appears, mirroring esp32-iphone-agent find."""
        status, pairs = cur_tree.find_text_elements(target)
        if status != "none":
            locs = ", ".join(f"#{e.id} at ({s[0]}, {s[1]})" for e, s in pairs)
            return True, f'find "{target}" -> already visible: {locs}'
        prev_frame = self.screen.grab(target_width=self.cfg.screen_width)
        for attempt in range(1, 6):
            if self._is_stopped():
                return False, f'find "{target}" -> cancelled'
            self._check_input(prev_frame)
            self.hid.swipe(500, 720, 500, 320)
            after = self.screen.wait_settled(timeout_s=self.cfg.settle_timeout_s)
            tree = self.tree_builder.build(after.bgr)
            status, pairs = tree.find_text_elements(target)
            if status != "none":
                locs = ", ".join(f"#{e.id} at ({s[0]}, {s[1]})" for e, s in pairs)
                return True, f'find "{target}" -> found after {attempt} scroll(s): {locs}'
            changed, _ = frames_changed(prev_frame.bgr, after.bgr)
            prev_frame = after
            if not changed:
                return True, f'find "{target}" -> reached end of list, not found'
        return True, f'find "{target}" -> not found after 5 scrolls'

    def _execute_one(self, act: ParsedAction, tree: UITree, frame: Frame) -> tuple[bool, str, str]:
        """Returns (ok, summary_text, tapped_label)."""
        if act.kind == "open":
            ok, desc = self._open_app(str(act.args["app"]))
            return ok, desc, ""

        if act.kind == "find":
            ok, desc = self._find_text(str(act.args["text"]), tree)
            return ok, desc, ""

        if act.kind in {"tap_id", "tap_text", "tap", "tap_twice"}:
            spot, label, err = self._resolve_target(act, tree)
            if err or spot is None:
                return False, f"{act.raw} -> skipped ({err})", ""
            if self.cfg.safety_confirm and is_high_risk(act, label):
                self.logger.log("safety_pause", action=act.raw, label=label)
                if not self._confirm_high_risk(act, label):
                    return False, f"{act.raw} -> blocked by safety_confirm", ""
            self._check_input(frame)
            res = self.hid.tap(spot[0], spot[1])
            self.logger.record_stage("hid_act", res.rtt_ms, cmd=res.cmd, ok=res.ok)
            if act.kind == "tap_twice" and res.ok:
                time.sleep(0.12)
                self._check_input(frame)
                res = self.hid.tap(spot[0], spot[1])
                self.logger.record_stage("hid_act", res.rtt_ms, cmd=res.cmd, ok=res.ok)
            return res.ok, f"tap {spot[0]} {spot[1]} ({label or 'coord'})", label

        if act.kind == "hold":
            res = self.hid.hold(int(act.args["x"]), int(act.args["y"]), int(act.args["ms"]))
            self.logger.record_stage("hid_act", res.rtt_ms, cmd=res.cmd, ok=res.ok)
            return res.ok, act.raw, ""

        if act.kind == "swipe":
            res = self.hid.swipe(
                int(act.args["x1"]), int(act.args["y1"]), int(act.args["x2"]), int(act.args["y2"])
            )
            self.logger.record_stage("hid_act", res.rtt_ms, cmd=res.cmd, ok=res.ok)
            return res.ok, act.raw, ""

        if act.kind == "pinch":
            res = self.hid.pinch(
                int(act.args["cx"]), int(act.args["cy"]), int(act.args["r1"]), int(act.args["r2"])
            )
            self.logger.record_stage("hid_act", res.rtt_ms, cmd=res.cmd, ok=res.ok)
            return res.ok, act.raw, ""

        if act.kind == "type":
            res = self.hid.type_text(str(act.args["text"]))
            self.logger.record_stage("hid_act", res.rtt_ms, cmd="type", ok=res.ok)
            return res.ok, f'type "{act.args["text"]}"', ""

        if act.kind == "clear":
            res = self.hid.clear()
            self.logger.record_stage("hid_act", res.rtt_ms, cmd="clear", ok=res.ok)
            return res.ok, "clear", ""

        if act.kind == "key":
            res = self.hid.key(str(act.args["combo"]))
            self.logger.record_stage("hid_act", res.rtt_ms, cmd=res.cmd, ok=res.ok)
            return res.ok, act.raw, ""

        if act.kind == "home":
            res = self.hid.home()
            self.logger.record_stage("hid_act", res.rtt_ms, cmd="home", ok=res.ok)
            return res.ok, "home", ""

        if act.kind == "back":
            res = self.hid.back()
            self.logger.record_stage("hid_act", res.rtt_ms, cmd="back", ok=res.ok)
            return res.ok, "back", ""

        if act.kind == "wait":
            secs = float(act.args["seconds"])
            time.sleep(secs)
            self.logger.record_stage("wait", secs * 1000.0)
            return True, f"wait {secs}s", ""

        return False, f"unsupported: {act.raw}", ""

    def run(self, goal: str) -> dict:
        plan: str | None = None
        history: list[str] = []
        consecutive_no_change = 0
        last_sig: tuple | None = None
        last_changed = True
        blocked_last_round = False
        same_still_count = 0
        recent_sigs: list[tuple] = []
        force_planner = False
        status = "max_steps"
        final_answer = ""

        self._emit("start", run_id=self.logger.run_id, goal=goal)
        try:
            if not self._is_stopped():
                self._generation = require_live_screen(self.screen).get("frame_generation", "0")
            for step_idx in range(1, self.cfg.max_steps + 1):
                if self._is_stopped():
                    status = "cancelled"
                    final_answer = "Stopped by user"
                    break

                self.logger.counters["rounds"] += 1
                frame, tree = self._get_frame_and_tree()
                require_live_screen(self.screen, self._generation)
                self._sync_orientation(frame)
                som_jpeg = encode_jpeg(annotate_som(frame.bgr, tree), quality=82)
                self.logger.save_step_artifact(step_idx, "before.jpg", frame.jpeg)
                self.logger.save_step_artifact(step_idx, "som.jpg", som_jpeg)
                self.logger.save_step_artifact(step_idx, "tree.txt", tree.listing())

                use_planner = (plan is None) or force_planner or (consecutive_no_change >= 2)
                force_planner = False

                reply: BrainReply | None = None
                if self.jev is not None and not use_planner and len(tree.elements) > 0:
                    try:
                        dres = self.jev.decide_fast(
                            goal=goal,
                            plan=plan,
                            history=history,
                            tree=tree,
                            jpeg_bytes=frame.jpeg,
                        )
                        jev_act = self.jev.to_action(dres, allow_done=(self.logger.counters["actions"] > 0))
                        accepted = jev_act is not None
                        self.logger.record_stage(
                            "jev_decision",
                            dres.ms,
                            choice=dres.choice,
                            confidence=dres.confidence,
                            goal_prob=dres.goal_prob,
                            accepted=accepted,
                            top=dres.top_probs,
                        )
                        self.logger.record_tokens(dres.input_tokens, 0)
                        self._emit(
                            "jev",
                            step=step_idx,
                            ms=dres.ms,
                            choice=dres.choice,
                            confidence=dres.confidence,
                            goal_prob=dres.goal_prob,
                            accepted=accepted,
                        )
                        if accepted and jev_act is not None:
                            self.logger.counters["jev_hits"] = self.logger.counters.get("jev_hits", 0) + 1
                            reply = BrainReply(
                                model=f"{self.jev.model}:decisions",
                                raw_text=f"DO: {jev_act.raw}",
                                think=f"Jev Decisions ({dres.ms}ms, conf={dres.confidence}, goal_prob={dres.goal_prob}): {jev_act.raw}",
                                plan=None,
                                actions=[jev_act],
                                total_ms=dres.ms,
                                prompt_tokens=dres.input_tokens,
                                completion_tokens=0,
                            )
                        else:
                            self.logger.counters["jev_escalations"] = self.logger.counters.get("jev_escalations", 0) + 1
                            use_planner = True
                    except Exception as exc:
                        self.logger.log("jev_error", step=step_idx, error=str(exc))

                if self._is_stopped():
                    status = "cancelled"
                    final_answer = "Stopped by user"
                    break

                if reply is None:
                    reply = self.brain.decide(
                        goal=goal,
                        plan=plan,
                        history=history,
                        tree_listing=tree.listing(),
                        jpeg_bytes=frame.jpeg,
                        use_planner=use_planner,
                    )
                    self.logger.record_stage("llm_call", reply.total_ms, model=reply.model, actions=len(reply.actions))
                    self.logger.record_tokens(reply.prompt_tokens, reply.completion_tokens)

                self.logger.log("decision", step=step_idx, model=reply.model, think=reply.think, do=[a.raw for a in reply.actions])
                self._emit(
                    "decision",
                    step=step_idx,
                    model=reply.model,
                    ms=reply.total_ms,
                    think=reply.think,
                    actions=[a.raw for a in reply.actions],
                )
                if reply.plan:
                    plan = reply.plan

                if not reply.actions:
                    self.logger.counters["errors"] += 1
                    history.append(f"Step {step_idx}: model returned no valid DO action")
                    consecutive_no_change += 1
                    continue

                if reply.actions[0].kind == "done":
                    status = "done"
                    final_answer = str(reply.actions[0].args.get("answer", ""))
                    break
                if reply.actions[0].kind == "fail":
                    status = "fail"
                    final_answer = str(reply.actions[0].args.get("reason", ""))
                    break

                # RepeatGuard
                first_sig = self._action_sig(reply.actions[0], tree)
                if not last_changed and _same_sig(first_sig, last_sig) and not blocked_last_round:
                    blocked_last_round = True
                    force_planner = True
                    self.logger.counters["blocked_repeats"] = self.logger.counters.get("blocked_repeats", 0) + 1
                    msg = (
                        f"Step {step_idx}: Not done (RepeatGuard): the same `{reply.actions[0].raw}` "
                        "just left the screen unchanged. Choose a DIFFERENT element (#ID/coords), scroll/find, back, or open APP."
                    )
                    history.append(msg)
                    self.logger.log("repeat_guard", step=step_idx, action=reply.actions[0].raw)
                    self._emit("guard", kind="repeat_guard", step=step_idx, action=reply.actions[0].raw)
                    continue

                # LoopGuard (A -> B -> A -> B)
                if (
                    first_sig is not None
                    and not blocked_last_round
                    and len(recent_sigs) >= 3
                    and _same_sig(recent_sigs[-3], recent_sigs[-1])
                    and _same_sig(recent_sigs[-2], first_sig)
                    and not _same_sig(recent_sigs[-2], recent_sigs[-1])
                ):
                    blocked_last_round = True
                    force_planner = True
                    self.logger.counters["blocked_loops"] = self.logger.counters.get("blocked_loops", 0) + 1
                    msg = (
                        f"Step {step_idx}: Not done (LoopGuard): `{reply.actions[0].raw}` would ping-pong A -> B -> A -> B "
                        "without progress. Do NOT tap those two spots again; inspect the screenshot and Screen elements list and pick a completely different element or route."
                    )
                    history.append(msg)
                    self.logger.log("loop_guard", step=step_idx, action=reply.actions[0].raw)
                    self._emit("guard", kind="loop_guard", step=step_idx, action=reply.actions[0].raw)
                    continue

                blocked_last_round = False
                if first_sig is not None:
                    recent_sigs.append(first_sig)
                    if len(recent_sigs) > 6:
                        recent_sigs.pop(0)

                last_label = ""
                last_spot: tuple[int, int] | None = None
                for act in reply.actions:
                    if self._is_stopped():
                        status = "cancelled"
                        final_answer = "Stopped by user"
                        break
                    if act.kind in {"done", "fail"}:
                        break
                    # Taps check after the possibly blocking safety confirmation.
                    if act.kind not in {"tap_id", "tap_text", "tap", "tap_twice", "wait"}:
                        self._check_input(frame)
                    ok, desc, label = self._execute_one(act, tree, frame)
                    self.logger.counters["actions"] += 1
                    history.append(f"Step {step_idx}: {desc} ({'ok' if ok else 'err'})")
                    self._emit("action", step=step_idx, desc=desc, ok=ok)
                    if ok and label:
                        last_label = label
                        spot, _, _ = self._resolve_target(act, tree)
                        last_spot = spot
                    if not ok:
                        self.logger.counters["errors"] += 1
                        break

                if status == "cancelled":
                    break

                t_settle0 = time.perf_counter()
                after = self.screen.wait_settled(timeout_s=self.cfg.settle_timeout_s)
                self.logger.record_stage("settle", (time.perf_counter() - t_settle0) * 1000.0)
                changed, mad = frames_changed(frame.bgr, after.bgr)
                self.logger.save_step_artifact(step_idx, "after.jpg", after.jpeg)
                history[-1] += f" -> screen {'changed' if changed else 'did NOT change'} (mad={mad})"
                self._emit("settled", step=step_idx, changed=changed, mad=mad)

                if changed:
                    consecutive_no_change = 0
                    same_still_count = 0
                    last_changed = True
                    last_sig = first_sig
                    if last_label and last_spot:
                        self.cache.add(last_label, last_spot[0], last_spot[1])
                        after = self._try_cached_tail(last_label, after, history)
                    else:
                        self.cache.gap()
                else:
                    consecutive_no_change += 1
                    if _same_sig(first_sig, last_sig):
                        same_still_count += 1
                    else:
                        same_still_count = 1
                    last_changed = False
                    last_sig = first_sig
                    self.cache.gap()
                    if same_still_count >= 3:
                        status = "stalled"
                        final_answer = f"Stopped early: `{reply.actions[0].raw}` left the screen unchanged 3 times in a row."
                        break

                self._start_prep(after)
        except (ScreenUnavailable, FrameTimeout) as exc:
            status = "cancelled" if self._is_stopped() else "interrupted"
            final_answer = str(exc)
        finally:
            self._pool.shutdown(wait=False)
            summary = self.logger.finalize(status=status, answer=final_answer)
            self._emit("finished", status=status, answer=final_answer, summary=summary)
        return summary

    def _try_cached_tail(self, anchor: str, cur_frame: Frame, history: list[str]) -> Frame:
        tail = self.cache.tail(anchor)
        if not tail:
            return cur_frame
        for next_label in tail:
            if self._is_stopped():
                return cur_frame
            tree = self.tree_builder.build(cur_frame.bgr)
            labels = [e.label for e in tree.elements if e.label]
            if ActionCache.has_payment_words(labels):
                self.cache.gap()
                return cur_frame
            status, pairs = tree.find_text_elements(next_label)
            if status != "at":
                self.cache.gap()
                return cur_frame
            elem, spot = pairs[0]
            action = ParsedAction("tap_text", f'tap "{next_label}"')
            if self.cfg.safety_confirm and is_high_risk(action, elem.label):
                self.cache.gap()
                return cur_frame
            self._check_input(cur_frame)
            res = self.hid.tap(spot[0], spot[1])
            if not res.ok:
                self.cache.gap()
                return cur_frame
            self.logger.counters["cache_hits"] += 1
            self.logger.record_stage("cache_tap", res.rtt_ms, label=next_label)
            cur_frame = self.screen.wait_settled(timeout_s=self.cfg.settle_timeout_s)
            history.append(f'Cached tap "{next_label}" at {spot[0]} {spot[1]}')
            self.cache.add(next_label, spot[0], spot[1])
        return cur_frame
