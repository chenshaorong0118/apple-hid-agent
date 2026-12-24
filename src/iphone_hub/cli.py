from __future__ import annotations

import argparse
import sys

try:
    import grp
except ImportError:  # Windows
    grp = None

from .brain import OpenAIBrain
from .bt_audio import collect_audio_status, enable_bt_pairing, ensure_hfp_routing
from .config import Config
from .decisions import LunaDecisionJev
from .hid import MockHID, SerialHID, discover_serial_port
from .loop import AgentLoop, LoopConfig
from .screen import MockScreen, UxPlayScreen, encode_jpeg, frames_changed, generate_synthetic_iphone_screen, resize_to_width
from .server import HubController, create_server
from .telemetry import RunLogger
from .uitree import UITreeBuilder
from .voice import perform_web_search

# Keep the original CLI namespace for callers and runtime dependency patches.
from .daemon_client import _daemon_base, _daemon_request
from .cmd_diagnostics import (
    _cmd_exists,
    _run_quick,
    collect_doctor,
    cmd_doctor,
    _print_status,
    cmd_status,
    _bench_ffmpeg_h264,
    cmd_bench,
    cmd_tree,
)
from .cmd_device import _build_hid_payload, cmd_hid, cmd_bt
from .cmd_call import cmd_search, cmd_call, cmd_call_ctl
from .cmd_agent import _run_via_daemon, cmd_run, cmd_serve

__all__ = [
    "main", "build_parser", "Config", "cmd_doctor", "cmd_status", "cmd_bench", "cmd_tree", "cmd_hid", "cmd_bt",
    "cmd_search", "cmd_call", "cmd_call_ctl", "cmd_run", "cmd_serve", "collect_doctor",
    "_daemon_base", "_daemon_request", "_cmd_exists", "_run_quick", "_print_status", "_bench_ffmpeg_h264",
    "_build_hid_payload", "_run_via_daemon",
    "OpenAIBrain", "collect_audio_status", "enable_bt_pairing", "ensure_hfp_routing",
    "LunaDecisionJev", "MockHID", "SerialHID", "discover_serial_port", "AgentLoop", "LoopConfig",
    "MockScreen", "UxPlayScreen", "encode_jpeg", "frames_changed", "generate_synthetic_iphone_screen", "resize_to_width",
    "HubController", "create_server", "RunLogger", "UITreeBuilder", "perform_web_search",
]


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="iphone-hub", description="Zero-App iPhone/iPad Hardware AI & BT HFP Voice Hub")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_doc = sub.add_parser("doctor", help="Inspect host hardware, PipeWire BT HFP, UxPlay, systemd, ESP32 & API")
    p_doc.add_argument("--json", action="store_true", help="Output JSON")

    p_st = sub.add_parser("status", help="Show live AirPlay + ESP32-S3 BLE + Classic BT HFP + Call readiness")
    p_st.add_argument("--json", action="store_true", help="Output JSON")
    p_st.add_argument("--mock", action="store_true")
    p_st.add_argument("--direct", action="store_true", help="Talk to hardware directly instead of the running web daemon")

    p_bt = sub.add_parser("bt", help="Manage Classic Bluetooth HFP passthrough on Linux")
    bt_sub = p_bt.add_subparsers(dest="bt_cmd", required=True)
    bt_sub.add_parser("status", help="Inspect Bluetooth controller, paired phones, and PipeWire HFP nodes")
    p_bt_pair = bt_sub.add_parser("pair", help="Make Linux Bluetooth discoverable/pairable for iPhone HFP")
    p_bt_pair.add_argument("--timeout", type=int, default=180)
    bt_sub.add_parser("route", help="Force-route active HFP SCO streams to isolated PipeWire virtual sinks")

    p_srch = sub.add_parser("search", help="Test live OpenAI Responses API web_search used by the voice model")
    p_srch.add_argument("query", help="Search query")

    p_call = sub.add_parser("call", help="Dial on iPhone via BLE HID + bridge live AI voice over Classic Bluetooth HFP")
    p_call.add_argument("--target", default="", help="Phone number or contact name (omit with --channel manual)")
    p_call.add_argument("--brief", required=True, help="Instructions / objective for the AI voice assistant")
    p_call.add_argument("--channel", choices=["phone", "wechat", "facetime", "manual"], default="phone")
    p_call.add_argument("--audio", choices=["bluetooth", "local", "usb"], default="bluetooth")
    p_call.add_argument("--voice", default="", help="OpenAI Realtime voice (marin, cedar, coral, sage, alloy, shimmer)")
    p_call.add_argument("--no-search", action="store_true", help="Disable live web_search tool during call")
    p_call.add_argument("--no-wait", action="store_true", help="Open uplink immediately instead of waiting for answer")
    p_call.add_argument("--detach", action="store_true", help="Return immediately without streaming live transcript")

    p_cs = sub.add_parser("call-stop", help="Stop active AI voice call session (add --hangup to also tap Hang Up)")
    p_cs.add_argument("--hangup", action="store_true", help="Also request one verified hangup attempt")
    p_hu = sub.add_parser("hangup", help="Locate and verify a hangup control on iPhone/iPad")
    p_hu.add_argument("--direct", action="store_true", help="Use an exclusive local device session")
    p_hu.add_argument("--confirm-device", action="store_true", default=argparse.SUPPRESS,
                      help="With --direct, attest AirPlay, BLE and HFP all belong to the intended phone")
    p_ndg = sub.add_parser("nudge", help="Send a mid-call Whisper Nudge to the live AI voice session")
    p_ndg.add_argument("text")
    p_dtmf = sub.add_parser("dtmf", help="Send DTMF keypad tones into the active Bluetooth HFP call")
    p_dtmf.add_argument("digits")

    p_bench = sub.add_parser("bench", help="Run offline OCR/CV/H.264/resource benchmark and estimate minimum spec")
    p_bench.add_argument("--rounds", type=int, default=10, help="Number of benchmark iterations (default: 10)")

    p_tree = sub.add_parser("tree", help="Run UITree (OCR+CV) on an image file")
    p_tree.add_argument("image", help="Path to screenshot")

    observe = sub.add_parser("observe", help="Save the exact JPEG and print its one-use control ticket")
    observe.add_argument("--output", required=True, help="New JPEG path (never overwritten)")
    observe.add_argument("--mock", action="store_true")
    observe.add_argument("--direct", action="store_true", help="Hold the device and read one ticketed JSON action on stdin")

    for name in ("home", "back", "clear"):
        sp = sub.add_parser(name, help=f"Send '{name}' to ESP32-S3")
        sp.add_argument("--mock", action="store_true")
        sp.add_argument("--direct", action="store_true")

    p_tap = sub.add_parser("tap", help="Tap normalized 0..1000 coordinates on iPhone/iPad")
    p_tap.add_argument("x", type=int)
    p_tap.add_argument("y", type=int)
    p_tap.add_argument("--mock", action="store_true")
    p_tap.add_argument("--direct", action="store_true")

    p_sw = sub.add_parser("swipe", help="Swipe normalized 0..1000 coordinates on iPhone/iPad")
    p_sw.add_argument("x1", type=int)
    p_sw.add_argument("y1", type=int)
    p_sw.add_argument("x2", type=int)
    p_sw.add_argument("y2", type=int)
    p_sw.add_argument("--mock", action="store_true")
    p_sw.add_argument("--direct", action="store_true")

    p_type = sub.add_parser("type", help="Type UTF-8 text (Chinese/Japanese/Emoji) via HID Usage Page 0x10")
    p_type.add_argument("text")
    p_type.add_argument("--mock", action="store_true")
    p_type.add_argument("--direct", action="store_true")

    p_key = sub.add_parser("key", help="Send keyboard combo (enter, backspace, cmd+space, cmd+a, ...)")
    p_key.add_argument("combo")
    p_key.add_argument("--mock", action="store_true")
    p_key.add_argument("--direct", action="store_true")

    p_or = sub.add_parser("orient", help="Set touch orientation (0=portrait, 1=landscape-right, 2=landscape-left, 3=upside-down, or auto)")
    p_or.add_argument("value", help="0, 1, 2, 3, or auto")
    p_or.add_argument("--mock", action="store_true")
    p_or.add_argument("--direct", action="store_true")

    p_call.add_argument("--writer-file", default=argparse.SUPPRESS, metavar="NEWFILE",
                        help="Save the private call grant for a second local command")
    actions = ("home", "back", "clear", "tap", "swipe", "type", "key", "orient")
    for name in (*actions, "observe", "status", "call-stop", "hangup", "nudge", "dtmf"):
        sub.choices[name].add_argument("--writer-file", default=argparse.SUPPRESS, metavar="FILE",
                                       help="Use the grant from hub call for this request")
    for name in actions:
        command = sub.choices[name]
        command.add_argument("--control-epoch", default=argparse.SUPPRESS, help="Epoch returned by hub observe")
        command.add_argument("--frame-id", default=argparse.SUPPRESS, help="Original ticket from hub observe")

    p_run = sub.add_parser("run", help="Run closed-loop iPhone/iPad AI agent task")
    p_run.add_argument("goal", help="Task description")
    p_run.add_argument("--mock", action="store_true", help="Use synthetic screen and MockHID")
    p_run.add_argument("--mock-image", default="", help="Optional screenshot path for --mock")
    p_run.add_argument("--max-steps", type=int, default=20)
    p_run.add_argument("--auto-confirm", action="store_true", help="Skip interactive confirmation on high-risk actions")
    p_run.add_argument("--no-jev", action="store_true", help="Disable gpt-6-luna Decisions API fast-path")
    p_run.add_argument("--precise-scroll", action="store_true", default=argparse.SUPPRESS,
                       help="Limit vertical swipes for short lists (Live via the running hub)")
    p_run.add_argument("--direct", action="store_true", help="Run in-process instead of via running web daemon")

    p_srv = sub.add_parser("serve", help="Start the live Web Console + REST API server")
    p_srv.add_argument("--host", default="", help="Bind host (default from WEB_HOST or 127.0.0.1)")
    p_srv.add_argument("--port", type=int, default=0, help="Bind port (default from WEB_PORT or 8765)")
    p_srv.add_argument("--mock", action="store_true", help="Use MockScreen + MockHID")

    p_mcp = sub.add_parser("mcp", help="Expose a running local hub via MCP (install the mcp extra)")
    p_mcp.add_argument("--transport", choices=("stdio", "streamable-http"), default="stdio")
    return p


def main(argv: list[str] | None = None) -> int:
    cfg = Config.load()
    args = build_parser().parse_args(argv)
    if args.cmd == "mcp":
        try:
            from .mcp_server import serve_mcp
        except ImportError:
            print("MCP SDK unavailable. Install with uv sync --extra mcp.", file=sys.stderr)
            return 2
        return serve_mcp(cfg, args.transport)
    if args.cmd == "doctor":
        return cmd_doctor(args, cfg)
    if args.cmd == "status":
        return cmd_status(args, cfg)
    if args.cmd == "bt":
        return cmd_bt(args, cfg)
    if args.cmd == "search":
        return cmd_search(args, cfg)
    if args.cmd == "call":
        return cmd_call(args, cfg)
    if args.cmd in {"call-stop", "hangup", "nudge", "dtmf"}:
        return cmd_call_ctl(args, cfg)
    if args.cmd == "bench":
        return cmd_bench(args, cfg)
    if args.cmd == "tree":
        return cmd_tree(args, cfg)
    if args.cmd in {"observe", "tap", "swipe", "type", "key", "home", "back", "clear", "orient"}:
        return cmd_hid(args, cfg)
    if args.cmd == "run":
        return cmd_run(args, cfg)
    if args.cmd == "serve":
        return cmd_serve(args, cfg)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
