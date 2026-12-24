"""Remote Live observations and writes. No local UxPlay process, device files or port probes."""

from __future__ import annotations

import re
import time
from typing import Any, Callable

import cv2
import numpy as np

from .action_result import ControlDenied, outcome
from .config import Config
from .daemon_client import _daemon_request
from .hid import HIDResult
from .screen import (
    MAX_FRAME_AGE_S, Frame, FrameTimeout, LiveJPEG, ScreenUnavailable, VideoProbe,
    encode_jpeg, jpeg_dimensions, resize_to_width,
)
from .task_device import task_payload


class LiveDevice(VideoProbe):
    """Compose a hub client with the backend-independent visual settling algorithm."""

    def __init__(self, cfg: Config, *, precise_scroll: bool = False) -> None:
        self.cfg = cfg
        self.precise_scroll = precise_scroll
        self.ticket: str | None = None
        self._writer: str | None = None
        self._lost = False
        self.observed_generation = ""
        status = self.status_info()
        if (not status.get("ok") or status.get("busy") or status.get("stopped")
                or status.get("needs_observation") or status.get("lease")):
            raise ScreenUnavailable("Hub unavailable or busy")
        grant = self._request("writer", {"operation": "acquire", "control_epoch": status["control_epoch"]})
        if (grant.get("ok") is not True or not re.fullmatch("[0-9a-f]{64}", str(grant.get("writer_token")))
                or not re.fullmatch("[0-9a-f]{32}", str(grant.get("control_epoch")))):
            raise ScreenUnavailable("Could not acquire the hub screen writer")
        self.epoch = grant["control_epoch"]
        self._writer = grant["writer_token"]

    def _request(self, path: str, data: dict | None = None, timeout: float = 6.0) -> dict:
        return _daemon_request(self.cfg, "/api/kvm/" + path, payload=data, timeout=timeout, writer=self._writer) or {}

    def close(self) -> None:
        self.ticket = None
        if self._writer is not None:
            try:
                self._request("writer", {"operation": "release", "control_epoch": self.epoch}, timeout=2)
            finally:
                self._writer = None

    def status_info(self) -> dict[str, Any]:
        status = self._request("status")
        if (status.get("ok") is not True or not isinstance(status.get("control_epoch"), str)
                or (self._writer and status["control_epoch"] != self.epoch)):
            raise ScreenUnavailable("Missing hub status or writer changed")
        return status

    def status(self) -> dict:
        info = self.status_info()["screen"]
        self.observed_generation = info["generation"]
        return {"airplay_connected": info["connected"], "has_frame": info["ready"],
                "frame_age_ms": info["age_ms"], "frame_generation": self.observed_generation,
                "frame_state": "live" if info["ready"] else info.get("state", "missing")}

    def wait_live_again(self, *, timeout_s=65., cancelled=lambda: False) -> str:
        deadline = time.perf_counter() + timeout_s
        while not cancelled() and time.perf_counter() < deadline:
            status = self.status()
            if status["has_frame"]:
                return status["frame_generation"]
            if not status["airplay_connected"] or status["frame_state"] not in ("stale", "waiting_new_frame"):
                raise ScreenUnavailable("Stream interrupted")
            time.sleep(0.15)
        raise FrameTimeout("No new frame")

    def live_jpeg(self) -> LiveJPEG:
        return self.live_jpeg_before(None)

    def live_jpeg_before(self, deadline: float | None) -> LiveJPEG:
        if self._lost or not self._writer:
            raise ScreenUnavailable("Live session retired")
        timeout = 3 if deadline is None else min(3, deadline - time.perf_counter())
        if timeout <= 0:
            raise FrameTimeout("Frame deadline")
        result = self._request("frame", timeout=timeout)
        try:
            h, raw = result["headers"], result["jpeg"]
            stamp = int(h["X-Frame-Captured-Ns"])
            age = int(h["X-Frame-Age-Ms"])
            frame_id = h["X-Frame-Id"]
            generation = h["X-Frame-Generation"]
            width, height = int(h["X-Frame-Width"]), int(h["X-Frame-Height"])
            if (h["X-Control-Epoch"] != self.epoch or not re.fullmatch("[0-9a-f]{32}", frame_id)
                    or not re.fullmatch("[0-9]{1,20}", generation) or jpeg_dimensions(raw) != (width, height)
                    or not 0 <= age <= MAX_FRAME_AGE_S * 1000
                    or not 0 <= time.time_ns() - stamp <= MAX_FRAME_AGE_S * 1e9):
                raise ValueError
        except (KeyError, ValueError, TypeError):
            raise ScreenUnavailable("Invalid or retired hub frame") from None
        self.observed_generation = generation
        return LiveJPEG(raw, stamp, generation, width, height, frame_id)

    def _capture(self, target_width: int) -> Frame:
        start = time.perf_counter()
        source = self.live_jpeg()
        image = cv2.imdecode(np.frombuffer(source.raw, np.uint8), cv2.IMREAD_COLOR)
        if image is None or image.max() < 8 or image.shape[:2] != (source.height, source.width):
            raise ScreenUnavailable("Invalid hub frame")
        image = resize_to_width(image, target_width)
        return Frame(image, encode_jpeg(image), source.mtime_ns / 1_000_000_000, (time.perf_counter()-start)*1000, source)

    def grab(self, target_width: int = 540) -> Frame:
        self.ticket = None
        frame = self._capture(target_width)
        self.ticket = frame.source.frame_id
        return frame

    def grab_for_check(self, target_width: int) -> Frame:
        return self._capture(target_width)

    def _write(self, payload: dict) -> dict:
        self.ticket = None
        if self._lost or not self._writer:
            raise ScreenUnavailable("Live session retired")
        action = payload["action"]
        if action not in ("tap", "swipe", "home", "type"):
            raise ControlDenied("Unsupported Live action")
        if action == "swipe":
            self._limit_scroll(payload)
        result = self._request("input", payload)
        if result.get("outcome_unknown") is False:
            if result.get("ok") is False and result.get("outcome") == "rejected":
                return outcome(action, "rejected", "Hub refused input")
            if (result.get("ok") is True and result.get("action") == action and result.get("outcome") == "sent"):
                return outcome(action, "sent")
        self._lost = True
        return outcome(action, "outcome_unknown", "Hub write uncertain. Do not replay.")

    def submit(self, action: str, args: tuple, source: Frame | LiveJPEG, guard: Callable[[], None]) -> dict:
        payload = task_payload(action, args, source, self.epoch)
        guard()
        return self._write(payload)

    def _input(self, method: str, **params: int | str) -> HIDResult:
        if not self.ticket:
            raise ScreenUnavailable("Missing checked frame")
        start = time.perf_counter()
        result = self._write(dict(action=method, frame_id=self.ticket, control_epoch=self.epoch, **params))
        return HIDResult(result["ok"], method, "", (time.perf_counter()-start)*1000, result["outcome_unknown"])

    def _limit_scroll(self, payload: dict) -> None:
        x1, y1, x2, y2 = (payload[k] for k in ("x1", "y1", "x2", "y2"))
        ms = 280
        if self.precise_scroll and abs(y2-y1) > 2*abs(x2-x1):
            distance = max(-245, min(245, y2-y1))
            payload["x2"] = x1 + round((x2-x1)*distance/(y2-y1))
            payload["y2"] = y1 + distance
            ms = max(ms, 2*abs(distance))
        payload["ms"] = ms

    def tap(self, x: int, y: int) -> HIDResult:
        return self._input("tap", x=x, y=y)

    def swipe(self, x1: int, y1: int, x2: int, y2: int) -> HIDResult:
        return self._input("swipe", x1=x1, y1=y1, x2=x2, y2=y2)

    def type_text(self, text: str) -> HIDResult:
        return self._input("type", text=text)

    def home(self) -> HIDResult:
        return self._input("home")
