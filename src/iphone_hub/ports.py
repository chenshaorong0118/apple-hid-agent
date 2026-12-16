from __future__ import annotations

from threading import Lock
from typing import TYPE_CHECKING, Any, Callable, Protocol, runtime_checkable

from . import bt_audio

if TYPE_CHECKING:
    from .hid import HIDResult
    from .screen import Frame, LiveJPEG


@runtime_checkable
class ScreenSource(Protocol):
    def grab(self, target_width: int = 540) -> Frame: ...
    def wait_settled(self, timeout_s: float = 1.2, stable_ms: int = 220) -> Frame: ...
    def wait_region_settled(self, roi, baseline_bgr, **kwargs) -> Frame: ...
    def latest_jpeg(self) -> bytes | None: ...
    def live_jpeg(self) -> LiveJPEG: ...
    def status(self) -> dict[str, Any]: ...
    def close(self) -> None: ...


@runtime_checkable
class HIDActuator(Protocol):
    def status(self) -> HIDResult: ...
    def status_info(self) -> dict[str, Any]: ...
    def set_orient(self, orient: int) -> HIDResult: ...
    def tap(self, x1000: int, y1000: int, hold_ms: int = 45) -> HIDResult: ...
    def hold(self, x1000: int, y1000: int, hold_ms: int = 800) -> HIDResult: ...
    def swipe(self, x1: int, y1: int, x2: int, y2: int, ms: int = 260) -> HIDResult: ...
    def pinch(self, cx: int, cy: int, r1: int, r2: int, ms: int = 360) -> HIDResult: ...
    def type_text(self, text: str) -> HIDResult: ...
    def key(self, combo: str) -> HIDResult: ...
    def clear(self) -> HIDResult: ...
    def home(self) -> HIDResult: ...
    def back(self) -> HIDResult: ...
    def close(self) -> None: ...


@runtime_checkable
class AudioStream(Protocol):
    """Full-duplex 24 kHz mono s16le PCM. Reads return empty bytes at EOF."""

    async def start(self) -> None: ...
    async def read_pcm(self, nbytes: int) -> bytes: ...
    async def write_pcm(self, pcm: bytes) -> None: ...
    async def close(self) -> None: ...


@runtime_checkable
class AudioBridge(Protocol):
    def status(self) -> dict[str, Any]: ...
    def ensure_route(self) -> dict[str, Any]: ...
    def enable_pairing(self, timeout_s: int = 180) -> dict[str, Any]: ...
    def inspect_hfp(self) -> dict[str, Any]: ...


class DisabledAudio:
    def status(self):
        return dict(disabled=True, bt_audio_ready=False, hfp_link_ready=False,
                    bluetooth={"controller": {}}, pipewire={})

    def ensure_route(self):
        return {"ok": False, "error": "HFP disabled. On Linux install with --with-hfp."}

    def enable_pairing(self, timeout_s=180):
        return self.ensure_route()

    def inspect_hfp(self):
        return self.ensure_route()


class PipeWireAudioBridge:
    """Delegate to bt_audio, resolving functions at call time."""

    def __init__(self, lookup: Callable[[str], Callable[..., Any]] = vars(bt_audio).__getitem__) -> None:
        self._lookup = lookup
        self._lock = Lock()
        self._selection: bt_audio.HFPSelection | None = None

    def for_call(self) -> PipeWireAudioBridge:
        bridge = PipeWireAudioBridge(self._lookup)
        bridge._selection = bt_audio.HFPSelection()
        return bridge

    @property
    def disconnected(self) -> bool:
        return self._selection is not None and self._selection.retired

    def _probe(self, name: str) -> dict[str, Any]:
        # Only this bridge is serialized. Do not hold the controller's call
        # lock while polling or repairing this call's graph.
        with self._lock:
            probe = self._lookup(name)
            return probe() if self._selection is None else probe(selection=self._selection)

    def status(self) -> dict[str, Any]:
        return self._probe("collect_audio_status")

    def ensure_route(self) -> dict[str, Any]:
        return self._probe("ensure_hfp_routing")

    def enable_pairing(self, timeout_s: int = 180) -> dict[str, Any]:
        return self._lookup("enable_bt_pairing")(timeout_s)

    def inspect_hfp(self) -> dict[str, Any]:
        return self._probe("inspect_pipewire_hfp")
