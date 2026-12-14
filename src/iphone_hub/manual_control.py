"""One hub-side admission point for Web KVM and MCP. No planner, key or second HID owner."""

from __future__ import annotations

import secrets
import threading
import time
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Iterator

import cv2
import numpy as np

from .screen import MAX_FRAME_AGE_S, LiveJPEG, screen_status

if TYPE_CHECKING:
    from .controller import HubController

MAX_TEXT_UNITS = 128
HOLD_MIN_MS, HOLD_MAX_MS = 10, 1000
GESTURE_MIN_MS, GESTURE_MAX_MS = 50, 2000
_MAX_AGE_NS = int(MAX_FRAME_AGE_S * 1e9)
_TICKET_TTL_NS = 15_000_000_000
_VISUAL_MAD_THRESHOLD = 12.0
_MAX_TICKETS = 64


class ControlDenied(RuntimeError):
    """Only fixed, client-safe error strings, never input, serial replies or exceptions."""


def valid_text(text: object) -> bool:
    # type_text maps line breaks to Enter. Reject controls *before* constructing any HID command.
    return (isinstance(text, str) and 0 < len(text) <= MAX_TEXT_UNITS
            and not any(unicodedata.category(c) in {"Cc", "Cs", "Zl", "Zp"} for c in text)
            and len(text.encode("utf-16-le")) <= 2 * MAX_TEXT_UNITS
            and len(("w:" + text).encode("utf-8")) <= 1024)


def _command(payload: dict[str, Any]) -> tuple[str, tuple]:
    action = payload.get("action")
    expected = {"action", "control_epoch"}
    if action != "home":
        expected.add("frame_id")
    if not all(isinstance(payload.get(k), str) and payload[k] for k in expected):
        raise ValueError

    def number(key: str, lo: int = 0, hi: int = 1000, default: int | None = None) -> int:
        expected.add(key)
        v = payload.get(key, default)
        if type(v) is not int or not lo <= v <= hi:
            raise ValueError
        return v

    if action == "tap":
        args = number("x"), number("y"), number("hold_ms", HOLD_MIN_MS, HOLD_MAX_MS, 45)
    elif action == "swipe":
        args = (number("x1"), number("y1"), number("x2"), number("y2"),
                number("ms", GESTURE_MIN_MS, GESTURE_MAX_MS, 260))
    elif action == "pinch":
        cx, cy = number("cx"), number("cy")
        # Firmware gesturePinch uses only (cx-r, cy), (cx+r, cy). Never rely on its clipping.
        radius = min(cx, 1000 - cx)
        args = (cx, cy, number("r1", 1, radius), number("r2", 1, radius),
                number("ms", GESTURE_MIN_MS, GESTURE_MAX_MS, 360))
    elif action == "type" and valid_text(payload.get("text")):
        expected.add("text")
        args = (payload["text"],)
    elif action == "home":
        args = ()
    else:
        raise ValueError
    if payload.keys() - expected:
        raise ValueError
    return action, args


def _visual_thumbnail(raw: bytes) -> np.ndarray:
    """Reduced grayscale decode; mask the top 5% before area downsampling."""
    try:
        gray = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_REDUCED_GRAYSCALE_8)
        if gray is not None and gray.size:
            # Round the mask up, without discarding the only row of a tiny image.
            top = min(gray.shape[0] - 1, (gray.shape[0] + 19) // 20)
            return cv2.resize(gray[top:], (64, 140), interpolation=cv2.INTER_AREA)
    except cv2.error:
        pass
    raise ControlDenied("Cannot compare frame; observe again")


@dataclass(frozen=True, eq=False)
class _Ticket:
    mtime_ns: int
    deadline_ns: int
    generation: str
    width: int
    height: int
    thumbnail: np.ndarray

    @classmethod
    def observe(cls, frame: LiveJPEG) -> _Ticket:
        if not 0 <= time.time_ns() - frame.mtime_ns <= _MAX_AGE_NS:
            raise ControlDenied("Frame expired; observe again")
        thumbnail = _visual_thumbnail(frame.raw)
        return cls(frame.mtime_ns, time.monotonic_ns() + _TICKET_TTL_NS, frame.generation,
                   frame.width, frame.height, thumbnail)

    def _within_limits(self, frame: LiveJPEG) -> bool:
        return (self.mtime_ns <= frame.mtime_ns
                and 0 <= time.time_ns() - frame.mtime_ns <= _MAX_AGE_NS
                and time.monotonic_ns() <= self.deadline_ns)

    def matches(self, frame: LiveJPEG) -> bool:
        if (frame.generation != self.generation or (frame.width, frame.height) != (self.width, self.height)
                or not self._within_limits(frame)):
            return False
        # Like frames_changed, compare mean absolute grayscale difference.
        # A fresh VFR sample never extends the original ticket's deadline.
        mad = cv2.mean(cv2.absdiff(self.thumbnail, _visual_thumbnail(frame.raw)))[0]
        return mad < _VISUAL_MAD_THRESHOLD and self._within_limits(frame)


class ManualControl:
    """The hub's job lock protects short admissions only; stop never waits for JPEG or BLE I/O."""

    def __init__(self, hub: HubController) -> None:
        self._hub = hub
        self._lock = hub._job_lock
        self._serial = threading.Lock()
        self._epoch = secrets.token_hex(16)
        self._revision = 0
        self._tickets: dict[str, _Ticket] = {}
        self._after_unknown_ns = 0
        self._writing = False
        self._stopping = 0

    @property
    def epoch(self) -> str:
        with self._lock:
            return self._epoch

    def _busy(self) -> bool:
        return self._writing or self._stopping > 0 or self._hub._job_state["running"]

    def _retire(self) -> None:
        self._tickets.clear()
        self._revision += 1  # Also retire concurrent frame reads that haven't finished yet.

    def admit_run_locked(self) -> bool:
        """Called inside start_run's existing job lock, before publishing a new run."""
        if self._busy():
            return False
        self._retire()
        return True

    @contextmanager
    def reserve(self, epoch: str | None = None, frame_id: str | None = None) -> Iterator[tuple[str, _Ticket | None]]:
        with self._lock:
            if self._busy():
                raise ControlDenied("Controller busy; input not queued")
            if epoch is not None and epoch != self._epoch:
                raise ControlDenied("Control stopped; refresh status")
            ticket = self._tickets.get(frame_id) if frame_id is not None else None
            if frame_id is not None and ticket is None:
                raise ControlDenied("Invalid or consumed frame; observe again")
            self._writing = True
            self._retire()
            epoch = self._epoch
        try:
            # Finish any read-only status probe first. Never queue behind a different write.
            with self._serial:
                if epoch != self.epoch:
                    raise ControlDenied("Control stopped; command withheld")
                yield epoch, ticket
        finally:
            with self._lock:
                self._writing = False

    def hid_status(self) -> dict[str, Any]:
        with self._serial:
            return self._hub._get_hid().status_info()

    def status(self) -> dict[str, Any]:
        try:
            st = self.hid_status()
            ble = st.get("ok") is True and st.get("ble_connected") is True
        except Exception:
            ble = False
        screen = screen_status(self._hub._screen)
        connected = screen.get("airplay_connected") is True
        generation = screen.get("frame_generation", "0")
        age = screen.get("frame_age_ms")
        age = round(age) if type(age) in (int, float) and 0 <= age < 1e12 else None
        with self._lock:
            busy = self._busy()
            live = (connected and screen.get("has_frame") is True and age is not None
                    and age <= MAX_FRAME_AGE_S * 1000 and time.time_ns() - age * 1_000_000 > self._after_unknown_ns)
            if not live or not ble:
                self._retire()
            return {
                "ok": True, "control_epoch": self._epoch, "busy": busy, "ble_connected": ble,
                "ready": live and ble and not busy,
                "screen": {"ready": live, "connected": connected, "age_ms": age,
                           "generation": generation if isinstance(generation, str) and generation.isdecimal() else None},
            }

    def _read_frame(self) -> LiveJPEG:
        # Backends without atomic sampling cannot authorize manual control.
        try:
            frame = self._hub._screen.live_jpeg()
            if (frame.mtime_ns > self._after_unknown_ns and frame.generation.isascii()
                    and frame.generation.isdecimal() and 0 < frame.width and 0 < frame.height):
                return frame
        except Exception:
            pass
        with self._lock:
            self._retire()
        raise ControlDenied("No trusted live frame; observe again")

    def _current(self, ticket: _Ticket) -> bool:
        return getattr(self._hub._screen, "observed_generation", ticket.generation) == ticket.generation

    def frame(self) -> tuple[bytes, dict[str, str]]:
        with self._lock:
            if self._busy():
                raise ControlDenied("Controller busy")
            revision = self._revision
        frame = self._read_frame()
        ticket = _Ticket.observe(frame)
        frame_id = secrets.token_hex(16)
        with self._lock:
            age = time.time_ns() - ticket.mtime_ns
            if self._revision != revision or not self._current(ticket) or not 0 <= age <= _MAX_AGE_NS:
                raise ControlDenied("Observation invalidated; observe again")
            if len(self._tickets) >= _MAX_TICKETS:
                del self._tickets[next(iter(self._tickets))]
            self._tickets[frame_id] = ticket
            return frame.raw, {
                "X-Frame-Id": frame_id, "X-Control-Epoch": self._epoch,
                "X-Frame-Generation": ticket.generation, "X-Frame-Age-Ms": str((age + 999999) // 1000000),
                "X-Frame-Width": str(ticket.width), "X-Frame-Height": str(ticket.height),
            }

    def execute(self, payload: dict[str, Any]) -> dict[str, Any]:
        action, args = _command(payload)
        with self.reserve(payload["control_epoch"], payload.get("frame_id")) as (epoch, ticket):
            # No status polling can slip a second serial probe between this final check and the write.
            try:
                hid = self._hub._get_hid()
                st = hid.status_info()
                if st.get("ok") is not True or st.get("ble_connected") is not True:
                    raise ValueError
            except Exception:
                raise ControlDenied("BLE unavailable") from None
            if ticket is not None:
                orient = st.get("orient")
                if action != "type" and (type(orient) is not int or not 0 <= orient <= 3 or
                                         (orient in (1, 3)) != (ticket.width > ticket.height)):
                    raise ControlDenied("HID orientation mismatch; align and observe again")
                if not ticket.matches(self._read_frame()) or not self._current(ticket):
                    raise ControlDenied("Frame expired or changed; observe again")
            if epoch != self.epoch:
                raise ControlDenied("Control stopped; command withheld")
            # Admission is committed at this last check. A stop cannot recall an in-flight command.
            try:
                result = getattr(hid, "type_text" if action == "type" else action)(*args)
                unknown = result.outcome_unknown is not False
                ok = result.ok is True and not unknown
            except Exception:
                ok, unknown = False, True
            reply = {"ok": ok, "action": action, "outcome_unknown": unknown}
            if unknown:
                self._after_unknown_ns = time.time_ns()
                reply["error"] = "Outcome unknown; do not replay. Observe a newer frame"
            elif not ok:
                reply["error"] = "HID command rejected; observe again"
            return reply

    def stop(self) -> dict[str, Any]:
        with self._lock:
            self._stopping += 1
            self._epoch = secrets.token_hex(16)
            self._retire()
        try:
            try:
                run = self._hub.stop_run()
            finally:
                voice = self._hub.stop_call("manual_stop", hangup_device=False)
            return {"ok": True, "control_epoch": self.epoch, "run_stop_requested": run["ok"],
                    "voice_stop_requested": voice["ok"], "device_hangup_requested": False}
        finally:
            with self._lock:
                self._stopping -= 1
