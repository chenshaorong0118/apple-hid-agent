from __future__ import annotations

import argparse
import json
import signal
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from .backends import make_backends
from .config import Config
from .task_device import TaskDevice


def _new_entries(entries, last_seq):
    for index, entry in enumerate(entries, 1):
        seq = entry.get("seq", index)
        if seq > last_seq:
            last_seq = seq
            yield seq, entry


def _run_via_daemon(args: argparse.Namespace, cfg: Config) -> int:
    from . import cli

    start = cli._daemon_request(
        cfg,
        "/api/run",
        payload={
            "goal": args.goal,
            "max_steps": args.max_steps,
            "use_jev": not args.no_jev,
            "safety_confirm": False if args.auto_confirm else cfg.safety_confirm,
        },
        timeout=4.0,
    )
    if start is None:
        print("Daemon unreachable. No local action attempted.", file=sys.stderr)
        return 1
    if not start.get("ok"):
        print(f"Error (daemon): {start.get('error')}", file=sys.stderr)
        return 1

    run_id = start.get("run_id")
    if not run_id:
        print("Daemon returned no run ID", file=sys.stderr)
        return 1
    print(f"[daemon] Started run {run_id}: {args.goal}", flush=True)
    path = "/api/status?" + urlencode({"run_id": run_id})
    last_seq = 0
    last_contact = time.monotonic()
    try:
        while True:
            time.sleep(0.5)
            st = cli._daemon_request(cfg, path, timeout=3.0)
            if not st:
                if time.monotonic() - last_contact >= 15:
                    print("Daemon disconnected for 15 seconds", file=sys.stderr)
                    return 1
                continue
            last_contact = time.monotonic()
            if st.get("error"):
                print(f"Error (daemon): {st['error']}", file=sys.stderr)
                return 1
            job = st.get("job") or {}
            if job.get("run_id") != run_id:
                print(f"Run {run_id} no longer available", file=sys.stderr)
                return 1
            for last_seq, ev in _new_entries(st.get("events") or [], last_seq):
                print(f"  {json.dumps(ev, ensure_ascii=False)}", flush=True)
            if not job.get("running"):
                summary = job.get("summary")
                if summary:
                    print(json.dumps(summary, ensure_ascii=False, indent=2))
                return 0 if job.get("status") == "done" else 1
    except KeyboardInterrupt:
        print("\n[daemon] Sending stop signal...", file=sys.stderr)
        cli._daemon_request(cfg, "/api/stop", payload={"run_id": run_id}, timeout=3.0)
        return 130


def cmd_run(args: argparse.Namespace, cfg: Config) -> int:
    from . import cli

    via_mcp = not args.mock and not args.direct and cfg.vision_backend == "live"
    precise = getattr(args, "precise_scroll", False)
    if precise and not via_mcp:
        print("--precise-scroll requires VISION_BACKEND=live and a running hub", file=sys.stderr)
        return 2
    ctrl = None
    if via_mcp:
        from .live_device import LiveDevice
        from .screen import ScreenUnavailable
        try:
            hid = screen = LiveDevice(cfg, precise_scroll=precise)
        except ScreenUnavailable as exc:
            print(str(exc), file=sys.stderr)
            return 2
    else:
        if not args.mock and not args.direct:
            return cli._run_via_daemon(args, cfg)
        screen = cli.MockScreen(Path(args.mock_image) if args.mock_image else None) if args.mock else None
        ctrl = cli.HubController(cfg, mock=args.mock, screen=screen)
        try:
            ctrl.device.claim()
            with ctrl._job_lock:
                owner = ctrl.writers.claim_locked("run")
            hid = screen = TaskDevice(ctrl, owner)
        except (OSError, RuntimeError) as exc:
            ctrl.close()
            print(str(exc), file=sys.stderr)
            return 2
    try:
        if not args.mock:
            hid_info = hid.status_info()
            if not hid_info.get("ble_connected"):
                print(
                    "Error: ESP32-S3 BLE is not connected to iPhone/iPad (conn=0). "
                    "Please connect to 'iHIDCore-Hub' in iOS Bluetooth Settings.",
                    file=sys.stderr,
                )
                return 2
            scr_info = screen.status()
            if not scr_info.get("airplay_connected"):
                print(
                    f"Error: AirPlay mirroring is not connected to '{cfg.airplay_name}'. "
                    "Open Control Center > Screen Mirroring on iPhone/iPad.",
                    file=sys.stderr,
                )
                return 2

        logger = cli.RunLogger(cfg.runs_dir, goal=args.goal)
        brain, jev, use_ocr = make_backends(
            cfg, use_jev=not args.no_jev, via_mcp=via_mcp,
            openai_brain=cli.OpenAIBrain, luna=cli.LunaDecisionJev,
        )
        loop = cli.AgentLoop(
            screen=screen,
            hid=hid,
            brain=brain,
            tree_builder=cli.UITreeBuilder() if use_ocr else None,
            logger=logger,
            cfg=cli.LoopConfig(
                use_ocr=use_ocr,
                fast_settle=cfg.fast_settle_enabled or not use_ocr,
                save_debug_frames=cfg.save_debug_frames,
                max_steps=args.max_steps,
                screen_width=cfg.screen_width,
                safety_confirm=False if args.auto_confirm else cfg.safety_confirm,
                auto_orient=cfg.auto_orient and not via_mcp,
                landscape_orient=cfg.landscape_orient,
                action_cache_enabled=cfg.action_cache_enabled is True,
            ),
            jev=jev,
            confirm_fn=(lambda *_: False) if via_mcp else None,
        )
        summary = loop.run(args.goal)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        print(f"\nRun logs & screenshots: {logger.root}")
        return 0 if summary["status"] == "done" else 1
    finally:
        if ctrl is not None:
            ctrl.close()
        else:
            screen.close()


def cmd_serve(args: argparse.Namespace, cfg: Config) -> int:
    from . import cli

    host = args.host or cfg.web_host
    port = int(args.port or cfg.web_port)
    ctrl = cli.HubController(cfg, mock=args.mock)
    try:
        server = cli.create_server(ctrl, host=host, port=port)
    except (ValueError, RuntimeError, OSError) as exc:
        ctrl.close()
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    def _handle_sig(_signum: int, _frame: Any) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)
    print(f"iPhone Hub Web Console listening on http://{host}:{port}/", flush=True)
    try:
        from .server import operator_access

        with operator_access(server) as path:
            print(f"Operator rearm key file (local only): {path}", flush=True)
            server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        ctrl.close()
    return 0
