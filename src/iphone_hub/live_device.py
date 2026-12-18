"""Route Live screen capture and frame-bound input through the MCP daemon."""

from __future__ import annotations

import time
from typing import Any

import cv2
import numpy as np

from .config import Config
from .daemon_client import MCPDaemon
from .hid import HIDResult
from .mcp_tools import invoke
from .screen import Frame, ScreenUnavailable, UxPlayScreen, encode_jpeg, resize_to_width


class LiveDevice(UxPlayScreen):
    """Use the exact ticket of the last visually checked frame, once."""

    def __init__(self, cfg: Config, *, precise_scroll: bool = False) -> None:
        self.precise_scroll = precise_scroll
        super().__init__(cfg.airplay_name, auto_start=False)
        self.cfg = cfg
        self.daemon = MCPDaemon(cfg)
        self.ticket: str | None = None
        status = self.status_info()
        if not status.get("ok") or status.get("busy"):
            raise ScreenUnavailable("Hub unavailable or busy")
        self.epoch = status["control_epoch"]

    def status_info(self) -> dict[str, Any]:
        return invoke(self.cfg, self.daemon, "phone_status", {})[0]

    def grab(self, target_width: int = 540) -> Frame:
        self.ticket = None
        frame, self.ticket = self._capture(target_width)
        return frame

    def grab_for_check(self, target_width: int) -> Frame:
        # A drift check must never issue or replace the action's single-use ticket.
        return self._capture(target_width)[0]

    def _capture(self, target_width: int) -> tuple[Frame, str]:
        start = time.perf_counter()
        info, raw = invoke(self.cfg, self.daemon, "phone_screen", {})
        if not info.get("ok") or info.get("control_epoch") != self.epoch:
            raise ScreenUnavailable("Missing frame or control epoch changed")
        image = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            raise ScreenUnavailable("Invalid MCP frame")
        image = resize_to_width(image, target_width)
        return Frame(image, encode_jpeg(image), time.time()-info["age_ms"]/1000,
                     (time.perf_counter()-start)*1000), info["frame_id"]

    def _input(self, method: str, **params: int | str) -> HIDResult:
        ticket, self.ticket = self.ticket, None
        if not ticket:
            raise ScreenUnavailable("Missing checked frame")
        if method != "home":
            params["frame_id"] = ticket
        start = time.perf_counter()
        info, _ = invoke(self.cfg, self.daemon, "phone_"+method,
                         dict(params, control_epoch=self.epoch))
        unknown = info.get("outcome_unknown", False)
        return HIDResult(info.get("ok") is True and not unknown, method, "",
                         (time.perf_counter()-start)*1000, unknown)

    def tap(self, x: int, y: int) -> HIDResult:
        return self._input("tap", x=x, y=y)

    def swipe(self, x1: int, y1: int, x2: int, y2: int) -> HIDResult:
        ms = 280
        if self.precise_scroll and abs(y2-y1) > 2*abs(x2-x1):
            # Bound vertical list scrolling without changing horizontal navigation.
            distance = max(-245, min(245, y2-y1))
            x2 = x1 + round((x2-x1)*distance/(y2-y1))
            y2 = y1 + distance
            ms = max(ms, 2*abs(distance))
        return self._input("swipe", x1=x1, y1=y1, x2=x2, y2=y2, ms=ms)

    def type_text(self, text: str) -> HIDResult:
        return self._input("type", text=text)

    def home(self) -> HIDResult:
        return self._input("home")
