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
    "writer_endpoint": "/api/kvm/writer", "writer_header": "X-Writer-Token",
    "operator_device_confirmation": True, "abort_inflight": False,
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


class ActionGate:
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
        self._reserved_epoch: str | None = None
        self._stopping = 0
        self.inhibited = threading.Event()
        self._dispatch_thread: threading.Thread | None = None

    @property
    def epoch(self) -> str:
        with self._lock:
            return self._epoch

    def latch_locked(self) -> None:
        """Fence existing claims and future mutations under the job lock."""
        self.inhibited.set()
        self._hub.links.clear_locked()
        self._hub.lease.revoke_locked()
        self._hub.writers.release_locked(self._hub.writers.active)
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
        writers = self._hub.writers
        return (self._writing or self._stopping > 0 or not writers.owns_locked()
                or (self._hub._job_state["running"] and not writers.is_worker_locked()))

    def _retire(self) -> None:
        self._tickets.clear()
        self._web_tickets.clear()
        self._revision += 1  # Also retire concurrent frame reads that haven't finished yet.

    def _check_writer_locked(self) -> None:
        writers = self._hub.writers
        writers.check_locked()
        if self._hub._job_state["running"] and (
                not writers.is_worker_locked() or self._hub._stop_event.is_set()):
            raise ControlDenied("Task cancelled or controller busy")

    @contextmanager
    def reserve(
        self, epoch: str | None = None, frame_id: str | None = None, *,
        list_request: bool = False, lease_id: str | None = None,
    ) -> Iterator[tuple[str, _Ticket | None]]:
        with self._lock:
            self._hub.lease.check_locked(list_request=list_request, lease_id=lease_id)
            self._check_writer_locked()
            if self._busy() or (self._hub.lease.has_writers_locked() and self._hub.writers.active is None):
                raise ControlDenied("Controller busy; input not queued")
            if epoch is not None and epoch != self._epoch:
                raise ControlDenied("Control stopped; refresh status")
            ticket = (self._tickets.get(frame_id) or self._web_tickets.get(frame_id)) if frame_id is not None else None
            if frame_id is not None and ticket is None:
                raise ControlDenied("Invalid or consumed frame; observe again")
            if self.inhibited.is_set() or self._hub._closed:
                raise ControlDenied("Emergency stop latched; operator rearm required")
            self._writing = True
            self._reserved_epoch = self._epoch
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
                self._dispatch_thread = None
                self._writing = False
                self._reserved_epoch = None

    def hid_status(self, *, wait_for_probe: bool = False) -> dict[str, Any]:
        # UI polling must not queue behind a list. An admitted task can wait for
        # an existing read-only poll instead of treating contention as BLE loss.
        if not self._serial.acquire(timeout=3.0 if wait_for_probe else 0.0):
            return {"ok": False, "busy": True, "ble_connected": None}
        try:
            status = self._hub._get_hid().status_info()
            self._hub.links.ble(status)
            return status
        except Exception:
            self._hub.links.ble({})
            raise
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
        self._hub.links.screen_status(screen)
        connected = screen.get("airplay_connected") is True
        generation = screen.get("frame_generation", "0")
        age = screen.get("frame_age_ms")
        age = round(age) if type(age) in (int, float) and 0 <= age < 1e12 else None
        with self._lock:
            lease = self._hub.lease.status_locked()
            writer = self._hub.writers.status_locked()
            busy = self._busy() or probing_busy
            live = (connected and screen.get("has_frame") is True and age is not None
                    and age <= MAX_FRAME_AGE_S * 1000 and time.time_ns() - age * 1_000_000 > self._after_unknown_ns)
            if revision == self._revision and (not live or (not ble and not probing_busy)):
                self._retire()
            return {
                **({"lease": lease} if lease else {}),
                **({"writer": writer} if writer else {}),
                "ok": True, "control_epoch": self._epoch, "busy": busy, "ble_connected": ble,
                "control_capabilities": dict(CAPABILITIES),
                "stopped": self.inhibited.is_set(), "abort_inflight": False,
                "needs_observation": self._needs_observation,
                "ready": live and ble and not busy and not self.inhibited.is_set() and not self._needs_observation,
                "screen": {"ready": live, "connected": connected, "age_ms": age,
                           "state": screen.get("frame_state") if screen.get("frame_state") in
                           ("live", "stale", "waiting_new_frame") else "unavailable",
                           "generation": generation if isinstance(generation, str) and generation.isdecimal() else None},
            }

    def _read_frame(self, deadline: float | None = None, *, revision: int | None = None) -> LiveJPEG:
        # Backends without atomic sampling cannot authorize manual control.
        screen = self._hub._screen
        try:
            bounded = getattr(screen, "live_jpeg_before", None)
            frame = bounded(deadline) if deadline is not None and bounded else screen.live_jpeg()
        except Exception:
            frame = None
        if (isinstance(frame, LiveJPEG) and type(frame.mtime_ns) is int and frame.mtime_ns > self._after_unknown_ns
                and isinstance(frame.generation, str) and frame.generation.isascii() and frame.generation.isdecimal()
                and type(frame.width) is int and type(frame.height) is int and 0 < frame.width and 0 < frame.height):
            with self._lock:
                if revision is not None and revision != self._revision:
                    raise ControlDenied("Observation invalidated; observe again")
                self._hub.links.screen_locked(frame.generation)
            return frame
        # An ordinary frame request may be the first indication of a disconnect.
        # Never let a late reader change the link state of a replacement writer.
        status = screen_status(screen) if frame is None and deadline is None else None
        with self._lock:
            if revision is None or revision == self._revision:
                if status is not None:
                    self._hub.links.screen_status_locked(status)
                self._retire()
        raise ControlDenied("No trusted live frame; observe again")

    def _current(self, ticket: _Ticket) -> bool:
        return getattr(self._hub._screen, "observed_generation", ticket.generation) == ticket.generation

    def frame(self, pool: str = "control") -> tuple[bytes, dict[str, str]]:
        if pool not in ("web", "control", "observer"):
            raise ValueError
        observer = pool == "observer"
        tickets = self._web_tickets if pool == "web" else self._tickets
        with self._lock:
            self._hub.lease.status_locked()
            if not observer:
                self._check_writer_locked()
            if self._hub._closed or (not observer and self._busy()):
                raise ControlDenied("Controller busy")
            revision = self._revision
        frame = self._read_frame(revision=revision)
        ticket = _Ticket.observe(frame)
        frame_id = None if observer else secrets.token_hex(16)
        with self._lock:
            self._hub.lease.status_locked()
            age = time.time_ns() - ticket.mtime_ns
            if self._revision != revision or not self._current(ticket) or not 0 <= age <= _MAX_AGE_NS:
                raise ControlDenied("Observation invalidated; observe again")
            if frame_id is not None:
                # Only a signed, newly produced sample lifts the cross-entry fence.
                self._needs_observation = False
                if len(tickets) >= _MAX_TICKETS:
                    del tickets[next(iter(tickets))]
                tickets[frame_id] = ticket
            return frame.raw, {
                **({"X-Frame-Id": frame_id} if frame_id else {"X-Frame-Read-Only": "true"}),
                "X-Control-Epoch": self._epoch,
                "X-Frame-Captured-Ns": str(ticket.mtime_ns),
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
            self._hub.links.ble(st)
            if st.get("ok") is not True or st.get("ble_connected") is not True:
                raise ValueError
        except Exception:
            self._hub.links.ble({})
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

    def confirm_device(self, epoch: str, frame_id: str) -> dict[str, Any]:
        """Local operator assertion, scoped to this observed set of links."""
        with self.reserve(epoch, frame_id) as (_, ticket):
            if ticket is None:
                raise ControlDenied("Observe the current phone first")
            with self._lock:
                owner = self._hub.writers.check_locked()
                # The previous call's PipeWire selection deliberately latches disconnect.
                bridge = self._hub.audio if owner and owner.session is not None else self._hub._idle_audio
                revision = self._hub.links.revision
            self._hub.links.hfp(bridge.inspect_hfp())
            self._prepare("confirm", ticket)
            with self._lock:
                self._check_writer_locked()
                if (epoch != self._epoch or self.inhibited.is_set() or not self._current(ticket)
                        or revision != self._hub.links.revision):
                    raise ControlDenied("Device changed")
                self._hub.links.confirm_locked()
                return {"ok": True, "device_association": self._hub.links.status_locked()}

    def verify_dial(self, owner) -> None:
        """Before planning and before each auto-dial write, including text and keys."""
        if self._hub.mock:
            return
        self._hub.links.hfp(self._hub.audio.inspect_hfp())
        self._read_frame()
        with self._lock:
            if (owner is None or owner is not self._hub.writers.check_locked(voice=True)
                    or owner.session is not self._hub._call
                    or owner.stopping or self._hub._stop_event.is_set()):
                raise ControlDenied("Call replaced or stopped")
            self._hub.links.require_locked()

    def hangup_ticket(self, source: LiveJPEG | None) -> _Ticket:
        if source is None or not self._writing:
            raise ControlDenied("No original call observation")
        return _Ticket.observe(source)

    def verified_tap(self, ticket: _Ticket, spot: tuple[int, int],
                     validate: Callable[[LiveJPEG], bool]) -> tuple[int, dict[str, Any]]:
        hid, sample = self._prepare("tap", ticket)
        if sample is None or not validate(sample) or not self._current(ticket) or not ticket._within_limits(sample):
            raise ControlDenied("Hangup control no longer confirmed")
        with self._lock:
            if not self._hub.mock:
                self._hub.links.require_locked()
        return time.time_ns(), self.dispatch(hid, "tap", spot)

    def drain(self) -> None:
        """Allow short operations to retire. The closed fence remains on timeout."""
        if self._serial.acquire(timeout=0.25):
            self._serial.release()

    def mark_unknown(self) -> None:
        with self._lock:
            self._after_unknown_ns = time.time_ns()
            self._needs_observation = True
            owner = self._hub.writers.active
            if owner is not None:
                self._hub.writers.release_locked(owner, interrupt=owner.scope == "call")
            elif not self.inhibited.is_set():
                self._epoch = secrets.token_hex(16)
            self._retire()

    def _commit_locked(self) -> None:
        self._hub.lease.status_locked()  # Expiry also rotates the epoch of a bounded read-list.
        self._check_writer_locked()
        if (self.inhibited.is_set() or not self._writing or self._needs_observation
                or self._epoch != self._reserved_epoch or self._hub._closed):
            raise ControlDenied("Control stopped. Command withheld.")

    def serial_inhibited(self) -> bool:
        """The driver's final check, after any reconnect and read-only probe."""
        with self._lock:
            if self._dispatch_thread is not threading.current_thread():
                return True
            try:
                self._commit_locked()
            except ControlDenied:
                return True
            return not self._hub.links.same_serial_locked()

    def dispatch(self, hid: HIDActuator, action: str, args: tuple, *, legacy: bool = False) -> dict[str, Any]:
        """Commit a validated action during an active reservation."""
        def guard() -> None:
            with self._lock:
                self._commit_locked()
                self._dispatch_thread = threading.current_thread()

        try:
            reply = perform(hid, action, args, guard=guard, on_unknown=self.mark_unknown)
        finally:
            with self._lock:
                self._dispatch_thread = None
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

    def begin_observation(self, epoch: str) -> int:
        with self._lock:
            self._check_writer_locked()
            if self._busy() or self.inhibited.is_set() or self._needs_observation or epoch != self._epoch:
                raise ControlDenied("Observation interrupted")
            return self._revision

    def issue_observation(self, frame: LiveJPEG, epoch: str, revision: int) -> str:
        return self._issue(frame, epoch, revision=revision)["frame_id"]

    def _issue(
        self, frame: LiveJPEG, epoch: str, *, list_request: bool = False, lease_id: str | None = None,
        deadline: float | None = None, guard: Callable[[], None] | None = None, revision: int | None = None,
    ) -> dict[str, Any]:
        # Only the terminal sample is actionable. Never re-read live_jpeg()
        # after encoding: pixels, ticket and producer metadata must be atomic.
        ticket = _Ticket.observe(frame)
        if guard:
            guard()
        with self._lock:
            if epoch != self._epoch or (revision is not None and revision != self._revision):
                raise ControlDenied("Observation invalidated; observe again")
            self._hub.links.screen_locked(frame.generation)
            self._hub.lease.check_locked(list_request=list_request, lease_id=lease_id)
            self._check_writer_locked()
            if deadline is not None and time.perf_counter() >= deadline:
                raise TimeoutError
            if (epoch != self._epoch or not self._current(ticket) or not ticket._within_limits(frame)
                    or self._needs_observation or frame.mtime_ns <= self._after_unknown_ns
                    or (revision is not None and revision != self._revision)):
                raise ControlDenied("Observation invalidated; observe again")
            if len(self._tickets) >= _MAX_TICKETS:
                del self._tickets[next(iter(self._tickets))]
            frame_id = secrets.token_hex(16)
            self._tickets[frame_id] = ticket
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

    def execute(
        self, payload: dict[str, Any], *, legacy: bool = False, exact: LiveJPEG | None = None,
    ) -> dict[str, Any]:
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
            if exact is not None and (sample is None or sample.raw != exact.raw
                                      or sample.generation != exact.generation or sample.mtime_ns < exact.mtime_ns
                                      or not 0 <= time.time_ns() - exact.mtime_ns <= _MAX_AGE_NS):
                raise ControlDenied("Scanned JPEG changed; action withheld")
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
            partial = swipes > 0 and bool(steps) and steps[-1]["outcome"] == "rejected"
            return {"ok": final is not None, "reason": reason, "pages": len(frames), "swipes": swipes,
                    "outcome_unknown": reason == "unknown", "frames": frames, "final": final,
                    "outcome": "partial" if partial else steps[-1]["outcome"] if steps else None, "steps": steps,
                    "partial": partial or (swipes > 0 and reason == "unknown"),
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


# Preserve the public import used by older adapters.
ManualControl = ActionGate
