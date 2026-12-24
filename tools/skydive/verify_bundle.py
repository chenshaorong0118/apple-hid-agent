"""Local aiortc peer. Does not use the SDK sign-in, a model, or any device."""

import asyncio
import json
import time

import aioice.ice
import av
from aiortc import RTCBundlePolicy, RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from bridge import Bridge, FrameNotReady, Source, Ticket
from PIL import Image
from rtc_path import config
from skydive import Answer, AudioInput, SkydiveSession, computer_actions


class Fake:
    def __init__(self):
        self.sent = []

    freeze_until = 0

    async def status(self):
        return dict(ready=time.monotonic() >= self.freeze_until, ble_connected=True)

    async def frame(self):
        if time.monotonic() < self.freeze_until:
            raise FrameNotReady("simulated loss")
        pic = Image.new("RGB", (498, 1080), "green")
        return av.VideoFrame.from_image(pic).reformat(format="yuv420p"), Ticket(
            "e", "t", 498, 1080, time.monotonic() + 3
        )

    async def post(self, path, data):
        self.sent.append(data)
        return True


async def check(policy, native=False):
    aioice.ice.get_host_addresses = lambda **kw: ["127.0.0.1"]
    peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    seen = asyncio.Event()
    result = asyncio.Event()
    heard = asyncio.Event()
    fake = Fake()
    source = Source(fake)
    bridge = Bridge(source)
    workers = set()

    @peer.on("track")
    def track(t):
        async def consume():
            image = await t.recv()
            assert (image.width, image.height) == (498, 1080)
            seen.set()

        async def audio():
            f = await t.recv()
            assert f.sample_rate == 48000 and f.samples > 0
            heard.set()

        if t.kind == "audio" and native:
            workers.add(asyncio.create_task(audio()))
        if t.kind == "video":
            workers.add(asyncio.create_task(consume()))

    inputs = []

    async def signal(offer):
        channel = peer.createDataChannel(offer.label, negotiated=True, id=offer.channel_id)

        def send(**event):
            channel.send(json.dumps(event))

        @channel.on("open")
        def opened():
            send(type="session.created", session={"id": "local-test"})

        @channel.on("message")
        def message(raw):
            data = json.loads(raw)
            if data["type"] == "input.text.append":
                inputs.append(data["text"])
                send(
                    type="input.accepted",
                    delivery="inference_transport",
                    client_event_id=data["event_id"],
                )
            if data["type"] == "computer.command.results" and data["results"][0]["command_id"] == "tap":
                assert data["results"][0]["status"] == "succeeded"
                result.set()

        await peer.setRemoteDescription(
            RTCSessionDescription(
                "".join(
                    x for x in offer.sdp.splitlines(True) if not x.startswith(("a=candidate:", "a=end-of-candidates"))
                ),
                "offer",
            )
        )
        await peer.setLocalDescription(await peer.createAnswer())

        async def issue():
            await seen.wait()
            if native:
                await heard.wait()
                fake.freeze_until = time.monotonic() + 7.2
                await asyncio.sleep(1)
                assert not source.pending
                count = session.frames.count
                await asyncio.sleep(6)
                assert not source.pending and session.frames.count > count and not fake.sent
                while not source.pending or session.frames._recent[-1].pts not in source.pending:
                    await asyncio.sleep(0.025)
                print("PASS > 7s mirror outage: stream survived, tickets retired, fresh frame restored")
            stamp = session.frames._recent[-1].capture_ms

            def cmd(name, kind, **values):
                return dict(
                    op="ready",
                    command_id=name,
                    input_video_capture_ntp_ms=stamp,
                    command=dict(type="computer." + kind, **values),
                )

            send(
                type="computer.commands",
                batch_seq=1,
                updates=[
                    cmd("move", "move", x={"absolute": 249}, y={"absolute": 540}),
                    cmd("tap", "click", button="left"),
                ],
            )

        workers.add(asyncio.create_task(issue()))
        # Only the BUNDLE master carries candidates, as in a bundled SDP answer.
        parts = peer.localDescription.sdp.split("m=")
        for i in range(2, len(parts)):
            parts[i] = "".join(
                x for x in parts[i].splitlines(True) if not x.startswith(("a=candidate:", "a=end-of-candidates"))
            )
        return Answer("m=".join(parts), session_id="local-test")

    async def pcm():
        while True:
            yield bytes(640)

    session = SkydiveSession(
        signal,
        computer_actions(),
        video=source,
        audio=AudioInput(pcm(), sample_rate=16000) if native else None,
        instruction=None if native else "local test",
        configuration=RTCConfiguration(iceServers=[], bundlePolicy=policy),
        timeout=2,
    )
    try:
        async with asyncio.timeout(14), session:
            async for ev in session.events():
                if not ev.action:
                    continue
                ok = await bridge.apply(ev.action, session.frames.lookup(ev.update.capture_ms), True)
                assert ok
                session.send_result(ev.update.command_id, "succeeded")
                if fake.sent:
                    await result.wait()
                    if native:
                        assert not inputs and heard.is_set() and seen.is_set()
                        assert {"first.frame.audio", "first.frame.video"}.issubset(
                            {e.kind for e in session.lifecycle}
                        )
                        print("PASS native voice + video + click without input.text")
                        return
                    assert inputs == ["local test"]
                    assert fake.sent == [dict(action="tap", x=500, y=500, frame_id="t", control_epoch="e")]
                    print("PASS local WebRTC + data channel + H264 decode + simulated target + click ACK; no cloud")
                    return
            raise RuntimeError("No click")
    finally:
        print([e.kind for e in session.lifecycle][-15:])
        await peer.close()
        for job in workers:
            job.cancel()
        await asyncio.gather(*workers, return_exceptions=True)


if __name__ == "__main__":
    try:
        asyncio.run(check(RTCBundlePolicy.MAX_BUNDLE))
    except TimeoutError:
        print("Reproduced MAX_BUNDLE timeout")
    else:
        raise AssertionError("Expected MAX_BUNDLE to time out on single-section candidates")
    asyncio.run(check(config().bundlePolicy))
    asyncio.run(check(config().bundlePolicy, native=True))
