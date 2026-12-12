from __future__ import annotations

import argparse
import json
import sys
import time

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
    print(f"[call] Started {res['call_id']} ({res['voice_model']}, audio={res['audio_mode']}, web_search={res['web_search']})", flush=True)
    if args.detach:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    seen = 0
    try:
        while True:
            time.sleep(0.8)
            au = cli._daemon_request(cfg, "/api/audio/status", timeout=3.0)
            if not au:
                continue
            if au.get("error"):
                print(f"Error (daemon): {au['error']}", file=sys.stderr)
                return 1
            call = au.get("call") or {}
            tr = call.get("transcript") or []
            for item in tr[seen:]:
                print(f"  [{item.get('role')}] {item.get('text')}", flush=True)
            seen = len(tr)
            if not call.get("active"):
                print(json.dumps(call, ensure_ascii=False, indent=2))
                return 0 if call.get("state") == "ended" else 1
    except KeyboardInterrupt:
        print("\n[call] Stopping AI voice session...", file=sys.stderr)
        cli._daemon_request(cfg, "/api/call/stop", payload={}, timeout=3.0)
        return 130


def cmd_call_ctl(args: argparse.Namespace, cfg: Config) -> int:
    from . import cli

    if args.cmd == "hangup":
        if not getattr(args, "direct", False):
            res = cli._daemon_request(cfg, "/api/call/hangup", payload={}, timeout=8.0)
            if res is not None:
                print(json.dumps(res, ensure_ascii=False))
                return 0 if res.get("ok") else 1
        ctrl = cli.HubController(cfg)
        try:
            res = ctrl.hangup_call_on_device(force=True)
            print(json.dumps(res, ensure_ascii=False))
            return 0 if res.get("ok") else 1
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
