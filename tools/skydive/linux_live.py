"""Run the media peer on a trusted Linux Hub; control host exchanges one SDP over SSH."""

import argparse
import asyncio
import json
import os
import re
import shlex
import sys

from phone_controls import phone_context
from skydive import Answer, Offer, signaler
from skydive.login import credential


async def relay(offer):
    print("OFFER " + json.dumps([offer.sdp, offer.label, offer.channel_id]), flush=True)
    line = await asyncio.to_thread(sys.stdin.buffer.readline, 1048576)
    if not line:
        raise ConnectionError("signaler closed")
    sdp, sid = json.loads(line)
    return Answer(sdp, session_id=sid)


def _remote_dir():
    raw = os.getenv("SKYDIVE_REMOTE_DIR", "skydive-phone").strip()
    if not raw or raw.startswith("-") or ".." in raw or not re.fullmatch(r"[A-Za-z0-9._/~-]+", raw):
        raise ValueError("Invalid SKYDIVE_REMOTE_DIR")
    if raw.startswith("~/"):
        return '"$HOME"/' + shlex.quote(raw[2:])
    if raw == "~":
        return '"$HOME"'
    if raw.startswith("/"):
        return shlex.quote(raw)
    return '"$HOME"/' + shlex.quote(raw)


async def launch(args):
    seconds = 120 if args.long_take else args.seconds
    host = os.environ.get("IPHONE_HUB_SSH", "").strip()
    if not host or host.startswith("-") or any(c.isspace() for c in host):
        raise SystemExit("Set IPHONE_HUB_SSH to a trusted SSH host alias first.")
    if not credential():
        raise SystemExit("Run ./skydive.command --login first.")
    prompt = (
        f"Linux host ({host}) will stream microphone audio + mirrored iPhone video to Skydive "
        f"and execute actions for up to {seconds}s. Ctrl+C stops. Type YES > "
    )
    if input(prompt).strip() != "YES":
        return

    env_prefix = []
    mic = os.getenv("SKYDIVE_MIC", "").strip()
    if mic:
        if mic.startswith("-") or any(c in mic for c in "\r\n\0"):
            raise ValueError("Invalid SKYDIVE_MIC")
        env_prefix.append(f"SKYDIVE_MIC={shlex.quote(mic)}")
    remote_cmd = (
        f"cd {_remote_dir()} && exec "
        + ("env " + " ".join(env_prefix) + " " if env_prefix else "")
        + f".venv/bin/python -Bu live.py --relay --seconds {seconds}"
    )

    p = await asyncio.create_subprocess_exec(
        "ssh",
        "-T",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ConnectTimeout=6",
        host,
        remote_cmd,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        limit=1048576,
    )
    sent = False
    try:
        while line := await p.stdout.readline():
            if not line.startswith(b"OFFER "):
                print(line.decode(errors="replace").rstrip(), flush=True)
                continue
            if sent:
                raise RuntimeError("No retry")
            sent = True
            sdp, label, dcid = json.loads(line[6:])
            offer = Offer(sdp, label, dcid, ())
            async with asyncio.timeout(8):
                answer = await signaler(context=phone_context())(offer)
            p.stdin.write((json.dumps([answer.sdp, answer.session_id]) + "\n").encode())
            await p.stdin.drain()
        if await p.wait():
            raise SystemExit(1)
    finally:
        p.stdin.close()
        if p.returncode is None:
            try:
                await asyncio.wait_for(p.wait(), 2)
            except TimeoutError:
                p.terminate()
                await p.wait()


def main():
    p = argparse.ArgumentParser(description="Split signaling (local) and media/Hub (Linux via SSH)")
    p.add_argument("--seconds", type=int, choices=range(5, 121), default=30, metavar="5..120")
    p.add_argument("--long-take", action="store_true", help="Shortcut for --seconds 120")
    args = p.parse_args()
    try:
        asyncio.run(launch(args))
    except KeyboardInterrupt:
        raise SystemExit("Stopped. Verify the physical screen.") from None


if __name__ == "__main__":
    main()
