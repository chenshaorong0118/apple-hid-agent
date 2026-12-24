from __future__ import annotations

import asyncio
from threading import Lock
from typing import Any, Callable

from . import bt_audio
from .bt_audio import FROM_PHONE_SINK, TO_PHONE_SINK
from .ports import AudioBridge
from .voice_dsp import SAMPLE_RATE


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


class PipeWireAudioStream:
    """Capture and play mono PCM through a pair of pw-cat processes."""

    def __init__(self, audio_mode: str = "bluetooth", audio_bridge: AudioBridge | None = None) -> None:
        self.audio_mode = audio_mode
        self._bridge = audio_bridge if audio_bridge is not None else PipeWireAudioBridge()
        self._rx_proc: asyncio.subprocess.Process | None = None
        self._tx_proc: asyncio.subprocess.Process | None = None
        self._read_lock = asyncio.Lock()
        self._close_lock = asyncio.Lock()

    _pw_env = staticmethod(bt_audio._pw_env)

    def _resolve_pw_targets(self) -> tuple[list[str], list[str]]:
        mode = self.audio_mode.lower()
        if mode not in {"bluetooth", "usb", "local"}:
            raise ValueError("Unknown audio mode")
        if mode == "usb":
            pw = self._bridge.inspect_hfp()
            sources, sinks = pw.get("usb_sources") or [], pw.get("usb_sinks") or []
            if len(sources) != 1 or len(sinks) != 1:
                raise RuntimeError("USB audio requires exactly one source and one sink")
            src, snk = sources[0].get("name"), sinks[0].get("name")
            if not all(isinstance(name, str) and name.strip() and name != "0" for name in (src, snk)):
                raise RuntimeError("USB audio requires named source and sink targets")
            # Node IDs identify endpoints. A common device ID identifies a pair.
            matched = False
            for key in ("device.id", "device_id", "card_id"):
                left, right = sources[0].get(key), sinks[0].get(key)
                if left is None and right is None:
                    continue
                if not all(type(v) in (str, int) and len(str(v)) <= 10 and str(v).isascii() and str(v).isdecimal()
                           and 0 <= int(v) < 0xFFFFFFFF for v in (left, right)):
                    raise RuntimeError("USB audio device identity unavailable")
                if int(left) != int(right):
                    raise RuntimeError("USB audio source and sink belong to different devices")
                matched = True
            if not matched:
                raise RuntimeError("USB audio device identity unavailable")

        # Old pw-cat treats "-" as raw PCM but rejects --raw. New pw-cat
        # needs the option; keep it if probing fails rather than risk AU data.
        rc, help_text = bt_audio._run(["pw-cat", "--help"], timeout=2.0)
        options = set(help_text.split())
        legacy = rc == 0 and {"--record", "--playback", "--format"} <= options and "--raw" not in options
        pcm = ["--rate", str(SAMPLE_RATE), "--channels", "1", "--format", "s16", "--latency", "20ms"]
        if not legacy:
            pcm.insert(0, "--raw")
        base_rx = ["pw-cat", "--record", *pcm]
        base_tx = ["pw-cat", "--playback", *pcm]

        if mode == "bluetooth":
            rx = base_rx + ["--target", FROM_PHONE_SINK, "-P", '{ stream.capture.sink=true node.name="iphone-hub-rx" }', "-"]
            tx = base_tx + ["--target", TO_PHONE_SINK, "-P", '{ node.name="iphone-hub-tx" }', "-"]
            return rx, tx
        if mode == "usb":
            base_rx.extend(["--target", src])
            base_tx.extend(["--target", snk])
        rx = base_rx + ["-P", '{ node.name="iphone-hub-rx" }', "-"]
        tx = base_tx + ["-P", '{ node.name="iphone-hub-tx" }', "-"]
        return rx, tx

    async def start(self) -> None:
        rx_cmd, tx_cmd = await asyncio.to_thread(self._resolve_pw_targets)
        env = self._pw_env()
        self._rx_proc = await asyncio.create_subprocess_exec(
            *rx_cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=env
        )
        self._tx_proc = await asyncio.create_subprocess_exec(
            *tx_cmd, stdin=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=env
        )

    async def read_pcm(self, nbytes: int) -> bytes:
        async with self._read_lock:
            if self._rx_proc is None:
                return b""
            assert self._rx_proc.stdout is not None
            return await self._rx_proc.stdout.read(nbytes)

    async def write_pcm(self, pcm: bytes) -> None:
        assert self._tx_proc is not None and self._tx_proc.stdin is not None
        self._tx_proc.stdin.write(pcm)
        await self._tx_proc.stdin.drain()

    async def _drain(self, proc: asyncio.subprocess.Process) -> None:
        # communicate() must not race a pending read_pcm() on the same pipe.
        async with self._read_lock:
            await proc.communicate()

    async def close(self) -> None:
        # Both async_stop and the voice thread's finalizer may call close.
        async with self._close_lock:
            rx, tx = self._rx_proc, self._tx_proc
            self._rx_proc = self._tx_proc = None
            if tx is not None and tx.stdin is not None and tx.returncode is None:
                tx.stdin.close()
            for proc in (rx, tx):
                if proc is None:
                    continue
                if proc.returncode is None:
                    try:
                        proc.terminate()
                    except ProcessLookupError:
                        pass
                elif proc.stdout is None or proc.stdout.at_eof():
                    continue
                # Even an exited recorder can leave a paused, buffered pipe.
                try:
                    await asyncio.wait_for(self._drain(proc), timeout=1.5)
                except asyncio.TimeoutError:
                    if proc.returncode is None:
                        try:
                            proc.kill()
                        except ProcessLookupError:
                            pass
                    await self._drain(proc)
