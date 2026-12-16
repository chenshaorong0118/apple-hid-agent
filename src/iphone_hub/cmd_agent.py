from __future__ import annotations

import argparse
import json
import signal
import sys
import time
from pathlib import Path
from typing import Any

from .config import Config


def _run_via_daemon(args: argparse.Namespace, cfg: Config) -> int | None:
    from . import cli

    start = cli._daemon_request(
        cfg,
        "/api/run",
        payload={
            "goal": args.goal,
            "vision_backend": cfg.vision_backend,
            "max_steps": args.max_steps,
            "use_jev": not args.no_jev,
            "safety_confirm": False if args.auto_confirm else cfg.safety_confirm,
        },
        timeout=4.0,
    )
    if start is None:
        return None
    if not start.get("ok"):
        print(f"Error (daemon): {start.get('error')}", file=sys.stderr)
        return 1

    run_id = start.get("run_id")
    print(f"[daemon] Started run {run_id}: {args.goal}", flush=True)
    seen = 0
    try:
        while True:
            time.sleep(0.5)
            st = cli._daemon_request(cfg, "/api/status", timeout=3.0)
            if not st:
                continue
            if st.get("error"):
                print(f"Error (daemon): {st['error']}", file=sys.stderr)
                return 1
            evs = st.get("events", [])
            for ev in evs[seen:]:
                print(f"  {json.dumps(ev, ensure_ascii=False)}", flush=True)
            seen = len(evs)
            job = st.get("job", {})
            if not job.get("running"):
                summary = job.get("summary")
                if summary:
                    print(json.dumps(summary, ensure_ascii=False, indent=2))
                return 0 if job.get("status") == "done" else 1
    except KeyboardInterrupt:
        print("\n[daemon] Sending stop signal...", file=sys.stderr)
        cli._daemon_request(cfg, "/api/stop", payload={}, timeout=3.0)
        return 130


def cmd_run(args: argparse.Namespace, cfg: Config) -> int:
    from . import cli

    desktop = sys.platform in {"darwin", "win32"}
    via_mcp = not desktop and not args.mock and not args.direct and cfg.vision_backend == "live"
    precise = getattr(args, "precise_scroll", False)
    if precise and not via_mcp:
        print("--precise-scroll requires VISION_BACKEND=live and a running Linux hub", file=sys.stderr)
        return 2
    if via_mcp and not cfg.model_configured:
        print("GEMINI_API_KEY missing. Manual and MCP control remain available.", file=sys.stderr)
        return 2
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
            rc = cli._run_via_daemon(args, cfg)
            if rc is not None:
                return rc
        if not args.mock and (cfg.hid_backend != "serial" or (desktop and not args.direct)):
            print("Start hub serve for desktop or host HID", file=sys.stderr)
            return 2
        hid = cli.MockHID() if args.mock else cli.SerialHID(port=cfg.serial_port, baud=cfg.serial_baud)
        screen = cli.MockScreen(Path(args.mock_image) if args.mock_image else None) if args.mock else cli.UxPlayScreen(cfg.airplay_name)
    try:
        if not args.mock:
            hid_info = hid.status_info()
            if not hid_info.get("ble_connected"):
                print(
                    "HID disconnected. Check pairing and HID_PEER for host HID.",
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

        if not args.mock and not cfg.model_configured:
            print(f"{cfg.model_key} missing. Manual and MCP control remain available.", file=sys.stderr)
            return 2
        logger = cli.RunLogger(cfg.runs_dir, goal=args.goal)
        from .live_brain import GeminiLiveBrain, make_vision_brain
        vision = cfg.vision_backend != "openai_ocr"
        if via_mcp:
            brain = GeminiLiveBrain(cfg, via_mcp=True)
        elif vision:
            brain = make_vision_brain(cfg)
        else:
            brain = cli.OpenAIBrain(
                api_key=cfg.openai_api_key,
                base_url=cfg.openai_base_url,
                fast_model=cfg.fast_model,
                plan_model=cfg.plan_model,
            )
        jev = None
        if not vision and cfg.decisions_enabled and not args.no_jev:
            jev = cli.LunaDecisionJev(
                api_key=cfg.openai_api_key,
                base_url=cfg.openai_base_url,
                model=cfg.decisions_model,
                confidence_threshold=cfg.decisions_threshold,
                done_threshold=cfg.decisions_done_threshold,
            )
        loop = cli.AgentLoop(
            screen=screen,
            hid=hid,
            brain=brain,
            tree_builder=None if vision else cli.UITreeBuilder(),
            logger=logger,
            cfg=cli.LoopConfig(
                use_ocr=not vision,
                fast_settle=cfg.fast_settle_enabled or vision,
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
        screen.close()
        if hid is not screen:
            hid.close()


def cmd_serve(args: argparse.Namespace, cfg: Config) -> int:
    from . import cli

    host = args.host or cfg.web_host
    port = int(args.port or cfg.web_port)
    hid = screen = None
    try:
        if not args.mock:
            if cfg.hid_backend not in {"serial", "host"}:
                raise ValueError("HID_BACKEND must be serial or host")
            if cfg.hid_backend == "host":
                if host not in {"127.0.0.1", "localhost", "::1"}:
                    raise ValueError("Host HID requires a loopback listener")
                from .host_hid import HostHID
                hid = HostHID(cfg.hid_peer)
            if sys.platform == "darwin":
                from .mac_screen import MacScreen
                screen = MacScreen(cfg.airplay_name)
            elif sys.platform == "win32":
                from .win_screen import WindowsScreen
                screen = WindowsScreen()
        ctrl = (cli.HubController(cfg, mock=args.mock) if hid is None and screen is None
                else cli.HubController(cfg, hid=hid, screen=screen))
    except Exception as exc:
        if hid:
            hid.close()
        if screen:
            screen.close()
        print(f"Startup failed: {exc}. For host HID install --extra host-hid.", file=sys.stderr)
        return 1
    try:
        server = cli.create_server(ctrl, host=host, port=port)
    except (ValueError, OSError) as exc:
        ctrl.close()
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    def _handle_sig(_signum: int, _frame: Any) -> None:
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)
    print(f"iPhone Hub Web Console listening on http://{host}:{port}/", flush=True)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        ctrl.close()
    return 0
