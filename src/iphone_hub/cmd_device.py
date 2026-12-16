from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from .config import Config


def _build_hid_payload(args: argparse.Namespace) -> dict[str, Any]:
    if args.cmd == "tap":
        return {"action": "tap", "x": args.x, "y": args.y}
    if args.cmd == "swipe":
        return {"action": "swipe", "x1": args.x1, "y1": args.y1, "x2": args.x2, "y2": args.y2}
    if args.cmd == "type":
        return {"action": "type", "text": args.text}
    if args.cmd == "key":
        return {"action": "key", "combo": args.combo}
    if args.cmd == "orient":
        if str(args.value).lower() == "auto":
            return {"action": "auto_orient"}
        return {"action": "orient", "value": int(args.value)}
    return {"action": args.cmd}


def cmd_hid(args: argparse.Namespace, cfg: Config) -> int:
    from . import cli

    payload = cli._build_hid_payload(args)
    if not args.mock and not args.direct:
        res = cli._daemon_request(cfg, "/api/hid", payload=payload, timeout=5.0)
        if res is not None:
            print(f"ok={res.get('ok')} rtt={res.get('rtt_ms', '-')}ms reply={res.get('reply') or res.get('error', '')} (via daemon)")
            return 0 if res.get("ok") else 1

    if args.cmd == "orient" and str(args.value).lower() == "auto":
        ctrl = cli.HubController(cfg, mock=args.mock)
        try:
            res = ctrl.auto_orient_now()
            print(json.dumps(res, ensure_ascii=False))
            return 0 if res.get("ok") else 1
        finally:
            ctrl.close()

    if not args.mock and cfg.hid_backend != "serial":
        print("Start hub serve for host HID", file=sys.stderr)
        return 2
    hid = cli.MockHID() if args.mock else cli.SerialHID(port=cfg.serial_port, baud=cfg.serial_baud)
    try:
        if args.cmd == "tap":
            res_obj = hid.tap(args.x, args.y)
        elif args.cmd == "swipe":
            res_obj = hid.swipe(args.x1, args.y1, args.x2, args.y2)
        elif args.cmd == "type":
            res_obj = hid.type_text(args.text)
        elif args.cmd == "key":
            res_obj = hid.key(args.combo)
        elif args.cmd == "home":
            res_obj = hid.home()
        elif args.cmd == "back":
            res_obj = hid.back()
        elif args.cmd == "clear":
            res_obj = hid.clear()
        elif args.cmd == "orient":
            res_obj = hid.set_orient(int(args.value))
        else:
            return 1
        print(f"ok={res_obj.ok} rtt={res_obj.rtt_ms}ms reply={res_obj.reply}")
        return 0 if res_obj.ok else 1
    finally:
        hid.close()


def cmd_bt(args: argparse.Namespace, cfg: Config) -> int:
    from . import cli

    action = args.bt_cmd
    if action == "status":
        data = cli.collect_audio_status()
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0 if data.get("bt_audio_ready") else 1
    if action == "pair":
        res = cli.enable_bt_pairing(args.timeout)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        if res.get("ok"):
            print(f"\n蓝牙已开启可发现 {args.timeout} 秒：请在 iPhone 设置 → 蓝牙 里点击连接 '{res['controller'].get('name')}'。")
        return 0 if res.get("ok") else 1
    if action == "route":
        res = cli.ensure_hfp_routing()
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1
    return 1
