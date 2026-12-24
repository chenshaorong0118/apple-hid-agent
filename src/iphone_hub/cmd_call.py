from __future__ import annotations

import argparse
import json
import sys
import time
from urllib.parse import urlencode

from .cmd_agent import _new_entries
from .config import Config


def cmd_search(args: argparse.Namespace, cfg: Config) -> int:
    from . import cli

    res = cli.perform_web_search(
        args.query,
        api_key=cfg.openai_api_key,
        base_url=cfg.openai_base_url,
        model=cfg.voice_search_model,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


def cmd_call(args: argparse.Namespace, cfg: Config) -> int:
    from . import cli

    payload = {
        "target": args.target,
        "brief": args.brief,
        "channel": args.channel,
        "audio_mode": args.audio,
        "voice": args.voice or cfg.voice_name,
        "web_search": not args.no_search,
        "wait_for_answer": not args.no_wait,
        "auto_dial": args.channel != "manual" and bool(args.target),
    }
    res = cli._daemon_request(cfg, "/api/call/start", payload=payload, timeout=5.0)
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
            au = cli._daemon_request(cfg, path, timeout=3.0)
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
        cli._daemon_request(cfg, "/api/call/stop", payload={"call_id": call_id}, timeout=3.0)
        return 130


def cmd_call_ctl(args: argparse.Namespace, cfg: Config) -> int:
    from . import cli

    if args.cmd == "hangup":
        if not getattr(args, "direct", False):
            res = cli._daemon_request(cfg, "/api/call/hangup", payload={}, timeout=8.0)
            if res is None:
                print("Daemon unreachable. No local action attempted.", file=sys.stderr)
                return 1
            print(json.dumps(res, ensure_ascii=False))
            return 0 if res.get("ok") and (res.get("hangup") or {}).get("ok") else 1
        ctrl = cli.HubController(cfg)
        try:
            ctrl.device.claim()
            res = ctrl.hangup_call_on_device(force=True)
            print(json.dumps(res, ensure_ascii=False))
            return 0 if res.get("ok") else 1
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        finally:
            ctrl.close()
    if args.cmd == "call-stop":
        res = cli._daemon_request(cfg, "/api/call/stop", payload={"hangup_device": bool(getattr(args, "hangup", False))}, timeout=8.0)
    elif args.cmd == "nudge":
        res = cli._daemon_request(cfg, "/api/call/nudge", payload={"text": args.text}, timeout=3.0)
    elif args.cmd == "dtmf":
        res = cli._daemon_request(cfg, "/api/call/dtmf", payload={"digits": args.digits}, timeout=3.0)
    else:
        return 1
    if res is None:
        print("Error: daemon unreachable", file=sys.stderr)
        return 1
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("ok") else 1
