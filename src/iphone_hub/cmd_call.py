from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
from contextlib import ExitStack
from urllib.parse import urlencode

from .cmd_agent import _new_entries
from .config import Config
from .daemon_client import writer_options


def cmd_search(args: argparse.Namespace, cfg: Config) -> int:
    # The standalone search diagnostic needs the SDK, but not an enabled HFP host or a voice worker.
    try:
        from .voice_prompts import perform_web_search
    except ModuleNotFoundError as exc:
        if exc.name != "openai":
            raise
        print("Search requires the voice SDK: pip install 'iphone-hub[voice]'", file=sys.stderr)
        return 1
    if not cfg.openai_api_key:
        print("Configure OPENAI_API_KEY to run the search diagnostic.", file=sys.stderr)
        return 1
    res = perform_web_search(
        args.query,
        api_key=cfg.openai_api_key,
        base_url=cfg.openai_base_url,
        model=cfg.voice_search_model,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


def cmd_call(args: argparse.Namespace, cfg: Config) -> int:
    from . import cli

    if args.channel != "manual":
        print("Automatic dialing was removed; dial on the phone and use --channel manual.", file=sys.stderr)
        return 1
    payload = {
        "target": args.target,
        "brief": args.brief,
        "channel": args.channel,
        "audio_mode": args.audio,
        "voice": args.voice or cfg.voice_name,
        "web_search": not args.no_search,
        "wait_for_answer": not args.no_wait,
        "auto_dial": False,
    }
    path = getattr(args, "writer_file", None)
    submitted = False
    try:
        with ExitStack() as stack:
            output = None
            if path is not None or args.detach:
                # Claim a new private destination before doing anything on the phone.
                if path is None:
                    fd, path = tempfile.mkstemp(prefix="hub-call-", suffix=".json")
                else:
                    fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
                output = stack.enter_context(os.fdopen(fd, "w", encoding="utf-8"))
            submitted = True
            res = cli._daemon_request(cfg, "/api/call/start", payload=payload, timeout=10.0)
            writer = res.pop("writer_token", None) if res else None
            if writer is not None and (not isinstance(writer, str) or not re.fullmatch("[0-9a-f]{64}", writer)):
                raise ValueError
            if res and res.get("ok") and output is not None:
                if not writer:
                    raise ValueError
                json.dump({"daemon": cli._daemon_base(cfg), "writer": writer}, output)
                print(f"[call] Private grant for --writer-file {path}", file=sys.stderr)
    except (OSError, ValueError):
        print("Cannot save call grant. Check the phone. Do not retry." if submitted else
              "Choose a new private writer file. No call attempted.", file=sys.stderr)
        return 1
    auth = {"writer": writer} if writer else {}
    if res is None:
        print(f"Error: iphone-hub-web daemon is not running on {cli._daemon_base(cfg)}. Start it with `iphone-hub serve` or `systemctl --user start iphone-hub-web`.", file=sys.stderr)
        return 1
    if not res.get("ok"):
        print(f"Error: {res.get('error')}", file=sys.stderr)
        return 1
    call_id = res.get("call_id")
    if not call_id:
        print("Daemon returned no call ID", file=sys.stderr)
        return 1
    print(f"[call] Started {call_id} ({res['voice_model']}, audio={res['audio_mode']}, web_search={res['web_search']})", flush=True)
    if args.detach:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    path = "/api/audio/status?" + urlencode({"call_id": call_id})
    last_seq = 0
    last_contact = time.monotonic()
    try:
        while True:
            time.sleep(0.8)
            au = cli._daemon_request(cfg, path, timeout=3.0, **auth)
            if not au:
                if time.monotonic() - last_contact >= 15:
                    print("Daemon disconnected for 15 seconds", file=sys.stderr)
                    return 1
                continue
            last_contact = time.monotonic()
            if au.get("error"):
                print(f"Error (daemon): {au['error']}", file=sys.stderr)
                return 1
            call = au.get("call") or {}
            if call.get("call_id") != call_id:
                print(f"Call {call_id} no longer available", file=sys.stderr)
                return 1
            for last_seq, item in _new_entries(call.get("transcript") or [], last_seq):
                print(f"  [{item.get('role')}] {item.get('text')}", flush=True)
            if not call.get("active"):
                print(json.dumps({k: v for k, v in call.items() if k != "transcript"}, ensure_ascii=False, indent=2))
                return 0 if call.get("state") == "ended" else 1
    except KeyboardInterrupt:
        print("\n[call] Stopping AI voice session...", file=sys.stderr)
        cli._daemon_request(cfg, "/api/call/stop", payload={"call_id": call_id}, timeout=3.0, **auth)
        return 130


def cmd_call_ctl(args: argparse.Namespace, cfg: Config) -> int:
    from . import cli

    try:
        auth = writer_options(args, cfg)
    except (OSError, ValueError, RecursionError):
        print("Check the private writer file and daemon address.", file=sys.stderr)
        return 1
    if args.cmd == "hangup":
        if not getattr(args, "direct", False):
            if getattr(args, "confirm_device", False):
                print("Confirm the device in the local Web console.", file=sys.stderr)
                return 1
            res = cli._daemon_request(cfg, "/api/call/hangup", payload={}, timeout=8.0, **auth)
            if res is None:
                print("Daemon unreachable. No local action attempted.", file=sys.stderr)
                return 1
            print(json.dumps(res, ensure_ascii=False))
            return 0 if res.get("ok") and (res.get("hangup") or {}).get("ok") else 1
        if not getattr(args, "confirm_device", False):
            print("Verify AirPlay, BLE and HFP on the same phone before --direct --confirm-device.", file=sys.stderr)
            return 1
        ctrl = cli.HubController(cfg)
        try:
            if not ctrl.voice_enabled:
                print(ctrl.voice_error, file=sys.stderr)
                return 1
            ctrl.device.claim()
            _, headers = ctrl.manual.frame()
            ctrl.manual.confirm_device(headers["X-Control-Epoch"], headers["X-Frame-Id"])
            res = ctrl.hangup_call_on_device(force=True)
            print(json.dumps(res, ensure_ascii=False))
            return 0 if res.get("ok") else 1
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        finally:
            ctrl.close()
    if args.cmd == "call-stop":
        res = cli._daemon_request(cfg, "/api/call/stop", payload={"hangup_device": bool(getattr(args, "hangup", False))}, timeout=8.0, **auth)
    elif args.cmd == "nudge":
        res = cli._daemon_request(cfg, "/api/call/nudge", payload={"text": args.text}, timeout=3.0, **auth)
    elif args.cmd == "dtmf":
        res = cli._daemon_request(cfg, "/api/call/dtmf", payload={"digits": args.digits}, timeout=3.0, **auth)
    else:
        return 1
    if res is None:
        print("Error: daemon unreachable", file=sys.stderr)
        return 1
    print(json.dumps(res, ensure_ascii=False))
    if getattr(args, "hangup", False) and not (res.get("hangup") or {}).get("ok"):
        return 1
    return 0 if res.get("ok") else 1
