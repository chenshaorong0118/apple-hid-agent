"""Screen readiness, HID actions and visual settling for AgentLoop."""

from __future__ import annotations

import sys
import time

import cv2
import numpy as np

from .action_result import ControlDenied, outcome
from .brain import ParsedAction
from .screen import (
    MAX_FRAME_AGE_S, Frame, FrameTimeout, LiveJPEG, ScreenUnavailable,
    encode_jpeg, frames_changed, region_mad, require_live_screen, resize_to_width,
)


class PageChanged(ScreenUnavailable):
    """A proposal lost its visual reference before dispatch."""


class LoopActions:
    def _resume_static(self):
        if not hasattr(self.screen, "wait_live_again"):
            return False
        state = self.screen.status()
        if state.get("frame_state") != "stale" or not state.get("airplay_connected"):
            return False
        start = time.perf_counter()
        # A suspended turn can outlive the Live socket deadline. Discard
        # that session before re-planning, including any queued tool output.
        if getattr(self.brain, "early", False) is True:
            self.brain.close()
        self._generation = self.screen.wait_live_again(cancelled=self._is_stopped)
        self.logger.record_stage("static_wait_ms", (time.perf_counter()-start)*1000)
        return True

    def _check_input(self, reference: Frame | None = None, *, threshold: float = 12) -> None:
        started = time.perf_counter()
        if reference is not None:
            grab = getattr(self.screen, "grab_for_check", self.screen.grab)
            current = grab(target_width=reference.bgr.shape[1])
            if reference.bgr.shape != current.bgr.shape:
                raise ScreenUnavailable("Screen size changed")
            if frames_changed(reference.bgr, current.bgr, threshold=threshold)[0]:
                require_live_screen(self.screen, self._generation)
                raise PageChanged("识别期间画面已改变，已停止旧指令。请确认屏幕后重试。")
        require_live_screen(self.screen, self._generation)
        self.logger.record_stage("guard_check_ms", (time.perf_counter()-started)*1000)
        if self._is_stopped():
            raise ScreenUnavailable("Stopped by user")

    def _sync_orientation(self, frame: Frame) -> bool:
        """Auto-match ESP32-S3 touch orientation (0 portrait vs landscape_orient) to live AirPlay aspect ratio."""
        if not self.cfg.auto_orient:
            return False
        h, w = frame.bgr.shape[:2]
        want_landscape = w > h
        if self._known_orient is None:
            try:
                info = self._input.status_info()
                self._known_orient = info.get("orient")
            except Exception:
                return False
        if self._known_orient is None:
            return False
        is_landscape = self._known_orient in (1, 2)
        if want_landscape == is_landscape:
            return False
        landscape = int(self.cfg.landscape_orient) % 4
        target = (landscape if landscape in (1, 2) else 1) if want_landscape else 0
        self._check_input(frame)
        if not self._write("orient", (target,), frame):
            raise ScreenUnavailable("HID orientation rejected")
        self._known_orient = target
        self.logger.log("auto_orient", frame_w=w, frame_h=h, orient=target)
        self._emit("auto_orient", frame_w=w, frame_h=h, orient=target)
        return True

    @staticmethod
    def _action_sig(act: ParsedAction) -> tuple | None:
        if act.kind == "tap":
            return ("tap", int(act.args["x"]), int(act.args["y"]))
        if act.kind == "back":
            return ("back",)
        if act.kind == "key":
            return ("key", str(act.args.get("combo", "")).lower())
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

    def _require_followup(self, frame: Frame) -> None:
        """A different ticket on the same producer sample cannot authorize a dependent step."""
        if frame.source is not None and frame.source.mtime_ns <= self._last_ack_ns:
            self.logger.interrupted_batch = True
            raise ScreenUnavailable("No new producer frame after acknowledgment. Remaining input withheld.")

    def _observed(self, status: str) -> None:
        if self._writes and self._writes[-1]["ok"] and self._writes[-1]["observation"] == "not_attempted":
            self._writes[-1]["observation"] = status

    def _write(self, action: str, args: tuple, source: Frame | LiveJPEG) -> bool:
        def guard() -> None:
            if self._is_stopped():
                raise ControlDenied("Stopped by user")

        denied = None
        try:
            result = self._input.submit(action, args, source, guard)
        except ControlDenied as exc:
            denied = str(exc)
            result = outcome(action, "rejected", "Input withheld before dispatch")
        if result["ok"]:
            self._last_ack_ns = time.time_ns()
        self._writes.append(result)
        self.logger.record_stage("hid_act", result.get("rtt_ms", 0), action=action, ok=result["ok"],
                                 outcome=result["outcome"])
        self._emit("write", **result)
        if denied is not None:
            raise ScreenUnavailable(denied)
        if result["outcome_unknown"]:
            raise ScreenUnavailable("HID outcome unknown; no replay")
        if result.get("partial"):
            raise ScreenUnavailable("HID action partially sent; no replay")
        return result["ok"]

    def _execute_one(self, act: ParsedAction, frame: Frame) -> tuple[bool, str, str]:
        if act.kind == "tap":
            x, y = int(act.args["x"]), int(act.args["y"])
            label = str(act.args.get("label", ""))
            self._check_input(frame)
            self._tap_sent_ns = time.time_ns()
            return self._write("tap", (x, y), frame), f"tap {x} {y} ({label or 'coord'})", label
        if act.kind == "swipe":
            args = tuple(int(act.args[k]) for k in ("x1", "y1", "x2", "y2"))
            return self._write("swipe", args, frame), act.raw, ""
        if act.kind == "type":
            return self._write("type", (str(act.args["text"]),), frame), "type", ""
        if act.kind == "key":
            return self._write("key", (str(act.args["combo"]),), frame), act.raw, ""
        if act.kind in {"home", "back"}:
            return self._write(act.kind, (), frame), act.kind, ""
        return False, f"unsupported: {act.raw}", ""

    def _live(self, deadline: float | None = None) -> LiveJPEG:
        try:
            read = getattr(self.screen, "live_jpeg_before", None)
            sample = read(deadline) if deadline is not None and read else self.screen.live_jpeg()
            if (self._is_stopped() or not isinstance(sample.generation, str) or not sample.generation
                    or sample.generation != self._generation
                    or getattr(self.screen, "observed_generation", sample.generation) != sample.generation
                    or not 0 <= time.time_ns() - sample.mtime_ns <= MAX_FRAME_AGE_S * 1e9):
                raise ScreenUnavailable("Untrusted action frame")
            return sample
        except Exception as exc:
            raise ScreenUnavailable("No live action frame") from exc

    @staticmethod
    def _pixels(sample: LiveJPEG) -> np.ndarray:
        try:
            bgr = cv2.imdecode(np.frombuffer(sample.raw, np.uint8), cv2.IMREAD_COLOR)
        except (cv2.error, ValueError, TypeError) as exc:
            raise ScreenUnavailable("Invalid action frame") from exc
        if bgr is None or bgr.shape[:2] != (sample.height, sample.width) or bgr.max() < 8:
            raise ScreenUnavailable("Invalid action frame")
        return bgr

    def _action_frame(self, sample: LiveJPEG) -> Frame:
        bgr = resize_to_width(self._pixels(sample), self.cfg.screen_width)
        return Frame(bgr, encode_jpeg(bgr), sample.mtime_ns / 1_000_000_000, 0, source=sample)

    def _wait_condition(self, act, frame, sent_ns, live, batch_count, first_ack, started):
        keyboard = act.kind == "wait_keyboard"
        roi = (0., .62, 1., .98) if keyboard else (0., 0., 1., 1.)
        wait_start = time.perf_counter()
        try:
            condition_frame = self.screen.wait_region_settled(
                roi, frame.bgr, timeout_s=float(act.args["seconds"]), after_ns=sent_ns)
        except FrameTimeout as exc:
            if keyboard and batch_count:
                raise PageChanged("Keyboard wait timed out") from exc
            if not live or keyboard or batch_count:
                raise
            require_live_screen(self.screen, self._generation)
            return None
        self.logger.record_stage("settle_ms", (time.perf_counter()-wait_start)*1000, roi=roi,
                                 mode=getattr(self.screen, "last_settle_mode", None))
        if first_ack and "first_observation_ms" not in self.logger.stage_ms:
            self.logger.record_stage("first_observation_ms", (time.perf_counter()-started)*1000)
        if keyboard:
            a, b = frame.bgr, condition_frame.bgr
            if a.shape != b.shape:
                raise ScreenUnavailable("Screen size changed")
            if region_mad(
                    cv2.cvtColor(a, cv2.COLOR_BGR2GRAY), cv2.cvtColor(b, cv2.COLOR_BGR2GRAY),
                    (0., .05, 1., .6)) >= 12:
                raise PageChanged("Unexpected change outside keyboard")
        return condition_frame

    def _settle_batch(
        self, sent_ns, condition_frame, before_batch, live, batch_count,
        first_ack, started, step_idx, history, first_after, sent_jpeg,
    ):
        t_settle0 = time.perf_counter()
        try:
            after = condition_frame or self._settle(sent_ns)
        except FrameTimeout:
            if not live or not batch_count:
                raise
            # ACK is recorded. Only observe again if a newer frame exists.
            self._resume_static()
            require_live_screen(self.screen, self._generation)
            sample = self._live()
            if sample.mtime_ns <= sent_ns:
                raise
            after = self._action_frame(sample)
            self.logger.log("settle_recovered", step=step_idx)
        if condition_frame is None:
            mode = getattr(self.screen, "last_settle_mode", None) if self.cfg.fast_settle else None
            self.logger.record_stage("settle_ms", (time.perf_counter()-t_settle0)*1000, mode=mode)
            if first_ack and "first_observation_ms" not in self.logger.stage_ms:
                self.logger.record_stage("first_observation_ms", (time.perf_counter()-started)*1000)
        if before_batch.bgr.shape != after.bgr.shape:
            raise ScreenUnavailable("Screen size changed")
        changed, mad = frames_changed(before_batch.bgr, after.bgr)
        self.logger.record_stage("settle", (time.perf_counter() - t_settle0) * 1000.0)
        if self.cfg.save_debug_frames:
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
        return changed
