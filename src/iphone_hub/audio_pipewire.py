from __future__ import annotations

import asyncio
import os

from .bt_audio import FROM_PHONE_SINK, TO_PHONE_SINK
from .ports import AudioBridge, PipeWireAudioBridge
from .voice_dsp import SAMPLE_RATE


class PipeWireAudioStream:
    """Capture and play mono PCM through a pair of pw-cat processes."""

    def __init__(self, audio_mode: str = "bluetooth", audio_bridge: AudioBridge | None = None) -> None:
        self.audio_mode = audio_mode
        self._bridge = audio_bridge if audio_bridge is not None else PipeWireAudioBridge()
        self._rx_proc: asyncio.subprocess.Process | None = None
        self._tx_proc: asyncio.subprocess.Process | None = None

    def _pw_env(self) -> dict[str, str]:
        env = dict(os.environ)
        if "XDG_RUNTIME_DIR" not in env:
            env["XDG_RUNTIME_DIR"] = f"/run/user/{os.getuid()}"
        return env

    def _resolve_pw_targets(self) -> tuple[list[str], list[str]]:
        base_rx = ["pw-cat", "--record", "--raw", "--rate", str(SAMPLE_RATE), "--channels", "1", "--format", "s16", "--latency", "20ms"]
        base_tx = ["pw-cat", "--playback", "--raw", "--rate", str(SAMPLE_RATE), "--channels", "1", "--format", "s16", "--latency", "20ms"]

        mode = self.audio_mode.lower()
        if mode == "bluetooth":
            rx = base_rx + ["--target", FROM_PHONE_SINK, "-P", '{ stream.capture.sink=true node.name="iphone-hub-rx" }', "-"]
            tx = base_tx + ["--target", TO_PHONE_SINK, "-P", '{ node.name="iphone-hub-tx" }', "-"]
            return rx, tx
        if mode == "usb":
            pw = self._bridge.inspect_hfp()
            src = pw["usb_sources"][0]["name"] if pw["usb_sources"] else None
            snk = pw["usb_sinks"][0]["name"] if pw["usb_sinks"] else None
            rx = base_rx + (["--target", src] if src else []) + ["-P", '{ node.name="iphone-hub-rx" }', "-"]
            tx = base_tx + (["--target", snk] if snk else []) + ["-P", '{ node.name="iphone-hub-tx" }', "-"]
            return rx, tx
        # local mic + speaker test mode
        rx = base_rx + ["-P", '{ node.name="iphone-hub-rx" }', "-"]
        tx = base_tx + ["-P", '{ node.name="iphone-hub-tx" }', "-"]
        return rx, tx

    async def start(self) -> None:
        rx_cmd, tx_cmd = self._resolve_pw_targets()
        env = self._pw_env()
        self._rx_proc = await asyncio.create_subprocess_exec(
            *rx_cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=env
        )
        self._tx_proc = await asyncio.create_subprocess_exec(
            *tx_cmd, stdin=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=env
        )

    async def read_pcm(self, nbytes: int) -> bytes:
        assert self._rx_proc is not None and self._rx_proc.stdout is not None
        return await self._rx_proc.stdout.read(nbytes)

    async def write_pcm(self, pcm: bytes) -> None:
        assert self._tx_proc is not None and self._tx_proc.stdin is not None
        self._tx_proc.stdin.write(pcm)
        await self._tx_proc.stdin.drain()

    async def close(self) -> None:
        for proc in (self._rx_proc, self._tx_proc):
            if proc is not None and proc.returncode is None:
                try:
                    proc.terminate()
                    await asyncio.wait_for(proc.wait(), timeout=1.5)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
        self._rx_proc = None
        self._tx_proc = None
