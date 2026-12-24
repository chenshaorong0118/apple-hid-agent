"""Native voice + mirrored video live control for iPhone Hub over Skydive WebRTC."""

import argparse
import asyncio
import re
import sys
import time
from contextlib import AsyncExitStack

import aiohttp
from bridge import Bridge, Hub, Source, check_ready
from native_voice import microphone
from phone_controls import phone_context
from rtc_path import config, public_path
from skydive import ProtocolError, SkydiveSession, computer_actions, signaler
from skydive.login import credential

LABELS = {
    "tap": "tap",
    "pinch": "pinch",
    "rotate": "rotate",
    "swipe": "swipe",
    "type": "type",
    "spotlight": "spotlight",
    "home": "home",
    "back": "back",
    "enter": "enter",
    "backspace": "backspace",
}


def show(text, color=45):
    if sys.stdout.isatty():
        print(f"  \033[38;5;{color}m{text}\033[0m", flush=True)
    else:
        print(text, flush=True)


class LiveSession(SkydiveSession):
    def _dispatch(self, event, received, binary):
        try:
            super()._dispatch(event, received, binary)
        except ProtocolError:
            kind = event.get("type") if isinstance(event, dict) else type(event).__name__
            if isinstance(kind, str) and re.fullmatch(r"[a-zA-Z_.]{1,60}", kind):
                show("Event · " + kind)
            raise


class LiveHub(Hub):
    def __init__(self, client, port=8765):
        super().__init__(client, port)
        self.started = time.monotonic()

    async def post(self, path, data):
        ok = await super().post(path, data)
        if path == "input":
            action = data["action"]
            label = LABELS.get(action, action)
            if action == "pinch":
                label = "pinch spread (zoom in)" if data["r2"] > data["r1"] else "pinch inward (zoom out)"
            elif action == "rotate":
                label = "rotate clockwise" if data["degrees"] > 0 else "rotate counter-clockwise"
            elif action == "tap":
                label += f"    {data['x'] / 10:.1f}%  {data['y'] / 10:.1f}%"
            if not ok:
                label += "    rejected"
            show(f"{time.monotonic() - self.started:05.1f}s    {label}", 85 if ok else 215)
        return ok


async def drive(session, bridge):
    async for ev in session.events():
        if ev.action is None:
            continue
        ok = await bridge.apply(ev.action, session.frames.lookup(ev.update.capture_ms), True)
        session.send_result(
            ev.update.command_id,
            "succeeded" if ok else "failed",
            code=None if ok else "invalid_command",
        )


async def run(args):
    seconds = 120 if args.long_take else args.seconds
    show("APPLE HID AGENT  /  SKYDIVE  ·  NATIVE VOICE", 81)
    show(f"Single session · max {seconds}s · Ctrl+C to stop", 250)
    if args.relay and sys.stdin.isatty():
        raise SystemExit("--relay is reserved for linux_live.py pipe mode; use --remote-voice.")
    if not args.relay and not credential():
        raise SystemExit("Run ./skydive.command --login first.")

    async with (
        AsyncExitStack() as stack,
        aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(force_close=True),
            timeout=aiohttp.ClientTimeout(total=5),
            trust_env=False,
        ) as client,
    ):
        hub = LiveHub(client, args.port)
        show("Live microphone audio (Opus) and iPhone screen (H.264) will be sent to Skydive.")
        if not args.relay:
            print("Unlock the phone, mirror to iPhoneHub, and confirm Bluetooth pairing.")
            if input("Unofficial client sends live audio + video and acts on the phone. Type YES > ").strip() != "YES":
                return

        await hub.status()
        await stack.enter_async_context(hub.writer())
        initial = await hub.status()
        if (
            not initial["ready"]
            and initial["ble_connected"]
            and not initial["busy"]
            and not initial.get("lease")
            and initial.get("screen", {}).get("connected")
        ):
            show("Trying one Bluetooth Home to wake a dimmed mirror")
            await Hub.post(hub, "input", dict(control_epoch=hub.epoch, action="home"))
            await asyncio.sleep(1.2)
            initial = await hub.status()
        check_ready(initial)

        source = Source(hub)
        bridge = Bridge(source)
        mic = await stack.enter_async_context(microphone(seconds))
        if args.relay:
            from linux_live import relay

            connector = relay
        else:
            connector = signaler(context=phone_context())

        session = LiveSession(
            connector,
            computer_actions(),
            video=source,
            configuration=config(),
            audio=mic,
            instruction=None,
            timeout=12,
        )
        hub.started = time.monotonic()
        try:
            async with asyncio.timeout(seconds), session:
                async with asyncio.timeout(5):
                    while not {"first.frame.audio", "first.frame.video"}.issubset(
                        {e.kind for e in session.lifecycle}
                    ):
                        await asyncio.sleep(0.04)
                show("● LIVE · audio and video flowing; speak now", 85)
                if args.relay:
                    async def wait_disconnect():
                        pipe = asyncio.StreamReader()
                        transport, _ = await asyncio.get_running_loop().connect_read_pipe(
                            lambda: asyncio.StreamReaderProtocol(pipe), sys.stdin.buffer
                        )
                        try:
                            await pipe.read(1)
                        finally:
                            transport.close()

                    jobs = [
                        asyncio.create_task(wait_disconnect()),
                        asyncio.create_task(drive(session, bridge)),
                    ]
                    try:
                        done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
                        for job in done:
                            job.result()
                    finally:
                        for job in jobs:
                            job.cancel()
                        await asyncio.gather(*jobs, return_exceptions=True)
                else:
                    await drive(session, bridge)
        except ProtocolError as exc:
            known = {
                "audio input failed",
                "video input failed",
                "unsupported session event",
                "event decoder failed",
                "invalid frame reference",
                "action validation failed",
                "unexpected session end",
                "invalid event",
                "repeated or out-of-order batch",
                "mismatched input receipt",
                "consumer queue full",
            }
            show("Protocol error · " + (str(exc) if str(exc) in known else "unknown protocol event"), 215)
            show("Recent stages · " + " / ".join(e.kind for e in list(session.lifecycle)[-6:]), 250)
            raise SystemExit(1) from None
        except TimeoutError:
            show("Session timed out and stopped", 215)
        finally:
            show(
                f"Done · {time.monotonic() - hub.started:.1f}s · Hub accepted {hub.accepted}, "
                f"rejected {hub.rejected} · Verify the physical screen",
                250,
            )
            await source.aclose()
            for kind, stats in (await session.media_stats()).items():
                show(
                    f"{kind} · sent {stats.packets_sent} packets · receiver report {stats.receiver_report_seen}",
                    250,
                )


def main():
    p = argparse.ArgumentParser(description="Skydive native voice + video live bridge for iPhone Hub")
    p.add_argument("--port", type=int, default=8765, help="Local loopback Hub port")
    p.add_argument("--seconds", type=int, choices=range(5, 121), default=30, metavar="5..120")
    p.add_argument("--long-take", action="store_true", help="Shortcut for --seconds 120")
    p.add_argument("--relay", action="store_true", help="Read SDP Answer from stdin (used by linux_live.py)")
    args = p.parse_args()
    if not 1 <= args.port <= 65535:
        p.error("Invalid port")
    try:
        with public_path():
            asyncio.run(run(args))
    except (EOFError, KeyboardInterrupt):
        raise SystemExit("Stopped. Verify the physical screen.") from None
    except (aiohttp.ClientError, OSError, ValueError, RuntimeError) as exc:
        raise SystemExit(f"Interrupted ({type(exc).__name__}); verify device, no automatic retry.") from None


if __name__ == "__main__":
    main()
