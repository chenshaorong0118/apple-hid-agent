"""Live Linux ALSA microphone -> SDK Opus track, without transcription or audio files."""

import asyncio
import os
import shlex
from contextlib import asynccontextmanager

from skydive import AudioInput


async def chunks(stream):
    while True:
        yield await asyncio.wait_for(stream.readexactly(640), timeout=4)


def _mic_device():
    dev = os.getenv("SKYDIVE_MIC", "default").strip()
    if not dev or dev.startswith("-") or any(c in dev for c in "\r\n\0"):
        raise ValueError("Invalid SKYDIVE_MIC device")
    return dev


@asynccontextmanager
async def microphone(seconds=30):
    if not 5 <= seconds <= 120:
        raise ValueError("Unsupported duration; expected 5..120 seconds")
    host = os.getenv("IPHONE_HUB_SSH")
    cmd = [
        "arecord",
        "-q",
        "-D",
        _mic_device(),
        "-t",
        "raw",
        "-f",
        "S16_LE",
        "-c",
        "1",
        "-r",
        "16000",
        "--period-time=20000",
        "--buffer-time=100000",
        "-d",
        str(seconds + 18),
    ]
    if host:
        if host.startswith("-") or any(c.isspace() for c in host):
            raise ValueError("Invalid SSH alias")
        cmd = [
            "ssh",
            "-T",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "ConnectTimeout=6",
            host,
            "exec " + shlex.join(cmd),
        ]
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        limit=8192,
    )
    # Drain immediately, dropping setup audio and keeping only the newest ~300 ms.
    queue = asyncio.Queue(15)

    async def drain():
        try:
            async for chunk in chunks(proc.stdout):
                if queue.full():
                    queue.get_nowait()
                queue.put_nowait(chunk)
        finally:
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(None)

    async def live():
        while True:
            block = await asyncio.wait_for(queue.get(), timeout=4)
            if block is None:
                raise RuntimeError("Linux microphone offline")
            yield block

    worker = None
    mic = AudioInput(live(), sample_rate=16000)
    try:
        await asyncio.wait_for(proc.stdout.readexactly(640), timeout=9)
        worker = asyncio.create_task(drain())
        yield mic
    finally:
        if worker:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        if proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.communicate(), 2)
            except TimeoutError:
                proc.kill()
                await proc.communicate()
        await mic.aclose()
