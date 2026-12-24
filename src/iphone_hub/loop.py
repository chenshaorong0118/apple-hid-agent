from __future__ import annotations

import re
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable

from .brain import GeminiOCRBrain, OpenAIBrain, BrainReply, ParsedAction, is_high_risk
from .cache import ActionCache, TapStep, cache_veto, normalized_label
from .decisions import GeminiDecisionJev, JevOfficialDecisionClient, LunaDecisionJev
from .hid import HIDBackend
from .task_device import SimulatedInput
from .live_brain import GeminiFlashGridBrain, GeminiLiveBrain, LiveRetry, OpenAIGridBrain
from .screen import (
    MAX_FRAME_AGE_S, Frame, FrameTimeout, LiveJPEG, ScreenBackend, ScreenUnavailable, encode_jpeg,
    frames_changed, region_mad, require_live_screen, resize_to_width, verify_static_frame,
    wait_settled_jpeg,
)
from .telemetry import RunLogger
from .uitree import UITree, UITreeBuilder, annotate_som
from .loop_actions import LoopActions
from .loop_cache import LoopCache, _ObservedTap
from .loop_decisions import LoopDecisions, RepetitionGuard, _same_sig

# The extracted loop helpers resolve these dependencies through this module.
__all__ = [
    "AgentLoop", "LoopConfig", "PageChanged", "RepetitionGuard", "_same_sig", "_ineligible_target", "_ObservedTap",
    "MAX_FRAME_AGE_S", "LiveJPEG", "encode_jpeg", "frames_changed", "region_mad", "require_live_screen",
    "resize_to_width", "verify_static_frame", "wait_settled_jpeg", "annotate_som",
]


class PageChanged(ScreenUnavailable):
    """A proposal lost its visual reference before dispatch."""


@dataclass
class LoopConfig:
    max_steps: int = 20
    screen_width: int = 540
    safety_confirm: bool = True
    settle_timeout_s: float = 1.8
    open_pause_s: float = 0.55
    auto_orient: bool = True
    landscape_orient: int = 1
    action_cache_enabled: bool = False
    use_ocr: bool = True
    fast_settle: bool = False
    save_debug_frames: bool = False


def _ineligible_target(label: str) -> bool:
    return cache_veto(label, target=True) or is_high_risk(ParsedAction("tap", "tap"), normalized_label(label))


class AgentLoop(LoopActions, LoopCache, LoopDecisions):
    """Fast closed-loop iPhone/iPad agent: auto-orient -> background UITree -> Cloud Jev/planner -> Multi-DO."""

    def __init__(
        self,
        screen: ScreenBackend,
        hid: HIDBackend,
        brain: OpenAIBrain | GeminiOCRBrain | GeminiFlashGridBrain | OpenAIGridBrain | GeminiLiveBrain,
        tree_builder: UITreeBuilder | None,
        logger: RunLogger,
        cfg: LoopConfig | None = None,
        jev: LunaDecisionJev | GeminiDecisionJev | JevOfficialDecisionClient | None = None,
        stop_event: threading.Event | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        on_unknown: Callable[[], None] | None = None,
        confirm_fn: Callable[[ParsedAction, str], bool] | None = None,
    ) -> None:
        self.screen = screen
        self.hid = hid
        self._input = hid if callable(getattr(type(hid), "submit", None)) else SimulatedInput(hid, on_unknown)
        self._writes: list[dict[str, Any]] = []
        self._last_ack_ns = 0
        self.brain = brain
        self.tree_builder = tree_builder
        self.logger = logger
        self.cfg = cfg or LoopConfig()
        self.jev = jev
        self.stop_event = stop_event
        self.on_event = on_event
        self.confirm_fn = confirm_fn
        self.cache = ActionCache()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="uitree-prep") if self.cfg.use_ocr else None
        self._prep: tuple[Frame, Future[UITree]] | None = None
        self._known_orient: int | None = None
        self._generation: str | None = None
        self._tap_sent_ns: int | None = None

    def _emit(self, event: str, **payload: Any) -> None:
        if self.on_event is not None:
            try:
                self.on_event({"event": event, "ts": round(time.time(), 3), **payload})
            except Exception:
                pass

    def _is_stopped(self) -> bool:
        return self.stop_event is not None and self.stop_event.is_set()

    def run(self, goal: str) -> dict:
        plan: str | None = None
        history: list[str] = []
        consecutive_no_change = 0
        last_sig: tuple | None = None
        last_changed = True
        guard = RepetitionGuard()
        same_still_count = 0
        force_planner = False
        status = "max_steps"
        final_answer = ""

        # One run, one bounded evidence window. Replayed actions never train it.
        started = getattr(self.logger, "started_at", time.perf_counter())
        live = not self.cfg.use_ocr and getattr(self.brain, "live_only", False) is True
        submitted = False
        last_text = None
        last_tap_point = None
        last_type_point = None
        search_tapped = False
        search_field = re.compile(
            r"\bsearch\s+(?:field|bar|box|input)\b|\bsearch for a city or airport\b|"
            r"(?:搜索|搜尋|查找)(?:栏|框|欄|输入框)", re.I)
        recovered_text = None
        search_label = re.compile(r"\bsearch\b|搜索|搜尋|查找", re.I)
        retries = consecutive = 0
        sent_prefix: list[tuple] = []
        blocked_prefix: list[tuple] = []

        def identity(action):
            return self._action_sig(action, tree) or (action.kind, action.args.get("text"))

        def retry(cause, **details):
            nonlocal retries, consecutive, refresh
            retries += 1
            consecutive += 1
            refresh = True
            self.logger.log("live_retry", step=step_idx, attempt=consecutive,
                            model=self.brain.cfg.live_model, cause=cause, **details)
            if consecutive > 3 or retries > 10:
                raise ScreenUnavailable(f"Live recovery limit reached ({cause})")
            history.append(f"{cause}. No new input sent. Reassess the latest image. Never repeat a submission.")
            time.sleep(.15 * consecutive)

        def interrupt_batch(reason):
            nonlocal blocked_prefix
            if sent_prefix:
                self.logger.interrupted_batch = True
                self._observed("interrupted")
                blocked_prefix = sent_prefix.copy()
            if self.cfg.use_ocr or not batch_count or self._is_stopped():
                raise reason
            require_live_screen(self.screen, self._generation)
            self.logger.log("batch_interrupted", step=step_idx, completed=batch_count,
                            pending_kind=act.kind, reason=str(reason))
            history.append(f"Step {step_idx}: batch stopped before {act.kind} ({reason}). "
                           f"{batch_count} earlier action(s) already executed. "
                           "Do NOT replay them. Inspect the latest screen and continue.")

        first_ack = False
        enabled = self.cfg.use_ocr and self.cfg.action_cache_enabled is True
        self.cache.gap()
        pending: tuple[TapStep, ...] = ()
        settled = None
        refresh = False
        self._emit("start", run_id=self.logger.run_id, goal=goal)
        try:
            if not self._is_stopped() and not self._resume_static():
                self._generation = require_live_screen(self.screen).get("frame_generation", "0")
            step_idx = 0
            while step_idx - retries < self.cfg.max_steps:
                step_idx += 1
                if self._is_stopped():
                    status = "cancelled"
                    final_answer = "Stopped by user"
                    break

                if step_idx > 1 and self._resume_static():
                    pending = ()
                    refresh = True
                self.logger.counters["rounds"] += 1
                # Each candidate gets a normal round (including both guards and the
                # step budget), never a hidden batch of extra hardware operations.
                reply: BrainReply | None = None
                observed = None
                if pending:
                    if self.logger.counters["actions"] >= self.cfg.max_steps:
                        break
                    if settled is not None:
                        source = self._live()
                        observed = self._observe_tap(pending[0], source, self._pixels(source), previous=settled)
                    if observed is None:
                        self.cache.gap()
                        pending = ()
                        refresh = force_planner = True
                        history.append("Cache withheld; inspect the current screen and choose a new action.")
                    else:
                        pending = pending[1:]
                        frame, tree, reply = self._cache_reply(observed)
                replay = observed is not None
                if not replay:
                    if live and (drain := getattr(self.brain, "drain_pending", None)):
                        try:
                            drain()
                        except LiveRetry as exc:
                            retry("Live observation failed", **exc.details)
                            continue
                        except ValueError as exc:
                            raise ScreenUnavailable("Live proposal cancelled or conflicting") from exc
                        if self._is_stopped():
                            raise ScreenUnavailable("Stopped by user")
                    frame, tree = self._get_frame_and_tree(fresh=refresh)
                    refresh = False
                    require_live_screen(self.screen, self._generation)
                    if self._sync_orientation(frame):
                        frame, tree = self._get_frame_and_tree(fresh=True)
                if self.cfg.use_ocr:
                    self._save_before(frame, tree, step_idx)

                use_planner = (plan is None) or force_planner or (consecutive_no_change >= 2)
                force_planner = False

                if not replay and self.jev is not None and not use_planner and len(tree.elements) > 0:
                    reply, use_planner = self._decide_fast(goal, plan, history, tree, frame, step_idx)

                if self._is_stopped():
                    status = "cancelled"
                    final_answer = "Stopped by user"
                    break

                if reply is None:
                    if self._is_stopped():
                        raise ScreenUnavailable("Stopped by user")
                    try:
                        reply, frame_age_ms = self._decide_model(
                            goal, plan, history, tree, frame, use_planner, live, submitted, search_tapped,
                        )
                    except LiveRetry as exc:
                        if not live:
                            raise
                        retry("Live observation failed", **exc.details)
                        continue

                    self._record_model_metrics(reply, live, frame_age_ms)

                self._record_decision(reply, step_idx)
                if reply.plan:
                    plan = reply.plan

                if not reply.actions:
                    self.cache.gap()
                    self.logger.counters["errors"] += 1
                    history.append(f"Step {step_idx}: model returned no valid DO action")
                    consecutive_no_change += 1
                    continue

                # Never dispatch a model result against an expired still.
                # On OCR paths, a single safe navigation step may be re-authorized
                # against a freshly resumed frame only after strict pixel re-verification.
                reverified = False
                if self._resume_static():
                    pending = ()
                    fresh_frame = self._reverify_after_static(frame, reply, tree, step_idx)
                    if fresh_frame is None:
                        history.append("Static stream resumed. Previous proposal discarded, no action sent.")
                        refresh = True
                        continue
                    frame = fresh_frame
                    reverified = True
                if not self.cfg.use_ocr and self._is_stopped():
                    raise ScreenUnavailable("Stopped by user")
                first = reply.actions[0]
                if (live and first.kind == "type" and
                        (search_label.search(first.args.get("label", "")) or first.args.get("empty_focused_search"))):
                    if not search_tapped:
                        retry("Tap the Search field first. Type was NOT sent. Propose a tap labelled Search field now")
                        continue
                if live and last_text and any(
                        a.kind == "type" and a.args["text"] == last_text for a in reply.actions):
                    # An ACK confirms delivery to the device, not the field. Permit
                    # one correction after a new search tap and explicit visual evidence.
                    if (len(reply.actions) != 1 or not search_tapped
                            or not first.args.get("empty_focused_search")
                            or recovered_text == last_text):
                        retry("Input acknowledged. Verify text; only retry after focusing an empty search field")
                        continue
                    recovered_text = last_text
                    self.logger.log("search_refocused", step=step_idx)
                if submitted and (len(reply.actions) != 1 or first.kind not in {"done", "fail", "wait_change"}):
                    retry("Submission already acknowledged")
                    continue
                if live and first.kind in {"done", "fail"}:
                    try:
                        self._check_input(frame)
                    except PageChanged:
                        retry("Page changed")
                        continue
                if reply.actions[0].kind == "done":
                    if not self.cfg.use_ocr:
                        if not live:
                            self._check_input(frame)
                        self.logger.record_stage("visual_completion_ms", (time.perf_counter()-started)*1000)
                    status = "done"
                    final_answer = str(reply.actions[0].args.get("answer", ""))
                    break
                if reply.actions[0].kind == "fail":
                    status = "fail"
                    final_answer = str(reply.actions[0].args.get("reason", ""))
                    break

                # Re-planning may propose the interrupted sequence verbatim despite
                # the history warning. Never deliver its acknowledged prefix twice.
                if blocked_prefix and any(identity(a) in blocked_prefix for a in reply.actions):
                    raise ScreenUnavailable("Already acknowledged part of this batch. Repeated input withheld.")
                blocked_prefix.clear()
                sent_prefix.clear()
                first_sig = self._action_sig(reply.actions[0], tree)
                if guard.blocks(self, first_sig, last_sig, last_changed, live, frame, reply, step_idx, history):
                    pending = ()
                    refresh = replay
                    force_planner = True
                    continue

                if (enabled and not replay and not reverified and len(reply.actions) == 1
                        and reply.actions[0].kind in {"tap", "tap_id", "tap_text"}):
                    observed, safe = self._observe_model_tap(reply.actions[0], tree, frame)
                    if not safe:
                        self.cache.gap()
                        refresh = force_planner = True
                        history.append("Screen changed during OCR. No tap sent; inspect the new frame.")
                        continue
                if observed is None:
                    self.cache.gap()
                sent_ns = 0
                before_batch = frame
                batch_count = 0
                first_after = None
                condition_frame = None
                consumed = None
                for act in reply.actions:
                    if self._is_stopped():
                        status = "cancelled"
                        final_answer = "Stopped by user"
                        break
                    if act.kind in {"done", "fail"}:
                        break
                    if act.kind in {"wait_keyboard", "wait_change"}:
                        try:
                            condition_frame = self._wait_condition(
                                act, frame, sent_ns, live, batch_count, first_ack, started,
                            )
                            if condition_frame is None:
                                retry("No visible transition yet")
                                break
                            frame = condition_frame
                            self._check_input(frame)
                            self._observed("ready")
                        except PageChanged as exc:
                            interrupt_batch(exc)
                            condition_frame = None
                            break
                        finally:
                            if self.cfg.save_debug_frames and batch_count and first_after is None:
                                first_after = getattr(self.screen, "last_first_after", None)
                        history.append(f"Step {step_idx}: {act.kind} observed")
                        continue
                    if frame is consumed and act.kind != "wait":
                        # A checked keyboard continuation needs its own observation.
                        # A new coordinate proposal must be planned from the next frame.
                        if (act.kind != "key" or act.args.get("combo") != "enter"
                                or self._writes[-1]["action"] != "type"):
                            self.logger.interrupted_batch = True
                            blocked_prefix = sent_prefix.copy()
                            self._check_input()  # Do not replan or settle on a disconnected stream.
                            history.append("Previous input sent. Replan the remaining actions on the new screen.")
                            break
                        try:
                            self._check_input(frame)
                            latest = self.screen.grab(target_width=frame.bgr.shape[1])
                            self._require_followup(latest)
                            if (latest.bgr.shape != frame.bgr.shape
                                    or frames_changed(frame.bgr, latest.bgr, threshold=12)[0]):
                                raise PageChanged("Screen changed after text")
                            frame = latest
                            self._observed("ready")
                        except PageChanged as exc:
                            interrupt_batch(exc)
                            break
                    if not self.cfg.use_ocr:
                        if act.kind not in {"tap", "swipe", "home", "back", "type", "key"}:
                            raise ScreenUnavailable("Unexpected vision action")
                        if self.logger.counters["actions"] >= self.cfg.max_steps:
                            break
                        label = str(act.args.get("label", ""))
                        if is_high_risk(act, label) and not self._confirm_high_risk(act, label):
                            raise ScreenUnavailable("Blocked by safety_confirm")
                    condition_frame = None
                    # Taps check after the possibly blocking safety confirmation.
                    if act.kind not in {"tap_id", "tap_text", "tap", "tap_twice", "wait"}:
                        try:
                            self._check_input(frame)
                        except PageChanged as exc:
                            if live and not batch_count:
                                retry("Page changed")
                            else:
                                interrupt_batch(exc)
                            break
                    write_count = len(self._writes)
                    if observed is not None:
                        if not replay:
                            self._check_input(frame)
                        dispatch = self._dispatch_observed(observed)
                        if dispatch is None:
                            self.cache.gap()
                            pending = ()
                            refresh = force_planner = True
                            history.append("Screen changed during OCR. No tap sent; inspect the new frame.")
                            break
                        ok, sent_ns = dispatch
                        point = observed.target
                        desc = f"{'Cached ' if replay else ''}tap {point.x} {point.y}"
                    else:
                        dispatch_ns = time.time_ns()
                        self._tap_sent_ns = None
                        try:
                            ok, desc, _ = self._execute_one(act, tree, frame)
                            if not ok and any(step["ok"] for step in self._writes[write_count:]):
                                self.logger.interrupted_batch = True
                        except (FrameTimeout, ScreenUnavailable) as exc:
                            if any(step["ok"] for step in self._writes[write_count:]):
                                self.logger.interrupted_batch = True
                                raise
                            if not isinstance(exc, PageChanged):
                                raise
                            if live and not batch_count and act.kind == "tap":
                                retry("Page changed")
                            else:
                                interrupt_batch(exc)
                            break
                        if live and ok:
                            consecutive = 0
                            search_tapped = act.kind == "tap" and bool(search_field.search(label))
                            if act.kind == "tap":
                                tap_pt = (int(act.args.get("x", -1)), int(act.args.get("y", -1)))
                                if (last_text is not None and last_type_point is not None and tap_pt[0] >= 0
                                        and (abs(tap_pt[0] - last_type_point[0]) > 30
                                             or abs(tap_pt[1] - last_type_point[1]) > 30)):
                                    last_text = None
                                    recovered_text = None
                                last_tap_point = tap_pt if tap_pt[0] >= 0 else None
                            elif act.kind == "type":
                                last_text = act.args["text"]
                                last_type_point = last_tap_point
                            elif act.kind in {"home", "back", "key"}:
                                last_text = None
                                last_type_point = None
                            if act.kind == "tap" and re.search(
                                    r"(?:提交|发布|发表)(?:好评|评价|评论)|^(?:提交|发布|发表|submit|publish)$|"
                                    r"(?:submit|post|publish) (?:a )?review",
                                    label, re.I):
                                submitted = True
                        sent_ns = self._tap_sent_ns or dispatch_ns
                        if not self.cfg.use_ocr and ok:
                            if not first_ack:
                                first_ack = True
                                elapsed = (time.perf_counter()-started)*1000
                                self.logger.record_stage("first_action_ms", elapsed-(time.time_ns()-sent_ns)/1e6)
                                self.logger.record_stage("first_action_ack_ms", elapsed)
                            if batch_count:
                                self.logger.counters["batch_saved_calls"] = self.logger.counters.get("batch_saved_calls", 0)+1
                            batch_count += 1
                    if len(self._writes) > write_count:
                        consumed = frame
                        if ok:
                            sent_prefix.append(identity(act))
                    self.logger.counters["actions"] += 1
                    history.append(f"Step {step_idx}: {desc} ({'ok' if ok else 'err'})")
                    self._emit("action", step=step_idx, desc="type" if act.kind == "type" else desc, ok=ok)
                    if not ok:
                        self.cache.gap()
                        pending = ()
                        refresh = force_planner = observed is not None
                        self.logger.counters["errors"] += 1
                        if not self.cfg.use_ocr:
                            raise ScreenUnavailable("HID rejected or outcome uncertain; no replay")
                        break

                if status == "cancelled":
                    break

                if refresh:
                    continue  # Do not reuse the stale prep or run a second action.
                after, changed, settled = self._settle_batch(
                    observed, sent_ns, condition_frame, before_batch, live, batch_count,
                    first_ack, started, step_idx, history, settled, first_after, reply.sent_jpeg,
                )

                self._observed("ready")
                if changed:
                    consecutive_no_change = 0
                    same_still_count = 0
                    last_changed = True
                    last_sig = first_sig
                    if replay:
                        self.logger.counters["cache_hits"] += 1
                    elif observed is not None:
                        target = observed.target
                        self.cache.add(target.label, target.x, target.y)
                        pending = self.cache.steps(target.label)
                        if pending:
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
                    pending = ()
                    refresh = force_planner = replay
                    if same_still_count >= 3:
                        status = "stalled"
                        final_answer = f"Stopped early: `{reply.actions[0].raw}` left the screen unchanged 3 times in a row."
                        break

                if not pending and not refresh:
                    self._start_prep(after)
        except (ScreenUnavailable, FrameTimeout) as exc:
            self._observed("timeout" if isinstance(exc, FrameTimeout) else "interrupted")
            status = "cancelled" if self._is_stopped() else "interrupted"
            final_answer = str(exc)
        except Exception as exc:
            status = "error"
            final_answer = type(exc).__name__
            raise
        finally:
            self.cache.gap()
            if self._pool is not None:
                self._pool.shutdown(wait=False)
            if hasattr(self.brain, "close"):
                try:
                    self.brain.close()
                except Exception:
                    self.logger.log("vision_close_failed")
            self.logger.writes = self._writes
            summary = self.logger.finalize(status=status, answer=final_answer)
            self._emit("finished", status=status, answer=final_answer, summary=summary)
        return summary
