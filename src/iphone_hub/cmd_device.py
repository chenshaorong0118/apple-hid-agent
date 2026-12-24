from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from .action_result import ControlDenied, outcome
from .config import Config, extension_error
from .daemon_client import writer_options
from .manual_control import migration_required
from .request_schema import decode_object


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


def _report(result: dict[str, Any] | None) -> int:
    if result is None:
        result = outcome("input", "rejected", "Daemon unreachable. Start hub serve. No direct retry.")
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0 if result.get("ok") is True and not result.get("outcome_unknown") else 1


def _ticket(headers) -> dict[str, str]:
    return {"control_epoch": headers["X-Control-Epoch"], "frame_id": headers["X-Frame-Id"]}


def _observe(args: argparse.Namespace, cfg: Config, ctrl, auth: dict[str, str]) -> int:
    from . import cli

    if ctrl is not None:
        jpeg, headers = ctrl.manual.frame()
    else:
        frame = cli._daemon_request(cfg, "/api/kvm/frame", **auth)
        if not frame or "jpeg" not in frame:
            return _report(frame)
        jpeg, headers = frame["jpeg"], frame["headers"]
    ids = _ticket(headers)
    if not all(ids.values()):
        return _report(outcome("observe", "rejected", "Missing frame credentials"))
    # Never clobber an existing image or follow a symlink supplied as output.
    with os.fdopen(os.open(args.output, os.O_CREAT | os.O_WRONLY | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600), "wb") as f:
        f.write(jpeg)
    _report({"ok": True, **ids, "output": args.output, "width": int(headers["X-Frame-Width"]),
             "height": int(headers["X-Frame-Height"]), "generation": headers["X-Frame-Generation"]})
    if not args.direct:
        return 0
    # No transferable direct credentials. One request, in this process, after observation.
    raw = sys.stdin.buffer.readline(4097)
    if not raw:
        return 0
    if len(raw) > 4096:
        raise ValueError
    return _report(ctrl.execute_hid(decode_object(raw)))


def cmd_hid(args: argparse.Namespace, cfg: Config) -> int:
    from . import cli

    ctrl = None
    try:
        auth = writer_options(args, cfg)
        if args.direct and args.cmd != "observe" and not args.mock:
            return _report(outcome("input", "rejected", "Use hub observe --direct --output FILE, "
                                   "then send one JSON action with the displayed ticket on stdin."))
        if args.mock or args.direct:
            ctrl = cli.HubController(cfg, mock=args.mock)
            ctrl.device.claim()
        if args.cmd == "observe":
            return _observe(args, cfg, ctrl, auth)
        payload = cli._build_hid_payload(args)
        if args.mock:
            _, headers = ctrl.manual.frame()
            return _report(ctrl.execute_hid({**payload, **_ticket(headers)}))
        epoch, frame_id = getattr(args, "control_epoch", None), getattr(args, "frame_id", None)
        if not epoch or (args.cmd != "home" and not frame_id):
            return _report(migration_required())
        payload["control_epoch"] = epoch
        if frame_id is not None:
            payload["frame_id"] = frame_id
        status = cli._daemon_request(cfg, "/api/kvm/status", **auth)
        if not status or status.get("ok") is not True:
            return _report(status)
        if (status.get("control_capabilities") or {}).get("hid_version") != 2:
            return _report(outcome("input", "rejected", "Upgrade hub serve before sending ticketed input."))
        result = cli._daemon_request(cfg, "/api/hid", payload=payload, timeout=8.0, **auth)
        if result is not None and result.get("ok") is not False and (
                result.get("action") != payload["action"] or result.get("outcome") != "sent"
                or result.get("outcome_unknown") is not False):
            return _report(outcome("input", "outcome_unknown", "Missing acknowledgment. Do not replay."))
        return _report(result)
    except (OSError, RuntimeError, ValueError, KeyError, RecursionError) as exc:
        message = str(exc) if isinstance(exc, ControlDenied) else "Check arguments, device ownership and output path."
        return _report(outcome("input", "rejected", message))
    finally:
        if ctrl is not None:
            ctrl.close()


def cmd_bt(args: argparse.Namespace, cfg: Config) -> int:
    from . import cli

    action = args.bt_cmd
    if action == "status":
        if error := extension_error(cfg, "voice"):
            return _report({"ok": False, "error": error})
        data = cli.collect_audio_status()
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0 if data.get("bt_audio_ready") else 1
    payload = {"timeout_s": args.timeout} if action == "pair" else {}
    return _report(cli._daemon_request(cfg, "/api/audio/bt-" + action, payload, timeout=15.0))
