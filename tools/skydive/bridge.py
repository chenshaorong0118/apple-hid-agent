"""Skydive 0.1.2 -> iPhone Hub. No GUI automation. Default is a metadata-only probe."""

import argparse
import asyncio
import io
import math
import re
import time
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from fractions import Fraction

import aiohttp
import av
from PIL import Image, ImageDraw
from phone_controls import KEYS, ROTATE, ZOOM, phone_context
from rtc_path import config, measured, public_path
from skydive import AxisMode, SkydiveSession, VideoInput, computer_actions, signaler


@dataclass(frozen=True)
class Ticket:
    epoch: str
    frame: str | None
    width: int
    height: int
    expires: float


class FrameNotReady(RuntimeError):
    pass


class Hub:
    def __init__(self, client, port=8765):
        self.http = client
        self.url = f"http://127.0.0.1:{port}/api/kvm/"
        self.epoch = None
        self.accepted = 0
        self.rejected = 0
        self._headers = {}
        self._uncertain = False

    @asynccontextmanager
    async def writer(self):
        if not self.epoch or self._headers or self._uncertain:
            raise RuntimeError("Observe hub status before starting a new session")
        async with self.http.post(
            self.url + "writer", json=dict(operation="acquire", control_epoch=self.epoch), allow_redirects=False,
        ) as r:
            grant = await r.json()
            if (r.status != 200 or grant.get("ok") is not True
                    or not re.fullmatch(r"[0-9a-f]{64}", grant.get("writer_token", ""))
                    or not re.fullmatch(r"[0-9a-f]{32}", grant.get("control_epoch", ""))
                    or self.epoch == grant["control_epoch"]):
                raise RuntimeError("Hub did not grant screen control. Check status or upgrade the daemon.")
        self._headers = {"X-Writer-Token": grant["writer_token"]}
        self.epoch = grant["control_epoch"]
        try:
            yield
        finally:
            try:
                async with self.http.post(
                    self.url + "writer", headers=self._headers,
                    json=dict(operation="release", control_epoch=self.epoch), allow_redirects=False,
                ) as r:
                    if r.status != 200:
                        print("Writer already revoked or release unconfirmed. Check the hub.")
            except (aiohttp.ClientError, TimeoutError):
                print("Release unconfirmed. Check the hub before starting another session.")
            finally:
                self._headers = {}
                self.epoch = None

    async def status(self):
        async with self.http.get(self.url + "status", headers=self._headers, allow_redirects=False) as r:
            if r.status != 200:
                raise RuntimeError("Hub unavailable")
            s = await r.json()
        if self.epoch and s["control_epoch"] != self.epoch:
            raise RuntimeError("Hub stopped or changed; restart manually")
        self.epoch = s["control_epoch"]
        return s

    async def frame(self):
        start = time.monotonic()
        headers = self._headers or {"X-Ticket-Pool": "observer"}
        async with self.http.get(self.url + "frame", headers=headers, allow_redirects=False) as r:
            if r.status == 409:
                raise FrameNotReady("Frame unavailable")
            if r.status != 200 or r.content_type != "image/jpeg":
                raise RuntimeError("No fresh mirror frame; stopping")
            h = r.headers
            age = int(h["X-Frame-Age-Ms"])
            frame_id = h.get("X-Frame-Id")
            if self._headers:
                if not frame_id or not re.fullmatch(r"[0-9a-f]{32}", frame_id):
                    raise RuntimeError("Missing input ticket")
            elif frame_id is not None or h.get("X-Frame-Read-Only") != "true":
                raise RuntimeError("Expected a read-only preview. Upgrade the daemon.")
            t = Ticket(
                h["X-Control-Epoch"],
                frame_id,
                int(h["X-Frame-Width"]),
                int(h["X-Frame-Height"]),
                start + 3 - age / 1000,
            )
            if t.epoch != self.epoch or age < 0:
                raise RuntimeError("Stale screen or stopped")
            if time.monotonic() >= t.expires:
                raise FrameNotReady("Expired frame")
            with Image.open(io.BytesIO(await r.read())) as image:
                if image.size != (t.width, t.height):
                    raise ValueError("Invalid frame dimensions")
                frame = av.VideoFrame.from_image(image.convert("RGB"))
                return frame.reformat(width=t.width // 2 * 2, height=t.height // 2 * 2, format="yuv420p"), t

    async def post(self, path, data):
        if path == "input" and (self._uncertain or not self._headers):
            raise RuntimeError("No active writer. Observe again in a new session.")
        try:
            async with self.http.post(
                self.url + path, json=data, headers=self._headers if path == "input" else {}, allow_redirects=False,
            ) as r:
                result = await r.json()
                if r.status == 200 and result.get("ok") is True:
                    if path == "input":
                        if (result.get("action") != data["action"] or result.get("outcome") != "sent"
                                or result.get("outcome_unknown") is not False):
                            raise ValueError
                        self.accepted += 1
                    return True
                if (400 <= r.status < 500 and result.get("ok") is False
                        and result.get("outcome_unknown", False) is False and not result.get("partial")):
                    if path == "input":
                        self.rejected += 1
                    print("Hub rejected", r.status)
                    return False
                raise ValueError
        except asyncio.CancelledError:
            self._uncertain = True
            raise
        except Exception:
            self._uncertain = True
            raise RuntimeError("Outcome unknown. Check the phone. Do not retry.") from None


class Source(VideoInput):
    def __init__(self, hub):
        self.hub = hub
        self.pending = {}
        self.generation = 0
        self.io_lock = asyncio.Lock()  # Hub rejects frames while a gesture owns the controller.
        self.last = None
        super().__init__(self.stream(), fps=6)

    async def stream(self):
        # Keep the WebRTC clock running during a temporary AirPlay stall.
        # Holding frames never receive an input ticket.
        stalled = None
        size = None
        waiting = None
        next_probe = 0
        observer = False
        while True:
            async with self.io_lock:
                rev = self.generation
                ticket = None
                try:
                    if stalled is None or time.monotonic() >= next_probe:
                        async with asyncio.timeout(1.6):
                            if stalled is not None:
                                next_probe = time.monotonic() + 0.45
                                status = await self.hub.status()
                                if not observer and (
                                    status.get("busy") or status.get("lease") or not status["ble_connected"]
                                ):
                                    raise RuntimeError("Controller no longer available")
                                ready = status["screen"]["ready"] if observer else status["ready"]
                                if not ready:
                                    raise FrameNotReady("Waiting for a new mirror frame")
                            frame, ticket = await self.hub.frame()
                            observer = ticket.frame is None
                            if time.monotonic() >= ticket.expires:
                                ticket = None
                                raise FrameNotReady("Expired frame")
                except (TimeoutError, aiohttp.ClientConnectionError, aiohttp.ClientPayloadError, FrameNotReady):
                    if stalled is None:
                        if not size:
                            raise
                        stalled = time.monotonic()
                        self.invalidate()
                        rev = self.generation
                        print("Mirror paused · inputs blocked, keep phone awake while waiting for a fresh frame", flush=True)
                        waiting = Image.new("RGB", size, "#151920")
                        ImageDraw.Draw(waiting).text(
                            (size[0] // 2, size[1] // 2), "Waiting for live screen", anchor="mm", fill="white"
                        )
                if ticket is None:
                    if time.monotonic() - stalled > 25:
                        raise RuntimeError("Mirror did not recover in 25 seconds")
                    frame = av.VideoFrame.from_image(waiting).reformat(format="yuv420p")
                else:
                    size = (frame.width, frame.height)
                    if stalled is not None:
                        print(f"Mirror resumed · {time.monotonic() - stalled:.1f}s", flush=True)
                        stalled = None
                        waiting = None
            if self.generation == rev:
                self.last = ticket, rev
                yield frame

    async def recv(self):
        while True:
            frame = await super().recv()
            t, rev = self.last
            if self.generation != rev or (t is not None and time.monotonic() >= t.expires):
                continue
            # Match the pinned aiortc libx264 time base before PyAV rescales in place.
            frame.pts = round(frame.pts * frame.time_base * 30)
            frame.time_base = Fraction(1, 30)
            if t is not None:
                self.pending[frame.pts] = t
            while len(self.pending) > 32:
                self.pending.pop(next(iter(self.pending)))
            return frame

    def invalidate(self):
        self.generation += 1
        self.pending.clear()


class Bridge:
    def __init__(self, source):
        self.source = source
        self.drag_start = None
        self.cursor = None

    async def apply(self, action, stamp, execute):
        t = self.source.pending.get(stamp.pts) if stamp else None
        if (
            not t
            or time.monotonic() >= t.expires
            or (stamp.width, stamp.height) != (t.width // 2 * 2, t.height // 2 * 2)
        ):
            self.cursor = self.drag_start = None
            return False
        k, v = action.kind, action.value
        if k == "computer.move":
            self.cursor = None
            if (
                v.x.mode != AxisMode.ABSOLUTE
                or v.y.mode != AxisMode.ABSOLUTE
                or not 0 <= v.x.value < stamp.width
                or not 0 <= v.y.value < stamp.height
            ):
                self.drag_start = None
                return False
            self.cursor = (
                t,
                round(v.x.value * 1000 / stamp.width),
                round(v.y.value * 1000 / stamp.height),
            )
            return True
        if k == "computer.sleep":
            await asyncio.sleep(min(v, 2000) / 1000)
            return True
        if self.drag_start:
            original, x, y = self.drag_start
            self.drag_start = None
            end, self.cursor = self.cursor, None
            if (
                k != "computer.release"
                or v not in ("left", None)
                or not end
                or any(
                    r.epoch != t.epoch or time.monotonic() >= r.expires or (r.width, r.height) != (t.width, t.height)
                    for r in (original, end[0])
                )
            ):
                return False
            _, x2, y2 = end
            if max(abs(x2 - x), abs(y2 - y)) < 20:
                return False
            t = original
            # The iPhone home indicator is a system gesture, independent of video pixels.
            if t.height > t.width and 300 <= x <= 700 and y >= 960 and y - y2 >= 120 and abs(x2 - x) <= 120:
                data = dict(action="home")
            else:
                data = dict(action="swipe", x1=x, y1=y, x2=x2, y2=y2, ms=300)
        elif k == "computer.drag" and v == "left" and self.cursor and execute:
            self.drag_start = self.cursor
            return True
        elif k == "computer.click" and v == "left" and self.cursor:
            original, x, y = self.cursor
            self.cursor = None
            if original.epoch != t.epoch or time.monotonic() >= original.expires:
                return False
            t = original  # validate exactly the screen used to locate the pointer
            data = dict(action="tap", x=x, y=y)
        elif k == "computer.scroll" and v.dy and not v.dx:
            a, b = (710, 300) if v.dy > 0 else (300, 710)
            data = dict(action="swipe", x1=500, x2=500, y1=a, y2=b, ms=300)
        elif k == "computer.text" and len(v.encode("utf-16-le")) <= 256 and v.isprintable():
            data = dict(action="type", text=v)
        elif k == "computer.press" and (v.lower() in ZOOM or v.lower() in ROTATE):
            # Both contacts must stay on-screen. Preserve the scale ratio near the edge.
            cx, cy = 500, 500
            if self.cursor:
                original, cx, cy = self.cursor
                self.cursor = None
                if (
                    original.epoch != t.epoch
                    or time.monotonic() >= original.expires
                    or (original.width, original.height) != (t.width, t.height)
                ):
                    return False
                t = original
            if v.lower() in ROTATE:
                radius = min(210, cx - 35, 965 - cx, cy - 45, 955 - cy)
                if radius < 100:
                    return False
                # Firmware uses normalized axes. Correct the symmetric arc for screen aspect.
                half = math.radians(ROTATE[v.lower()] / 2)
                degrees = round(2 * math.degrees(math.atan(math.tan(half) * t.width / t.height)))
                if not degrees:
                    return False
                data = dict(action="rotate", cx=cx, cy=cy, radius=radius, degrees=degrees, ms=600)
            else:
                r1, r2 = ZOOM[v.lower()]
                available = min(cx, 1000 - cx) - 20
                if available < 100 or not 45 <= cy <= 955:
                    return False
                scale = min(1.0, available / max(r1, r2))
                data = dict(action="pinch", cx=cx, cy=cy, r1=round(r1 * scale), r2=round(r2 * scale), ms=480)
        elif k == "computer.press" and v.lower() in KEYS:
            data = dict(action=KEYS[v.lower()])
        else:
            self.cursor = None
            return False
        if not execute or not t.frame:
            return False
        self.cursor = None
        async with self.source.io_lock:
            if time.monotonic() >= t.expires or t not in self.source.pending.values():
                return False
            self.source.invalidate()
            try:
                payload = dict(data, control_epoch=t.epoch)
                if data["action"] != "home":
                    payload["frame_id"] = t.frame
                ok = await self.source.hub.post("input", payload)
                print("Hub", data["action"], ok, flush=True)
                if ok and data["action"] == "home":
                    await asyncio.sleep(0.45)
                return ok
            finally:
                self.source.invalidate()


def check_ready(info, *, execute=True):
    if not execute:
        if not info["screen"]["ready"]:
            raise SystemExit("No fresh mirror frame. Unlock the phone and mirror to iPhoneHub.")
        return
    if info.get("busy") or info.get("lease"):
        raise SystemExit("Hub busy; stop other control tasks first.")
    if not info.get("ble_connected"):
        raise SystemExit("Pair and connect iHIDCore-Hub in iPhone Bluetooth settings.")
    if not info.get("ready"):
        raise SystemExit("No fresh mirror frame; unlock the phone and mirror to iPhoneHub.")


async def run(args):
    async with aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(force_close=True),
        timeout=aiohttp.ClientTimeout(total=6),
        trust_env=False,
    ) as client, AsyncExitStack() as stack:
        hub = Hub(client, args.port)
        if args.stop:
            if not await hub.post("stop", {}):
                raise SystemExit("Hub did not acknowledge emergency stop; check device.")
            print("Hub acknowledged emergency stop. Previously sent actions cannot be undone.")
            return
        info = await hub.status()
        print(
            "BLE",
            info["ble_connected"],
            "ready",
            info["ready"],
            "busy",
            bool(info["busy"] or info.get("lease")),
        )
        if args.check or not (args.task or args.interactive):
            return
        check_ready(info, execute=False)
        task = (input("Task for the phone (blank to quit) > ") if args.interactive else args.task).strip()
        if not task:
            return
        execute = args.execute
        if args.interactive:
            execute = input("Enter 1 to allow real device input, Enter for observe-only > ").strip() == "1"
        check_ready(info, execute=execute)
        mode = "LIVE INPUT" if execute else "OBSERVE ONLY"
        print(f"{mode} · max {args.seconds}s · Ctrl+C to stop. Confirm mirror and BLE are the same device.")
        if input("Unofficial client sends mirrored frames and task to Skydive. Type YES to start > ").strip() != "YES":
            return
        from skydive.login import credential

        if not credential():
            raise SystemExit("Run ./skydive.command --login first.")
        if execute:
            await stack.enter_async_context(hub.writer())
        check_ready(await hub.status(), execute=execute)
        source = Source(hub)
        bridge = Bridge(source)
        session = SkydiveSession(
            measured(signaler(context=phone_context())),
            computer_actions(),
            video=source,
            configuration=config(),
            instruction=task,
            timeout=min(12, args.seconds),
        )
        start = time.monotonic()
        try:
            async with asyncio.timeout(args.seconds), session:
                async for event in session.events():
                    if event.action is None:
                        continue
                    stamp = session.frames.lookup(event.update.capture_ms)
                    ok = await bridge.apply(event.action, stamp, execute)
                    print(
                        round(time.monotonic() - start, 1),
                        event.action.kind,
                        "accepted" if ok else "not executed",
                        flush=True,
                    )
                    session.send_result(
                        event.update.command_id,
                        "succeeded" if ok else "failed",
                        code=None if ok else "invalid_command",
                    )
        except TimeoutError:
            raise SystemExit("Session timed out and stopped. Check the phone; no automatic retry.") from None
        finally:
            print(
                f"{time.monotonic() - start:.1f}s · {session.frames.count} frames · "
                f"Hub accepted {hub.accepted}, rejected {hub.rejected}. Verify the physical screen."
            )
            await source.aclose()


def main():
    p = argparse.ArgumentParser(description="Skydive x iPhone Hub · experimental, one session, no automatic retries")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--task", help="Task to send after confirmation")
    group.add_argument("--interactive", action="store_true")
    group.add_argument("--stop", action="store_true", help="Emergency stop the local Hub")
    group.add_argument("--check", action="store_true", help="Only read device readiness")
    p.add_argument("--port", type=int, default=8765, help="Local loopback Hub port")
    p.add_argument("--seconds", type=int, choices=range(5, 31), default=12, metavar="5..30")
    p.add_argument("--execute", action="store_true", help="Enable real device input for --task")
    args = p.parse_args()
    if not 1 <= args.port <= 65535:
        p.error("Invalid port")
    if args.execute and not args.task:
        p.error("--execute requires --task")
    try:
        with public_path():
            asyncio.run(run(args))
    except (KeyboardInterrupt, EOFError):
        raise SystemExit("Stopped. Verify the physical screen.") from None
    except (aiohttp.ClientError, OSError, RuntimeError, ValueError) as exc:
        raise SystemExit(
            f"{type(exc).__name__} · Check local Hub, mirror and credentials. Verify the phone before retrying."
        ) from None


if __name__ == "__main__":
    main()
