"""One hub-side admission point for Web KVM and MCP. No planner, key or second HID owner."""

from __future__ import annotations

import base64
import secrets
import threading
import time
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Iterator

import cv2
import numpy as np

from .action_result import ControlDenied, compound, outcome, perform
from .hid import KEY_MAP
from .screen import MAX_FRAME_AGE_S, FrameTimeout, LiveJPEG, screen_status, wait_settled_jpeg

if TYPE_CHECKING:
    from .controller import HubController
    from .ports import HIDActuator

CAPABILITIES = {
    "hid_version": 2, "frame_endpoint": "/api/kvm/frame", "frame_id_required": True,
    "wake_home_epoch_only": True, "one_use": True, "ticket_ttl_s": 15,
}


def migration_required() -> dict[str, Any]:
    return {**outcome("input", "rejected", "Observe first. Supply the original frame_id and control_epoch. "
                     "Wake-only Home requires control_epoch."),
            "code": "observation_required", "migration": dict(CAPABILITIES)}


MAX_TEXT_UNITS = 128
HOLD_MIN_MS, HOLD_MAX_MS = 10, 1000
GESTURE_MIN_MS, GESTURE_MAX_MS = 50, 2000
_MAX_AGE_NS = int(MAX_FRAME_AGE_S * 1e9)
_TICKET_TTL_NS = CAPABILITIES["ticket_ttl_s"] * 1_000_000_000
_VISUAL_MAD_THRESHOLD = 12.0
_MAX_TICKETS = 64
_MAX_RAW_BYTES = 1400 * 1024  # Includes all pages; leave JSON + base64 overhead below 2 MiB.
_LIST_BUDGET_S = 8.0
_SETTLE_TIMEOUT_S = 1.8



def valid_text(text: object) -> bool:
    # type_text maps line breaks to Enter. Reject controls *before* constructing any HID command.
    return (isinstance(text, str) and 0 < len(text) <= MAX_TEXT_UNITS
            and not any(unicodedata.category(c) in {"Cc", "Cs", "Zl", "Zp"} for c in text)
            and len(text.encode("utf-16-le")) <= 2 * MAX_TEXT_UNITS
            and len(("w:" + text).encode("utf-8")) <= 1024)


def _command(payload: dict[str, Any], *, legacy: bool = False) -> tuple[str, tuple]:
    action = payload.get("action")
    expected = {"action", "control_epoch"}
    if action != "home" or "frame_id" in payload:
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
    elif action == "hold":
        args = number("x"), number("y"), number("ms", HOLD_MIN_MS, GESTURE_MAX_MS, 800 if legacy else None)
    elif action == "swipe":
        args = (number("x1"), number("y1"), number("x2"), number("y2"),
                number("ms", GESTURE_MIN_MS, GESTURE_MAX_MS, 260))
    elif action == "rotate":
        cx, cy = number("cx"), number("cy")
        limit = min(cx, 1000 - cx, cy, 1000 - cy)
        degrees = number("degrees", -180, 180)
        if degrees == 0:
            raise ValueError
        args = (cx, cy, number("radius", 1, limit), degrees,
                number("ms", GESTURE_MIN_MS, GESTURE_MAX_MS, 600))
    elif action == "pinch":
        cx, cy = number("cx"), number("cy")
        # Firmware gesturePinch uses only (cx-r, cy), (cx+r, cy). Never rely on its clipping.
        radius = min(cx, 1000 - cx)
        args = (cx, cy, number("r1", 1, radius), number("r2", 1, radius),
                number("ms", GESTURE_MIN_MS, GESTURE_MAX_MS, 360))
    elif action == "type" and valid_text(payload.get("text")):
        expected.add("text")
        args = (payload["text"],)
        if legacy and type(payload.get("enter", False)) is bool:
            expected.add("enter")
    elif legacy and action == "key" and payload.get("combo") in KEY_MAP:
        expected.add("combo")
        args = (payload["combo"],)
    elif action == "orient":
        args = (number("value", 0, 3),)
    elif action in ("home", "enter", "back", "clear", "spotlight", "backspace", "auto_orient"):
        args = ()
    else:
        raise ValueError
    if type(payload.get("return_screen", False)) is not bool or payload.keys() - expected - {"return_screen"}:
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
        self._web_tickets: dict[str, _Ticket] = {}
        self._after_unknown_ns = 0
        self._needs_observation = False
        self._writing = False
        self._stopping = 0
        self.inhibited = threading.Event()

    @property
    def epoch(self) -> str:
        with self._lock:
            return self._epoch

    def latch_locked(self) -> None:
        """Fence existing claims and future mutations under the job lock."""
        self.inhibited.set()
        self._hub.lease.revoke_locked()
        self._epoch = secrets.token_hex(16)
        self._retire()

    def rearm(self, epoch: str) -> dict[str, Any]:
        """Trusted operator entry only. Never implicitly resume a pending action."""
        hub = self._hub
        with hub._call_lock, self._lock:
            if hub._closed or not self.inhibited.is_set() or epoch != self._epoch:
                raise ControlDenied("Stop no longer current")
            call = hub._call
            worker = getattr(call, "_thread", None)
            active = call is not None and getattr(call, "state", None) not in ("ended", "error")
            if (self._busy() or hub.lease.has_writers_locked() or hub._starting_call is not None
                    or active or (worker is not None and worker.is_alive())):
                raise ControlDenied("Previous operation still draining")
            self._epoch = secrets.token_hex(16)
            self._retire()
            self.inhibited.clear()
            return {"ok": True, "control_epoch": self._epoch, "stopped": False}

    def _busy(self) -> bool:
        return self._writing or self._stopping > 0 or self._hub._job_state["running"]

    def _retire(self) -> None:
        self._tickets.clear()
        self._web_tickets.clear()
        self._revision += 1  # Also retire concurrent frame reads that haven't finished yet.

    def admit_run_locked(self) -> bool:
        """Called inside start_run's existing job lock, before publishing a new run."""
        if self._busy() or self.inhibited.is_set() or self._needs_observation:
            return False
        try:
            self._hub.lease.check_locked()
        except ControlDenied:
            return False
        self._retire()
        return True

    @contextmanager
    def reserve(
        self, epoch: str | None = None, frame_id: str | None = None, *,
        list_request: bool = False, lease_id: str | None = None,
    ) -> Iterator[tuple[str, _Ticket | None]]:
        with self._lock:
            self._hub.lease.check_locked(list_request=list_request, lease_id=lease_id)
            if self._busy():
                raise ControlDenied("Controller busy; input not queued")
            if epoch is not None and epoch != self._epoch:
                raise ControlDenied("Control stopped; refresh status")
            ticket = (self._tickets.get(frame_id) or self._web_tickets.get(frame_id)) if frame_id is not None else None
            if frame_id is not None and ticket is None:
                raise ControlDenied("Invalid or consumed frame; observe again")
            if self.inhibited.is_set():
                raise ControlDenied("Emergency stop latched; operator rearm required")
            self._writing = True
            self._retire()
            epoch = self._epoch
        try:
            # Finish any read-only status probe first. Never queue behind a different write.
            with self._serial:
                if epoch != self.epoch:
                    raise ControlDenied("Control stopped; command withheld")
                if self._needs_observation:
                    raise ControlDenied("Outcome unknown; observe a newer frame first")
                yield epoch, ticket
        finally:
            with self._lock:
                self._writing = False

    def hid_status(self) -> dict[str, Any]:
        # A list holds admission across all pages. Status must not queue behind it.
        if not self._serial.acquire(blocking=False):
            return {"ok": False, "busy": True, "ble_connected": None}
        try:
            return self._hub._get_hid().status_info()
        finally:
            self._serial.release()

    def status(self) -> dict[str, Any]:
        with self._lock:
            revision = self._revision
        probing_busy = False
        try:
            st = self.hid_status()
            probing_busy = st.get("busy") is True
            ble = st.get("ok") is True and st.get("ble_connected") is True
        except Exception:
            ble = False
        screen = screen_status(self._hub._screen)
        connected = screen.get("airplay_connected") is True
        generation = screen.get("frame_generation", "0")
        age = screen.get("frame_age_ms")
        age = round(age) if type(age) in (int, float) and 0 <= age < 1e12 else None
        with self._lock:
            lease = self._hub.lease.status_locked()
            busy = self._busy() or probing_busy
            live = (connected and screen.get("has_frame") is True and age is not None
                    and age <= MAX_FRAME_AGE_S * 1000 and time.time_ns() - age * 1_000_000 > self._after_unknown_ns)
            if revision == self._revision and (not live or (not ble and not probing_busy)):
                self._retire()
            return {
                **({"lease": lease} if lease else {}),
                "ok": True, "control_epoch": self._epoch, "busy": busy, "ble_connected": ble,
                "control_capabilities": dict(CAPABILITIES),
                "stopped": self.inhibited.is_set(), "abort_inflight": False,
                "needs_observation": self._needs_observation,
                "ready": live and ble and not busy and not self.inhibited.is_set() and not self._needs_observation,
                "screen": {"ready": live, "connected": connected, "age_ms": age,
                           "generation": generation if isinstance(generation, str) and generation.isdecimal() else None},
            }

    def _read_frame(self, deadline: float | None = None) -> LiveJPEG:
        # Backends without atomic sampling cannot authorize manual control.
        try:
            screen = self._hub._screen
            bounded = getattr(screen, "live_jpeg_before", None)
            frame = bounded(deadline) if deadline is not None and bounded else screen.live_jpeg()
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

    def frame(self, pool: str = "control") -> tuple[bytes, dict[str, str]]:
        if pool not in ("web", "control"):
            raise ValueError
        tickets = self._web_tickets if pool == "web" else self._tickets
        with self._lock:
            self._hub.lease.status_locked()
            if self._hub._closed or self._busy():
                raise ControlDenied("Controller busy")
            revision = self._revision
        frame = self._read_frame()
        ticket = _Ticket.observe(frame)
        frame_id = secrets.token_hex(16)
        with self._lock:
            self._hub.lease.status_locked()
            age = time.time_ns() - ticket.mtime_ns
            if self._revision != revision or not self._current(ticket) or not 0 <= age <= _MAX_AGE_NS:
                raise ControlDenied("Observation invalidated; observe again")
            # Only a newly produced, successfully observed sample can lift the
            # unknown-result fence. Polling status (or sending Home) cannot.
            self._needs_observation = False
            if len(tickets) >= _MAX_TICKETS:
                del tickets[next(iter(tickets))]
            tickets[frame_id] = ticket
            return frame.raw, {
                "X-Frame-Id": frame_id, "X-Control-Epoch": self._epoch,
                "X-Frame-Generation": ticket.generation, "X-Frame-Age-Ms": str((age + 999999) // 1000000),
                "X-Frame-Width": str(ticket.width), "X-Frame-Height": str(ticket.height),
            }

    def _prepare(
        self, action: str, ticket: _Ticket | None, deadline: float | None = None,
    ) -> tuple[HIDActuator, LiveJPEG | None]:
        # No status polling can slip a second serial probe between this check and the write.
        try:
            hid = self._hub._get_hid()
            st = hid.status_info()
            if st.get("ok") is not True or st.get("ble_connected") is not True:
                raise ValueError
        except Exception:
            raise ControlDenied("BLE unavailable") from None
        if action == "rotate" and not callable(getattr(hid, "rotate", None)):
            raise ControlDenied("HID rotation unavailable")
        frame = None
        if ticket is not None:
            orient = st.get("orient")
            if action in ("tap", "hold", "swipe", "pinch", "rotate") and (type(orient) is not int or not 0 <= orient <= 3 or
                                     (orient in (1, 2)) != (ticket.width > ticket.height)):
                raise ControlDenied("HID orientation mismatch; align and observe again")
            frame = self._read_frame(deadline)
            if not ticket.matches(frame) or not self._current(ticket):
                raise ControlDenied("Frame expired or changed; observe again")
        return hid, frame

    def drain(self) -> None:
        """Allow short operations to retire. The closed fence remains on timeout."""
        if self._serial.acquire(timeout=0.25):
            self._serial.release()

    def mark_unknown(self) -> None:
        with self._lock:
            self._after_unknown_ns = time.time_ns()
            self._needs_observation = True
            self._retire()

    def dispatch(self, hid: HIDActuator, action: str, args: tuple, *, legacy: bool = False) -> dict[str, Any]:
        """Commit a validated action during an active reservation."""
        def guard() -> None:
            with self._lock:
                if self.inhibited.is_set() or not self._writing or self._needs_observation:
                    raise ControlDenied("Control stopped; command withheld")

        reply = perform(hid, action, args, guard=guard, on_unknown=self.mark_unknown)
        if legacy and not reply["outcome_unknown"]:
            reply.update(cmd=action, reply=("[OK] " if reply["ok"] else "[ERR] ") + action)
        return reply

    def _settled(
        self, after_ns: int, generation: str, ticket: _Ticket | None,
        deadline: float, guard: Callable[[], None],
    ) -> LiveJPEG:
        def read() -> LiveJPEG:
            guard()
            return self._read_frame(deadline)

        return wait_settled_jpeg(
            read, after_ns=after_ns, generation=generation, deadline=deadline,
            dimensions=(ticket.width, ticket.height) if ticket else None,
        )

    @staticmethod
    def _image(frame: LiveJPEG) -> dict[str, Any]:
        return {
            "jpeg_base64": base64.b64encode(frame.raw).decode("ascii"),
            "width": frame.width, "height": frame.height, "generation": frame.generation,
            "captured_ns": frame.mtime_ns, "age_ms": (time.time_ns() - frame.mtime_ns + 999999) // 1000000,
        }

    def _issue(
        self, frame: LiveJPEG, epoch: str, *, list_request: bool = False, lease_id: str | None = None,
        deadline: float | None = None, guard: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        # Only the terminal sample is actionable. Never re-read live_jpeg()
        # after encoding: pixels, ticket and producer metadata must be atomic.
        ticket = _Ticket.observe(frame)
        if guard:
            guard()
        with self._lock:
            self._hub.lease.check_locked(list_request=list_request, lease_id=lease_id)
            if deadline is not None and time.perf_counter() >= deadline:
                raise TimeoutError
            if epoch != self._epoch or not self._current(ticket) or not ticket._within_limits(frame):
                raise ControlDenied("Observation invalidated; observe again")
            frame_id = secrets.token_hex(16)
            self._tickets[frame_id] = ticket  # reserve() already retired all old tickets
            return {
                "control_epoch": epoch, "frame_id": frame_id, "width": frame.width, "height": frame.height,
                "generation": frame.generation, "captured_ns": frame.mtime_ns,
                "age_ms": (time.time_ns() - frame.mtime_ns + 999999) // 1000000,
            }

    def _enter_after_text(
        self, first: dict[str, Any], original: _Ticket, guard: Callable[[], None],
    ) -> dict[str, Any]:
        """Legacy opt-in only. Enter needs a second, post-ACK observation of the same UI."""
        try:
            guard()
            current = self._settled(time.time_ns(), original.generation, original,
                                    time.perf_counter() + _SETTLE_TIMEOUT_S, guard)
            if not original.matches(current):
                raise ControlDenied("Text sent; page changed")
            ticket = _Ticket.observe(current)
            hid, _ = self._prepare("enter", ticket)
            guard()
            first["observation"] = "ready"
            enter = self.dispatch(hid, "enter", (), legacy=True)
        except Exception as exc:
            first["observation"] = "timeout" if isinstance(exc, FrameTimeout) else "interrupted"
            enter = outcome("enter", "rejected", "Text sent; Enter withheld")
        return {**compound("type", first, enter), "cmd": "type + enter"}

    def execute(self, payload: dict[str, Any], *, legacy: bool = False) -> dict[str, Any]:
        action, args = _command(payload, legacy=legacy)
        with self.reserve(payload["control_epoch"], payload.get("frame_id")) as (epoch, ticket):
            hid, sample = self._prepare(action, ticket)
            if action == "auto_orient":
                assert ticket is not None
                landscape = self._hub.cfg.landscape_orient
                args = ((landscape if landscape in (1, 2) else 1) if ticket.width > ticket.height else 0,)
            observe = payload.get("return_screen", False)
            # Do not require a live screen to send Home, including a wake attempt.
            generation = ticket.generation if ticket else "0"
            if observe and ticket is None:
                generation = getattr(self._hub._screen, "observed_generation", "0")

            def guard() -> None:
                if epoch != self.epoch:
                    raise ControlDenied("Control stopped; command withheld")

            guard()
            if ticket and sample and (not self._current(ticket) or not ticket._within_limits(sample)):
                raise ControlDenied("Frame expired or changed; observe again")
            after_ns = time.time_ns()
            reply = self.dispatch(hid, action, args, legacy=legacy)
            if legacy and ticket is not None:
                if action == "auto_orient":
                    reply.update(orient=args[0], width=ticket.width, height=ticket.height)
                if action == "type" and payload.get("enter") and reply["ok"]:
                    reply = self._enter_after_text(reply, ticket, guard)
                    after_ns = time.time_ns()
            if not observe:
                return reply
            if not reply["ok"]:
                return {**reply, "screen": {"status": "not_attempted"}}
            # The action is already acknowledged. Observation failure must not
            # be turned into a failed/ambiguous action or a reason to retry it.
            try:
                frame = self._settled(after_ns, generation, ticket, time.perf_counter() + _SETTLE_TIMEOUT_S, guard)
                if len(frame.raw) > _MAX_RAW_BYTES:
                    screen = {"status": "byte_limit"}
                else:
                    screen = {"status": "ready", **self._image(frame), **self._issue(frame, epoch)}
            except FrameTimeout:
                screen = {"status": "timeout"}
            except ControlDenied:
                screen = {"status": "interrupted"}
            except Exception:
                screen = {"status": "unavailable"}
            return {**reply, "observation": screen["status"], "screen": screen}

    def read_list(
        self, payload: dict[str, Any], *, cancelled: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """At most three fixed 0x0D swipes, each fenced like a fresh manual input."""
        maximum = payload.get("max_pages", 4)
        direction = payload.get("direction", "up")
        lease_id = payload.get("lease_id")
        if (payload.keys() - {"control_epoch", "frame_id", "lease_id", "max_pages", "direction"}
                or not all(isinstance(payload.get(k), str) and payload[k] for k in ("control_epoch", "frame_id"))
                or ("lease_id" in payload and (not isinstance(lease_id, str) or not lease_id))
                or type(maximum) is not int or not 1 <= maximum <= 4 or direction not in ("up", "down")):
            raise ValueError
        swipe = (500, 750, 500, 250, 260) if direction == "up" else (500, 250, 500, 750, 260)
        deadline = time.perf_counter() + _LIST_BUDGET_S
        frames: list[dict[str, Any]] = []
        seen: list[_Ticket] = []
        sizes: list[int] = []
        steps: list[dict[str, Any]] = []
        swipes = 0

        def finish(reason: str, final: dict[str, Any] | None = None) -> dict[str, Any]:
            return {"ok": final is not None, "reason": reason, "pages": len(frames), "swipes": swipes,
                    "outcome_unknown": reason == "unknown", "frames": frames, "final": final,
                    "outcome": steps[-1]["outcome"] if steps else None, "steps": steps,
                    "observation": "ready" if final is not None else reason, "goal_verification": "unverified"}

        with self.reserve(payload["control_epoch"], payload["frame_id"],
                          list_request=True, lease_id=lease_id) as (epoch, initial):
            assert initial is not None

            def guard() -> None:
                if cancelled is not None and cancelled():
                    raise ControlDenied("List cancelled")
                with self._lock:
                    self._hub.lease.check_locked(list_request=True, lease_id=lease_id)
                    if self._epoch != epoch:
                        raise ControlDenied("List interrupted")
                if time.perf_counter() >= deadline:
                    raise TimeoutError

            try:
                guard()
                frame = self._read_frame(deadline)
                if not initial.matches(frame) or not self._current(initial):
                    raise ControlDenied("Frame no longer matches")
                while True:
                    guard()
                    current = _Ticket.observe(frame)
                    same = next((i for i, page in enumerate(seen)
                                 if cv2.mean(cv2.absdiff(page.thumbnail, current.thumbnail))[0]
                                 < _VISUAL_MAD_THRESHOLD), None)
                    index = len(seen) if same is None else same
                    total = sum(sizes) + len(frame.raw) - (sizes[index] if same is not None else 0)
                    if total > _MAX_RAW_BYTES:
                        return finish("byte_limit")
                    # Replace a duplicate in place: retain order while returning the exact
                    # current JPEG and pointing the final ticket at that image only.
                    if same is not None:
                        frames[index] = self._image(frame)
                        reason = "unchanged" if index == len(seen) - 1 else "duplicate"
                    else:
                        seen.append(current)
                        frames.append(self._image(frame))
                        sizes.append(len(frame.raw))
                        reason = "max_pages"
                    if same is not None or len(seen) >= maximum:
                        guard()
                        final = self._issue(frame, epoch, list_request=True, lease_id=lease_id,
                                            deadline=deadline, guard=guard)
                        return finish(reason, {"index": index, **final})
                    if total >= _MAX_RAW_BYTES:
                        return finish("byte_limit")
                    guard()
                    hid, sample = self._prepare("swipe", current, deadline)
                    assert sample is not None
                    if not swipes and not initial.matches(sample):
                        return finish("interrupted")
                    guard()
                    if time.perf_counter() + _SETTLE_TIMEOUT_S + 0.26 >= deadline:
                        return finish("deadline")
                    # A concurrent status probe can observe a generation jump
                    # while the last lease/cancellation check is in progress.
                    if (not self._current(current) or not current._within_limits(sample)
                            or (not swipes and not initial._within_limits(sample))):
                        return finish("interrupted")
                    after_ns = time.time_ns()
                    ack = self.dispatch(hid, "swipe", swipe)
                    steps.append(ack)
                    if not ack["ok"]:
                        return finish("unknown" if ack["outcome_unknown"] else "rejected")
                    swipes += 1
                    frame = self._settled(after_ns, current.generation, current,
                                          min(deadline, time.perf_counter() + _SETTLE_TIMEOUT_S), guard)
            except FrameTimeout:
                return finish("deadline" if time.perf_counter() >= deadline else "timeout")
            except TimeoutError:
                return finish("deadline")
            except ControlDenied:
                return finish("interrupted")
            except Exception:
                return finish("unavailable")

    def stop(self) -> dict[str, Any]:
        with self._lock:
            if self._hub._closed:
                raise ControlDenied("Controller closed")
            self._stopping += 1
            self.latch_locked()
            epoch = self._epoch
        try:
            try:
                run = self._hub.stop_run()
            finally:
                voice = self._hub.stop_call("manual_stop", hangup_device=False, wait=False)
            return {"ok": True, "control_epoch": epoch, "stopped": True, "abort_inflight": False,
                    "run_stop_requested": run["ok"],
                    "voice_stop_requested": voice["ok"], "device_hangup_requested": False,
                    "stop_state": "requested"}
        finally:
            with self._lock:
                self._stopping -= 1
