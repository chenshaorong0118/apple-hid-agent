"""Screen readiness, HID actions and visual settling for AgentLoop."""

from __future__ import annotations

import sys
import time

import cv2

from .brain import ParsedAction
from .screen import Frame
from .uitree import UITree


_REVERIFY_SAFE_KINDS = frozenset({"tap", "tap_id", "tap_text", "swipe", "back", "home"})


class LoopActions:
    def _resume_static(self):
        if not hasattr(self.screen, "wait_live_again"):
            return False
        state = self.screen.status()
        if state.get("frame_state") != "stale" or not state.get("airplay_connected"):
            return False
        start = time.perf_counter()
        # Drop stale background prep and cache state before waiting on a new generation.
        self._prep = None
        self.cache.gap()
        # A suspended turn can outlive the Live socket deadline. Discard
        # that session before re-planning, including any queued tool output.
        if getattr(self.brain, "early", False) is True:
            self.brain.close()
        self._generation = self.screen.wait_live_again(cancelled=self._is_stopped)
        self.logger.record_stage("static_wait_ms", (time.perf_counter()-start)*1000)
        return True

    def _reverify_after_static(self, frame: Frame, reply, tree: UITree, step_idx: int) -> Frame | None:
        """Re-authorize a single safe OCR navigation action on a freshly resumed frame."""
        from . import loop

        if not self.cfg.use_ocr or self._is_stopped() or len(reply.actions) != 1:
            return None
        act = reply.actions[0]
        if act.kind not in _REVERIFY_SAFE_KINDS:
            return None

        target_norm: tuple[int, int] | None = None
        if act.kind in {"tap", "tap_id", "tap_text"}:
            spot, label, err = self._resolve_target(act, tree)
            if err or spot is None or loop.is_high_risk(act, label):
                return None
            target_norm = spot
        elif loop.is_high_risk(act, ""):
            return None

        started = time.perf_counter()
        fresh = self.screen.grab(target_width=frame.bgr.shape[1])
        loop.require_live_screen(self.screen, self._generation)
        if self._is_stopped():
            raise loop.ScreenUnavailable("Stopped by user")
        ok, metrics = loop.verify_static_frame(frame.bgr, fresh.bgr, target_norm=target_norm)
        self.logger.record_stage("reverify_ms", (time.perf_counter() - started) * 1000.0)
        if ok:
            self.logger.log("static_reverified", step=step_idx, ok=True, action=act.kind, **metrics)
            return fresh
        self.logger.log("static_reverify_rejected", step=step_idx, ok=False, action=act.kind, **metrics)
        return None

    def _check_input(self, reference: Frame | None = None, *, threshold: float = 12) -> None:
        from . import loop

        started = time.perf_counter()
        if reference is not None:
            grab = getattr(self.screen, "grab_for_check", self.screen.grab)
            current = grab(target_width=reference.bgr.shape[1])
            if reference.bgr.shape != current.bgr.shape:
                raise loop.ScreenUnavailable("Screen size changed")
            if loop.frames_changed(reference.bgr, current.bgr, threshold=threshold)[0]:
                loop.require_live_screen(self.screen, self._generation)
                raise loop.PageChanged("识别期间画面已改变，已停止旧指令。请确认屏幕后重试。")
        loop.require_live_screen(self.screen, self._generation)
        self.logger.record_stage("guard_check_ms", (time.perf_counter()-started)*1000)
        if self._is_stopped():
            raise loop.ScreenUnavailable("Stopped by user")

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
        is_landscape = self._known_orient in (1, 2)
        if want_landscape and not is_landscape:
            target = int(self.cfg.landscape_orient) % 4
            if target not in (1, 2):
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
            return (int(act.args["x"]), int(act.args["y"])), str(act.args.get("label", "")), None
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

    def _settle(self, after_ns=0):
        if self.cfg.fast_settle:
            return self.screen.wait_fast(timeout_s=self.cfg.settle_timeout_s,
                                         target_width=self.cfg.screen_width, after_ns=after_ns)
        return self.screen.wait_settled(timeout_s=self.cfg.settle_timeout_s)

    def _open_app(self, app_name: str) -> tuple[bool, str]:
        """Code-driven Spotlight app launcher adapted from esp32-iphone-agent AppOpener.swift."""
        t0 = time.perf_counter()
        pause = self.cfg.open_pause_s
        self._check_input()
        r_home = self.hid.home()
        self._record_hid(r_home, "home")
        if not r_home.ok:
            return False, f"open {app_name} -> home failed"
        if self.cfg.fast_settle:
            self._settle()
        elif pause > 0:
            time.sleep(pause)
        self._check_input()
        sent = time.time_ns()
        r_spot = self.hid.key("cmd+space")
        self._record_hid(r_spot, "key cmd+space")
        if not r_spot.ok:
            return False, f"open {app_name} -> Spotlight shortcut failed"
        if self.cfg.fast_settle:
            self._settle(sent)
        elif pause > 0:
            time.sleep(pause)
        self._check_input()
        sent = time.time_ns()
        r_type = self.hid.type_text(app_name)
        self._record_hid(r_type, "type")
        if not r_type.ok:
            return False, f"open {app_name} -> type failed"
        if self.cfg.fast_settle:
            spot_frame = self._settle(sent)
        else:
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
        self._record_hid(result, "tap")
        if not result.ok:
            return False, f"open {app_name}: tap failed"
        tapped_info = f"tapped #{elem.id} at {elem.cx} {elem.cy}"
        if not self.cfg.fast_settle and pause > 0:
            time.sleep(0.85)

        ms = (time.perf_counter() - t0) * 1000.0
        self.logger.record_stage("open_app", ms, app=app_name, via=tapped_info)
        return True, f"open {app_name} ({tapped_info})"

    def _find_text(self, target: str, cur_tree: UITree) -> tuple[bool, str]:
        """Scroll down up to 5 times until target text appears, mirroring esp32-iphone-agent find."""
        from . import loop

        status, pairs = cur_tree.find_text_elements(target)
        if status != "none":
            locs = ", ".join(f"#{e.id} at ({s[0]}, {s[1]})" for e, s in pairs)
            return True, f'find "{target}" -> already visible: {locs}'
        prev_frame = self.screen.grab(target_width=self.cfg.screen_width)
        for attempt in range(1, 6):
            if self._is_stopped():
                return False, f'find "{target}" -> cancelled'
            self._check_input(prev_frame)
            result = self.hid.swipe(500, 720, 500, 320)
            self._record_hid(result, "swipe")
            if not result.ok:
                return False, f'find "{target}" -> swipe failed'
            after = self.screen.wait_settled(timeout_s=self.cfg.settle_timeout_s)
            tree = self.tree_builder.build(after.bgr)
            status, pairs = tree.find_text_elements(target)
            if status != "none":
                locs = ", ".join(f"#{e.id} at ({s[0]}, {s[1]})" for e, s in pairs)
                return True, f'find "{target}" -> found after {attempt} scroll(s): {locs}'
            changed, _ = loop.frames_changed(prev_frame.bgr, after.bgr)
            prev_frame = after
            if not changed:
                return True, f'find "{target}" -> reached end of list, not found'
        return True, f'find "{target}" -> not found after 5 scrolls'

    def _record_hid(self, result, cmd):
        from .screen import ScreenUnavailable

        unknown = getattr(result, "outcome_unknown", False) is True
        self.logger.record_stage("hid_act", result.rtt_ms, cmd=cmd, ok=result.ok and not unknown)
        if unknown:
            raise ScreenUnavailable("HID outcome unknown; no replay")

    def _execute_one(self, act: ParsedAction, tree: UITree, frame: Frame) -> tuple[bool, str, str]:
        """Returns (ok, summary_text, tapped_label)."""
        from . import loop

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
            if self.cfg.use_ocr and self.cfg.safety_confirm and loop.is_high_risk(act, label):
                self.logger.log("safety_pause", action=act.raw, label=label)
                if not self._confirm_high_risk(act, label):
                    return False, f"{act.raw} -> blocked by safety_confirm", ""
            self._check_input(frame)
            self._tap_sent_ns = time.time_ns()
            res = self.hid.tap(spot[0], spot[1])
            self._record_hid(res, res.cmd)
            if act.kind == "tap_twice" and res.ok:
                time.sleep(0.12)
                self._check_input(frame)
                res = self.hid.tap(spot[0], spot[1])
                self._record_hid(res, res.cmd)
            return res.ok, f"tap {spot[0]} {spot[1]} ({label or 'coord'})", label

        if act.kind == "hold":
            res = self.hid.hold(int(act.args["x"]), int(act.args["y"]), int(act.args["ms"]))
            self._record_hid(res, res.cmd)
            return res.ok, act.raw, ""

        if act.kind == "swipe":
            res = self.hid.swipe(
                int(act.args["x1"]), int(act.args["y1"]), int(act.args["x2"]), int(act.args["y2"])
            )
            self._record_hid(res, res.cmd)
            return res.ok, act.raw, ""

        if act.kind == "pinch":
            res = self.hid.pinch(
                int(act.args["cx"]), int(act.args["cy"]), int(act.args["r1"]), int(act.args["r2"])
            )
            self._record_hid(res, res.cmd)
            return res.ok, act.raw, ""

        if act.kind == "type":
            res = self.hid.type_text(str(act.args["text"]))
            self._record_hid(res, "type")
            return res.ok, f'type "{act.args["text"]}"', ""

        if act.kind == "clear":
            res = self.hid.clear()
            self._record_hid(res, "clear")
            return res.ok, "clear", ""

        if act.kind == "key":
            res = self.hid.key(str(act.args["combo"]))
            self._record_hid(res, res.cmd)
            return res.ok, act.raw, ""

        if act.kind == "home":
            res = self.hid.home()
            self._record_hid(res, "home")
            return res.ok, "home", ""

        if act.kind == "back":
            res = self.hid.back()
            self._record_hid(res, "back")
            return res.ok, "back", ""

        if act.kind == "wait":
            secs = float(act.args["seconds"])
            time.sleep(secs)
            self.logger.record_stage("wait", secs * 1000.0)
            return True, f"wait {secs}s", ""

        return False, f"unsupported: {act.raw}", ""

    def _wait_condition(self, act, frame, sent_ns, live, batch_count, first_ack, started):
        from . import loop

        keyboard = act.kind == "wait_keyboard"
        roi = (0., .62, 1., .98) if keyboard else (0., 0., 1., 1.)
        wait_start = time.perf_counter()
        try:
            condition_frame = self.screen.wait_region_settled(
                roi, frame.bgr, timeout_s=float(act.args["seconds"]), after_ns=sent_ns)
        except loop.FrameTimeout as exc:
            if keyboard and batch_count and not self.cfg.use_ocr:
                raise loop.PageChanged("Keyboard wait timed out") from exc
            if not live or keyboard or batch_count:
                raise
            loop.require_live_screen(self.screen, self._generation)
            return None
        self.logger.record_stage("settle_ms", (time.perf_counter()-wait_start)*1000, roi=roi,
                                 mode=getattr(self.screen, "last_settle_mode", None))
        if first_ack and "first_observation_ms" not in self.logger.stage_ms:
            self.logger.record_stage("first_observation_ms", (time.perf_counter()-started)*1000)
        if keyboard:
            a, b = frame.bgr, condition_frame.bgr
            if a.shape != b.shape:
                raise loop.ScreenUnavailable("Screen size changed")
            if loop.region_mad(
                    cv2.cvtColor(a, cv2.COLOR_BGR2GRAY), cv2.cvtColor(b, cv2.COLOR_BGR2GRAY),
                    (0., .05, 1., .6)) >= 12:
                raise loop.PageChanged("Unexpected change outside keyboard")
        return condition_frame

    def _settle_batch(
        self, observed, sent_ns, condition_frame, before_batch, live, batch_count,
        first_ack, started, step_idx, history, settled, first_after, sent_jpeg,
    ):
        from . import loop

        t_settle0 = time.perf_counter()
        if observed is not None:
            settled = self._settled_action(observed.source, sent_ns)
            after = self._action_frame(settled)
            before = loop.resize_to_width(self._pixels(observed.source), self.cfg.screen_width)
            # A newer producer timestamp, a blinking clock or a tagged ACK
            # alone is not evidence that the intended screen changed.
            top = before.shape[0] // 20
            changed, mad = loop.frames_changed(before[top:], after.bgr[top:])
        else:
            try:
                after = condition_frame or self._settle(sent_ns)
            except loop.FrameTimeout:
                if not live or not batch_count:
                    raise
                # ACK is recorded. Only observe again if a newer frame exists.
                self._resume_static()
                loop.require_live_screen(self.screen, self._generation)
                sample = self._live()
                if sample.mtime_ns <= sent_ns:
                    raise
                after = self._action_frame(sample)
                self.logger.log("settle_recovered", step=step_idx)
            if not self.cfg.use_ocr and condition_frame is None:
                mode = getattr(self.screen, "last_settle_mode", None) if self.cfg.fast_settle else None
                self.logger.record_stage("settle_ms", (time.perf_counter()-t_settle0)*1000, mode=mode)
                if first_ack and "first_observation_ms" not in self.logger.stage_ms:
                    self.logger.record_stage("first_observation_ms", (time.perf_counter()-started)*1000)
            if not self.cfg.use_ocr and before_batch.bgr.shape != after.bgr.shape:
                raise loop.ScreenUnavailable("Screen size changed")
            changed, mad = loop.frames_changed(before_batch.bgr, after.bgr)
        self.logger.record_stage("settle", (time.perf_counter() - t_settle0) * 1000.0)
        if self.cfg.save_debug_frames and self.cfg.use_ocr:
            self.logger.save_step_artifact(step_idx, "after.jpg", after.jpeg)
        if self.cfg.save_debug_frames and observed is None:
            if first_after is None and (self.cfg.fast_settle or condition_frame is not None):
                first_after = getattr(self.screen, "last_first_after", None)
            self.logger.save_step_artifact(step_idx, "sent.jpg", sent_jpeg or before_batch.jpeg)
            if first_after is not None:
                self.logger.save_step_artifact(step_idx, "first_after.jpg", first_after.raw)
            self.logger.save_step_artifact(step_idx, "settled.jpg", after.jpeg)
            self.logger.log("frame_alignment", step=step_idx, sent_ts=before_batch.captured_at,
                            first_after_ts=first_after.mtime_ns / 1e9 if first_after else None,
                            settled_ts=after.captured_at, mad=mad)
        history[-1] += f" -> screen {'changed' if changed else 'did NOT change'} (mad={mad})"
        self._emit("settled", step=step_idx, changed=changed, mad=mad)
        return after, changed, settled
