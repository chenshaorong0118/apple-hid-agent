"""Launch a separate mock Hub, drive it with real SDK command projections."""

import asyncio
import json
import math
import os
import subprocess
import sys
import tempfile
from contextlib import AsyncExitStack
from pathlib import Path

from bridge import Bridge, Hub, Source, aiohttp, computer_actions
from phone_controls import SHORTCUTS, phone_context
from skydive import SkydiveSession, decode_batch
from skydive.frame_timing import FrameIndex, TimedH264Encoder


async def test(port):
    async with aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(force_close=True), trust_env=False
    ) as client, AsyncExitStack() as stack:
        hub = Hub(client, port)
        assert (await hub.status())["ready"]
        initial = hub.epoch
        await stack.enter_async_context(hub.writer())
        assert hub.epoch != initial and (await hub.status())["writer"]["held_by_client"]
        viewer = Hub(client, port)
        assert (await viewer.status())["busy"]
        preview, read_only = await viewer.frame()
        assert preview.width > 0 and read_only.frame is None
        try:
            await viewer.post("input", {"action": "home", "control_epoch": viewer.epoch})
        except RuntimeError:
            pass
        else:
            raise AssertionError("Observer sent input")
        print("PASS preview during another writer's session has no action ticket")
        source = Source(hub)
        index = FrameIndex()

        def fail(err):
            raise err

        enc = TimedH264Encoder(index, fail)
        video = await source.recv()
        encoded, _ = enc.encode(video, True)
        stamp = index._recent[-1]
        assert encoded and stamp.pts in source.pending
        print("H264", stamp.width, stamp.height, len(encoded), "packets")
        b = Bridge(source)

        def parse(k, **kw):
            msg = {
                "type": "computer.commands",
                "batch_seq": 1,
                "updates": [
                    {
                        "op": "ready",
                        "command_id": "test",
                        "command": dict(type="computer." + k, **kw),
                        "input_video_capture_ntp_ms": stamp.capture_ms,
                    }
                ],
            }
            update = decode_batch(json.dumps(msg)).updates[0]
            return computer_actions().project(update)

        click = parse("click", button="left")
        move = parse("move", x={"absolute": stamp.width // 2}, y={"absolute": stamp.height // 2})
        assert not await b.apply(click, stamp, True)
        assert not await b.apply(move, None, True)
        assert not await b.apply(parse("move", x={"absolute": stamp.width}, y={"absolute": 0}), stamp, True)
        assert await b.apply(move, stamp, True) and b.cursor[1:] == (500, 500)
        assert not await b.apply(click, stamp, False)
        assert await b.apply(move, stamp, True)
        assert await b.apply(click, stamp, True)
        assert not await b.apply(click, stamp, True)

        await asyncio.sleep(0.4)
        enc.encode(await source.recv(), True)
        stamp = index._recent[-1]
        drag = parse("drag", button="left")
        release = parse("release", button="left")
        assert not await b.apply(drag, stamp, True)
        assert await b.apply(move, stamp, True)
        assert await b.apply(drag, stamp, True)
        assert not await b.apply(release, stamp, True)
        assert await b.apply(move, stamp, True)
        assert await b.apply(drag, stamp, True)
        assert await b.apply(
            parse("move", x={"absolute": stamp.width // 2}, y={"absolute": stamp.height // 4}), stamp, True
        )
        entered = asyncio.Event()
        post = hub.post

        async def slow_post(path, data):
            entered.set()
            await asyncio.sleep(0.35)
            return await post(path, data)

        hub.post = slow_post
        gesture = asyncio.create_task(b.apply(release, stamp, True))
        await asyncio.wait_for(entered.wait(), 1)
        following = asyncio.create_task(source.recv())
        await asyncio.sleep(0.21)
        assert not following.done()
        assert await gesture
        hub.post = post
        after = await asyncio.wait_for(following, 2)
        assert after.pts in source.pending and stamp.pts not in source.pending
        print("PASS frame paused during swipe and resumed with fresh ticket")
        assert not await b.apply(release, stamp, True)
        print("PASS drag -> move -> release, reject missing, stationary and duplicate gestures")

        async def direct_text_post(path, data):
            assert data == dict(
                action="type", text=kw["text"], control_epoch=hub.epoch, frame_id=ticket.frame
            )
            return await post(path, data)

        for k, kw in [
            ("scroll", {"dx": 0, "dy": 120}),
            ("text", {"text": "Developer Mode"}),
            ("text", {"text": "你好 Hello こんにちは 안녕하세요 مرحبا"}),
        ]:
            await asyncio.sleep(0.35)
            video = await source.recv()
            enc.encode(video, True)
            stamp = index._recent[-1]
            print(k, stamp.pts, list(source.pending))
            if k == "text":
                ticket = source.pending[stamp.pts]
                hub.post = direct_text_post
            assert await b.apply(parse(k, **kw), stamp, True)
            hub.post = post
        print(
            "PASS mock Hub frame -> Skydive H.264 timestamp -> SDK actions -> Hub tap/swipe/type; "
            "duplicate, stale, observation and bounds checks"
        )

        await asyncio.sleep(0.4)
        enc.encode(await source.recv(), True)
        stamp = index._recent[-1]

        home_ticket = source.pending[stamp.pts]

        async def home_post(path, data):
            assert data == dict(action="home", control_epoch=hub.epoch, frame_id=home_ticket.frame)
            return await post(path, data)

        hub.post = home_post
        for k, y in [("move", 0.986), ("drag", None), ("move", 0.787), ("release", None)]:
            args = (
                dict(x={"absolute": stamp.width // 2}, y={"absolute": round(y * stamp.height)})
                if y
                else dict(button="left")
            )
            assert await b.apply(parse(k, **args), stamp, True)
        assert not await b.apply(release, stamp, True)
        print("PASS bottom-edge swipe -> ticketed Home, no duplicate")

        for key, action in SHORTCUTS.items():
            assert key + "=" + action in phone_context()
            await asyncio.sleep(0.35)
            enc.encode(await source.recv(), True)
            stamp = index._recent[-1]

            async def check_post(path, data):
                assert data["action"] == action and data.get("frame_id")
                return await post(path, data)

            hub.post = check_post
            command = parse("press", key=key)
            assert not await b.apply(command, stamp, False)
            assert await b.apply(command, stamp, True)
            assert not await b.apply(command, stamp, True)
        print("PASS all phone shortcuts, observation mode and stale commands")

        assert "key i" in phone_context() and "key o" in phone_context()

        def target(x, y):
            return parse(
                "move",
                x={"absolute": round(stamp.width * x / 1000)},
                y={"absolute": round(stamp.height * y / 1000)},
            )

        for key, cx, cy, r1, r2 in (("i", 500, 500, 100, 270), ("o", 200, 400, 180, 67)):
            await asyncio.sleep(0.55)
            enc.encode(await source.recv(), True)
            stamp = index._recent[-1]
            cmd = parse("press", key=key)
            assert not await b.apply(cmd, stamp, False)
            assert await b.apply(target(10, 500), stamp, True)
            assert not await b.apply(cmd, stamp, True)
            if key == "o":
                assert await b.apply(target(cx, cy), stamp, True)

            async def pinch_post(path, data):
                assert data == dict(
                    action="pinch",
                    cx=cx,
                    cy=cy,
                    r1=r1,
                    r2=r2,
                    ms=480,
                    control_epoch=hub.epoch,
                    frame_id=source_ticket.frame,
                )
                return await post(path, data)

            source_ticket = source.pending[stamp.pts]
            hub.post = pinch_post
            assert await b.apply(cmd, stamp, True)
            assert not await b.apply(cmd, stamp, True)
        print("PASS two-finger zoom in/out, cursor, bounds, no replay")

        for key, sign in (("r", 1), ("l", -1)):
            assert f"key {key} " in phone_context()
            await asyncio.sleep(0.65)
            enc.encode(await source.recv(), True)
            stamp = index._recent[-1]
            source_ticket = source.pending[stamp.pts]
            cmd = parse("press", key=key)
            assert not await b.apply(cmd, stamp, False)
            assert await b.apply(target(500, 30), stamp, True)
            assert not await b.apply(cmd, stamp, True)
            cx = 500 if sign > 0 else 200
            if sign < 0:
                assert await b.apply(target(cx, 500), stamp, True)

            async def rotate_post(path, data):
                angle = math.radians(data["degrees"] / 2)
                actual = 2 * math.degrees(math.atan(math.tan(angle) * stamp.height / stamp.width))
                assert abs(actual - sign * 45) < 2
                assert data == dict(
                    action="rotate",
                    cx=cx,
                    cy=500,
                    radius=min(210, cx - 35),
                    degrees=data["degrees"],
                    ms=600,
                    control_epoch=hub.epoch,
                    frame_id=source_ticket.frame,
                )
                return await post(path, data)

            hub.post = rotate_post
            assert await b.apply(cmd, stamp, True)
            assert not await b.apply(cmd, stamp, True)
        print("PASS two-finger rotation both directions, aspect, cursor, bounds, no replay")

        await source.aclose()

        class Done(Exception):
            pass

        async def local_signal(offer):
            assert "m=video" in offer.sdp and "H264/90000" in offer.sdp and "m=application" in offer.sdp
            raise Done

        try:
            async with SkydiveSession(
                local_signal, computer_actions(), video=Source(hub), instruction="test"
            ):
                raise AssertionError
        except Done:
            print("PASS local WebRTC offer: H264 + data channel; no external signaling")

        await stack.aclose()
        assert "writer" not in await hub.status()


if __name__ == "__main__":
    # Directly construct the server on port 0 so this check never targets a live Hub.
    with tempfile.TemporaryDirectory() as td:
        code = (
            "import sys, threading\n"
            "from iphone_hub.server import create_server, HubController\n"
            "from iphone_hub.config import Config\n"
            "ctrl = HubController(Config(), mock=True)\n"
            "server = create_server(ctrl, host='127.0.0.1', port=0)\n"
            "worker = threading.Thread(target=server.serve_forever, daemon=True)\n"
            "worker.start()\n"
            "print(server.server_port, flush=True)\n"
            "sys.stdin.buffer.read(1)\n"
            "server.shutdown()\n"
            "worker.join()\n"
            "server.server_close()\n"
            "ctrl.close()\n"
        )
        env = {"PATH": os.environ["PATH"], "HOME": td, "PYTHONPATH": str(Path(sys.argv[2]).resolve())}
        for key in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP"):
            if key in os.environ:
                env[key] = os.environ[key]
        proc = subprocess.Popen(
            [sys.argv[1], "-B", "-c", code], cwd=td, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )
        try:
            asyncio.run(test(int(proc.stdout.readline())))
        finally:
            # A Windows venv launcher may spawn a second process. Closing stdin
            # lets the actual server release its cwd before the directory is removed.
            try:
                proc.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate(timeout=5)
                raise
            if proc.returncode:
                raise RuntimeError(f"Offline hub exited with {proc.returncode}")
