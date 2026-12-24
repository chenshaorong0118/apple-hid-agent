"""A task sees checked observations and a bounded action interface, never a serial handle."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any, Callable

from .action_result import ControlDenied, perform
from .hid import SerialHID
from .screen import Frame, LiveJPEG, ScreenUnavailable
from .writer_lease import Writer, as_writer

if TYPE_CHECKING:
    from .controller import HubController


_FIELDS = {
    "tap": ("x", "y"), "hold": ("x", "y", "ms"), "swipe": ("x1", "y1", "x2", "y2"),
    "pinch": ("cx", "cy", "r1", "r2"), "type": ("text",), "key": ("combo",),
    "orient": ("value",), "home": (), "back": (), "clear": (),
}


def task_payload(action: str, args: tuple, source: Frame | LiveJPEG, epoch: str) -> dict[str, Any]:
    sample = source if isinstance(source, LiveJPEG) else source.source
    if sample is None or not sample.frame_id:
        raise ControlDenied("No original observation for this action")
    if action not in _FIELDS or len(args) != len(_FIELDS[action]):
        raise ControlDenied("Unsupported task action")
    return {"action": action, "frame_id": sample.frame_id, "control_epoch": epoch,
            **dict(zip(_FIELDS[action], args, strict=True))}


class SimulatedInput:
    """Compatibility adapter for standalone offline loops with injected test actuators."""

    def __init__(self, hid, on_unknown: Callable[[], None] | None) -> None:
        if isinstance(hid, SerialHID):
            raise TypeError("A physical HID must be owned by a DeviceSession")
        self.hid = hid
        self._on_unknown = on_unknown or (lambda: None)

    def submit(self, action: str, args: tuple, source: Frame | LiveJPEG, guard: Callable[[], None]) -> dict:
        return perform(self.hid, action, args, guard=guard, on_unknown=self._on_unknown)

    def status_info(self) -> dict:
        return self.hid.status_info()


class TaskDevice:
    """Each source is signed at observation, before OCR, model calls and drift checks."""

    def __init__(self, hub: HubController, owner: Writer) -> None:
        self._gate = hub.manual
        self._screen = hub._screen
        self._owner = owner
        self._hub = hub
        self._stop = hub._stop_event

    @property
    def observed_generation(self):
        return getattr(self._screen, "observed_generation", None) or self.status().get("frame_generation", "0")

    @property
    def last_first_after(self):
        return getattr(self._screen, "last_first_after", None)

    @property
    def last_settle_mode(self):
        return getattr(self._screen, "last_settle_mode", None)

    def status(self):
        status = self._screen.status()
        self._hub.links.screen_status(status)
        return status

    def status_info(self):
        return self._gate.hid_status(wait_for_probe=True)

    def _capture(self, read, *args, **kwargs):
        with as_writer(self._owner):
            try:
                revision = self._gate.begin_observation(self._owner.epoch)
                item = read(*args, **kwargs)
                sample = item if isinstance(item, LiveJPEG) else item.source
                if sample is None:
                    raise ScreenUnavailable("Screen backend lacks producer identity")
                ticket = self._gate.issue_observation(sample, self._owner.epoch, revision)
            except ControlDenied as exc:
                raise ScreenUnavailable(str(exc)) from None
        bound = replace(sample, frame_id=ticket)
        return bound if isinstance(item, LiveJPEG) else replace(item, source=bound)

    def grab(self, target_width: int = 540) -> Frame:
        return self._capture(self._screen.grab, target_width=target_width)

    def grab_for_check(self, target_width: int) -> Frame:
        return self._screen.grab(target_width=target_width)

    def live_jpeg(self) -> LiveJPEG:
        return self._capture(self._screen.live_jpeg)

    def live_jpeg_before(self, deadline: float | None) -> LiveJPEG:
        read = getattr(self._screen, "live_jpeg_before", None)
        return self._capture(read, deadline) if read else self.live_jpeg()

    def wait_fast(self, **kwargs) -> Frame:
        return self._capture(self._screen.wait_fast, **kwargs)

    def wait_settled(self, **kwargs) -> Frame:
        return self._capture(self._screen.wait_settled, **kwargs)

    def wait_region_settled(self, *args, **kwargs) -> Frame:
        return self._capture(self._screen.wait_region_settled, *args, **kwargs)

    def wait_live_again(self, **kwargs) -> str:
        resume = getattr(self._screen, "wait_live_again", None)
        if resume is None:
            raise ScreenUnavailable("Screen unavailable")
        generation = resume(**kwargs)
        with self._hub._job_lock:
            self._hub.links.screen_locked(generation)
        return generation

    def submit(self, action: str, args: tuple, source: Frame | LiveJPEG, guard: Callable[[], None]) -> dict:
        payload = task_payload(action, args, source, self._owner.epoch)
        with as_writer(self._owner):
            guard()
            if self._owner.scope == "call":
                if self._stop is not self._hub._stop_event or not self._hub._job_state["running"]:
                    raise ControlDenied("Dial task no longer current")
                self._gate.verify_dial(self._owner)
            try:
                return self._gate.execute(payload, legacy=True,
                                          exact=source if isinstance(source, LiveJPEG) else None)
            except ValueError:
                raise ControlDenied("Invalid task action") from None
