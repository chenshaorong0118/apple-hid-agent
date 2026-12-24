from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from importlib.util import find_spec
from pathlib import Path
from typing import Any

import cv2
import psutil

from .backends import model_status
from .config import Config, OCR_BACKENDS
from .decisions import decisions_provider


def _cmd_exists(name: str) -> str | None:
    return shutil.which(name)


def _run_quick(cmd: list[str], timeout: float = 4.0) -> tuple[int, str]:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout + "\n" + r.stderr).strip()
    except Exception as exc:
        return -1, str(exc)


def collect_doctor(cfg: Config) -> dict[str, Any]:
    from . import cli

    vm = psutil.virtual_memory()
    grp = cli.grp
    user_groups = sorted(
        {grp.getgrgid(g).gr_name for g in os.getgroups()}
        | {g.gr_name for g in grp.getgrall() if os.getenv("USER", "") in g.gr_mem}
    ) if grp is not None else []

    va_rc, va_out = cli._run_quick(["vainfo", "--display", "drm", "--device", "/dev/dri/renderD128"])
    va_h264 = va_rc == 0 and "VAProfileH264" in va_out
    va_hevc = va_rc == 0 and "VAProfileHEVC" in va_out

    gst_va_rc, _ = cli._run_quick(["gst-inspect-1.0", "vah264dec"])
    elements = {name: cli._run_quick(["gst-inspect-1.0", name])[0] == 0
                for name in ("videoconvert", "jpegenc", "multifilesink", "avdec_h264")}
    avahi_rc, avahi_out = cli._run_quick(["systemctl", "is-active", "avahi-daemon"])
    bt_rc, bt_out = cli._run_quick(["systemctl", "is-active", "bluetooth"])
    pw_rc, pw_out = cli._run_quick(["systemctl", "--user", "is-active", "pipewire"])
    ux_rc, ux_out = cli._run_quick(["systemctl", "--user", "is-active", "iphone-hub-uxplay.service"])
    web_rc, web_out = cli._run_quick(["systemctl", "--user", "is-active", "iphone-hub-web.service"])
    iw_rc, iw_out = cli._run_quick(["iw", "dev"])

    serial_port = cli.discover_serial_port(cfg.serial_port)
    audio_st = cli.collect_audio_status()

    checks = []

    def check(name, category, status, detail, hint):
        checks.append({"id": name, "category": category, "status": status, "detail": detail,
                       "next_step": hint if status in ("warn", "fail") else ""})

    uxplay = cli._cmd_exists(os.getenv("UXPLAY_BIN") or "uxplay")
    check("uxplay", "screen", "pass" if uxplay else "fail", uxplay or "UxPlay missing",
          "Install uxplay or set UXPLAY_BIN to its executable path.")
    for name, found in elements.items():
        package = {"videoconvert": "plugins-base", "avdec_h264": "libav"}.get(name, "plugins-good")
        check(f"gst_{name}", "screen", "pass" if found else "fail", name,
              f"Install gstreamer1.0-{package} and verify with gst-inspect-1.0 {name}.")
    check("serial_port", "hid", "pass" if serial_port else "fail", serial_port or "No ESP32 serial port",
          "Connect the board by USB and check SERIAL_PORT.")
    access = os.access(serial_port, os.R_OK | os.W_OK) if serial_port else None
    check("serial_rw", "hid", "skip" if access is None else "pass" if access else "fail",
          f"Read/write access to {serial_port}" if serial_port else "No port to test",
          "Check device permissions and dialout membership, then log in again.")
    ocr = cfg.vision_backend in OCR_BACKENDS
    ocr_ready = ocr and all(find_spec(pkg) for pkg in ("rapidocr_onnxruntime", "onnxruntime"))
    check("ocr", "screen", "skip" if not ocr else "pass" if ocr_ready else "fail",
          f"OCR for {cfg.vision_backend}", "Install local OCR with uv sync --locked --extra all.")
    check("mcp", "mcp", "pass" if find_spec("mcp") else "warn", "Optional MCP transport",
          "Install the mcp extra if using MCP.")
    models = model_status(cfg)
    key = {"openai_grid": "OPENAI_GRID_API_KEY", "openai_ocr": "OPENAI_API_KEY"}.get(cfg.vision_backend, "GEMINI_API_KEY")
    check("vision_key", "provider", "pass" if models["api_configured"] else "fail", cfg.vision_backend,
          f"Configure {key} for the selected backend.")
    provider = decisions_provider(cfg) if ocr else "none"
    check("decisions_key", "provider", "skip" if provider == "none" else "pass" if models["decisions_enabled"] else "warn",
          f"Decisions provider: {provider}", f"Set {provider.upper()}_API_KEY or disable Decisions.")
    check("hfp", "hfp", "pass" if audio_st.get("bt_audio_ready") else "warn", "Bluetooth call audio",
          "Check Bluetooth, the HFP HF profile and PipeWire virtual sinks if using calls.")

    wifi_5g = False
    wifi_line = ""
    if iw_rc == 0:
        for ln in iw_out.splitlines():
            if "channel " in ln:
                wifi_line = ln.strip()
                if "5" in ln and "MHz" in ln:
                    wifi_5g = True

    return {
        "checks": checks,
        "host": {
            "logical_cpus": psutil.cpu_count(logical=True),
            "ram_total_gb": round(vm.total / (1024**3), 1),
            "ram_avail_gb": round(vm.available / (1024**3), 1),
            "wifi_5ghz": wifi_5g,
            "wifi_channel": wifi_line or "unknown",
        },
        "tools": {
            "uxplay": bool(uxplay),
            "ffmpeg": bool(cli._cmd_exists("ffmpeg")),
            "uv": bool(cli._cmd_exists("uv") or (Path.home() / ".local/bin/uv").exists()),
            "pw_cat": bool(cli._cmd_exists("pw-cat")),
            "pw_link": bool(cli._cmd_exists("pw-link")),
            "bluetoothctl": bool(cli._cmd_exists("bluetoothctl")),
            "busctl": bool(cli._cmd_exists("busctl")),
        },
        "video_decode": {
            "vaapi_h264": va_h264,
            "vaapi_hevc": va_hevc,
            "gst_vah264dec": gst_va_rc == 0,
            "gst_avdec_h264": elements["avdec_h264"],
        },
        "services": {
            "avahi_daemon": avahi_rc == 0 and avahi_out.strip() == "active",
            "bluetooth": bt_rc == 0 and bt_out.strip() == "active",
            "pipewire": pw_rc == 0 and pw_out.strip() == "active",
            "iphone_hub_uxplay": ux_rc == 0 and ux_out.strip() == "active",
            "iphone_hub_web": web_rc == 0 and web_out.strip() == "active",
        },
        "audio": audio_st,
        "permissions": {
            "dialout": "dialout" in user_groups,
            "video": "video" in user_groups,
            "render": "render" in user_groups,
        },
        "hardware": {
            "serial_port": serial_port,
            "esp32_connected": serial_port is not None,
        },
        "api": {
            "openai_key_configured": bool(cfg.openai_api_key),
            "base_url": cfg.openai_base_url or "https://api.openai.com/v1",
            "decisions_enabled": cfg.decisions_enabled,
            "decisions_model": cfg.decisions_model,
            "fast_model": cfg.fast_model,
            "plan_model": cfg.plan_model,
            "voice_model": cfg.voice_model,
            "voice_web_search": cfg.voice_web_search,
            "voice_search_model": cfg.voice_search_model,
            "web_url": cli._daemon_base(cfg),
        },
    }


def _audio_summary(audio: dict[str, Any]) -> str:
    def flag(value: Any) -> str:
        return "YES" if value is True else "NO" if value is False else "UNKNOWN"

    pw = audio.get("pipewire") or {}
    return (f"host={flag(audio.get('bt_audio_ready'))} HFP-link={flag(audio.get('hfp_link_ready'))} "
            f"from-phone={flag(pw.get('from_phone_ready'))} to-phone={flag(pw.get('to_phone_ready'))}")


def cmd_doctor(args: argparse.Namespace, cfg: Config) -> int:
    from . import cli

    data = cli.collect_doctor(cfg)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0

    def mark(ok: bool) -> str:
        return "OK" if ok else "MISS"

    print("=== iPhone Hub Doctor ===")
    for item in data.get("checks", []):
        print(f"[{item['status'].upper()}] {item['id']}: {item['detail']}")
        if item["next_step"]:
            print(f"  {item['next_step']}")
    h = data["host"]
    print(f"Host       : {h['logical_cpus']} vCPU | RAM {h['ram_avail_gb']}/{h['ram_total_gb']} GB | Wi-Fi: {h['wifi_channel']}")
    t = data["tools"]
    print(f"Tools      : uxplay={mark(t['uxplay'])} ffmpeg={mark(t['ffmpeg'])} pw-cat={mark(t['pw_cat'])} pw-link={mark(t['pw_link'])} btctl={mark(t['bluetoothctl'])} busctl={mark(t.get('busctl'))}")
    s = data["services"]
    print(
        f"Services   : avahi={mark(s['avahi_daemon'])} bt={mark(s['bluetooth'])} pipewire={mark(s['pipewire'])} "
        f"uxplay-svc={mark(s['iphone_hub_uxplay'])} web-svc={mark(s['iphone_hub_web'])}"
    )
    au = data["audio"]
    ctrl = au["bluetooth"]["controller"]
    pw = au["pipewire"]
    print(
        f"BT Audio   : ctrl={ctrl.get('name')} hfp_hf={mark(bool(ctrl.get('hfp_hf_supported')))} "
        f"virtual_sinks={mark(bool(pw.get('virtual_sinks_ready')))} {_audio_summary(au)}"
    )
    p = data["permissions"]
    print(f"Groups     : dialout={mark(p['dialout'])} video={mark(p['video'])} render={mark(p['render'])}")
    hw = data["hardware"]
    print(f"ESP32-S3   : {hw['serial_port'] or 'not plugged in (plug into USB when ready)'}")
    a = data["api"]
    print(
        f"OpenAI API : key={'SET' if a['openai_key_configured'] else 'EMPTY (.env)'} | "
        f"jev={a['decisions_model'] if a['decisions_enabled'] else 'off'} | plan={a['plan_model']} | "
        f"voice={a['voice_model']} (search={'ON:' + a['voice_search_model'] if a['voice_web_search'] else 'OFF'})"
    )
    print(f"Web UI     : {a['web_url']}/")
    return 0


def _print_status(st: dict[str, Any], *, via_daemon: bool = False) -> int:
    sc = st["screen"]
    hd = st["hid"]
    md = st["models"]
    au = st.get("audio") or {}
    pw = au.get("pipewire") or {}
    call = au.get("call") or {}
    suffix = " (via daemon)" if via_daemon else ""
    print(f"=== iPhone Hub Live Status{suffix} ===")
    ap_state = (
        f"CONNECTED ({sc['width']}x{sc['height']} {sc['orientation']})"
        if (sc.get("airplay_connected") and sc.get("has_frame"))
        else ("WAITING" if sc.get("uxplay_running") else "OFFLINE")
    )
    print(f"AirPlay    : {sc.get('airplay_name')} -> {ap_state}")
    if hd.get("ok"):
        ble = "CONNECTED" if hd.get("ble_connected") else "DISCONNECTED"
        print(
            f"ESP32-S3   : {hd.get('port')} | BLE={ble} enc={hd.get('encrypted')} "
            f"orient={hd.get('orient')} rtt={hd.get('rtt_ms')}ms sent={hd.get('sent')} fail={hd.get('fail')}"
        )
    else:
        print(f"ESP32-S3   : ERROR ({hd.get('error', 'unavailable')})")
    print(
        f"BT Audio   : sinks={'OK' if pw.get('virtual_sinks_ready') else 'MISS'} | "
        f"{_audio_summary(au)} | call={call.get('state', 'idle')}"
    )
    print(
        f"Models     : Jev={'ON (' + md['decisions_model'] + ')' if md['decisions_enabled'] else 'OFF'} | "
        f"Planner={md['plan_model']} | Voice={md.get('voice_model')} "
        f"(WebSearch={'ON:' + str(md.get('voice_search_model')) if md.get('voice_web_search') else 'OFF'})"
    )
    print(f"Ready      : {'YES (Zero-App Ready)' if st['ready'] else 'NO'}")
    return 0 if st["ready"] else 1


def cmd_status(args: argparse.Namespace, cfg: Config) -> int:
    from . import cli
    from .daemon_client import writer_options

    try:
        auth = writer_options(args, cfg)
    except (OSError, ValueError, RecursionError):
        print("Check the private writer file and daemon address.", file=sys.stderr)
        return 1
    if not args.mock and not args.direct:
        st = cli._daemon_request(cfg, "/api/status", timeout=3.0, **auth)
        if st is None:
            print("Daemon unreachable. Start hub serve or use explicit --direct.", file=sys.stderr)
            return 1
        if "screen" not in st:
            print(f"Error (daemon): {st.get('error', 'Invalid status')}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(st, ensure_ascii=False, indent=2))
            return 0 if st["ready"] else 1
        return cli._print_status(st, via_daemon=True)

    ctrl = cli.HubController(cfg, mock=args.mock)
    try:
        ctrl.device.claim()
        st = ctrl.get_status()
        if args.json:
            print(json.dumps(st, ensure_ascii=False, indent=2))
            return 0 if st["ready"] else 1
        return cli._print_status(st, via_daemon=False)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        ctrl.close()


def _bench_ffmpeg_h264() -> dict[str, Any]:
    from . import cli

    if not cli._cmd_exists("ffmpeg"):
        return {"available": False}
    out: dict[str, Any] = {"available": True}
    with tempfile.TemporaryDirectory(prefix="hub-bench-") as td:
        clip = Path(td) / "test.h264"
        rc, _ = cli._run_quick(
            [
                "ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc2=size=1080x2340:rate=30:duration=2",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(clip),
            ],
            timeout=20.0,
        )
        if rc != 0 or not clip.exists():
            return {"available": True, "error": "failed to synthesize H.264 clip"}

        t0 = time.perf_counter()
        sw_rc, _ = cli._run_quick(["ffmpeg", "-i", str(clip), "-f", "null", "-"], timeout=15.0)
        sw_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        out["software_60f_ms"] = sw_ms if sw_rc == 0 else None
        out["software_fps"] = round(60.0 / (sw_ms / 1000.0), 1) if (sw_rc == 0 and sw_ms > 0) else None

        t1 = time.perf_counter()
        va_rc, _ = cli._run_quick(
            ["ffmpeg", "-hwaccel", "vaapi", "-hwaccel_device", "/dev/dri/renderD128", "-i", str(clip), "-f", "null", "-"],
            timeout=15.0,
        )
        va_ms = round((time.perf_counter() - t1) * 1000.0, 1)
        out["vaapi_60f_ms"] = va_ms if va_rc == 0 else None
        out["vaapi_fps"] = round(60.0 / (va_ms / 1000.0), 1) if (va_rc == 0 and va_ms > 0) else None
    return out


def cmd_bench(args: argparse.Namespace, cfg: Config) -> int:
    from . import cli

    rounds = max(3, int(args.rounds))
    logger = cli.RunLogger(cfg.runs_dir, run_id=f"bench-{time.strftime('%Y%m%d-%H%M%S')}", goal=f"offline-bench-{rounds}r")
    builder = cli.UITreeBuilder(cache_size=0)
    full_img = cli.generate_synthetic_iphone_screen(1179, 2556)
    full_img_alt = full_img.copy()
    cv2.rectangle(full_img_alt, (60, 160), (420, 230), (235, 240, 250), -1)

    t_cold0 = time.perf_counter()
    small_warm = cli.resize_to_width(full_img, cfg.screen_width)
    warm_tree = builder.build(small_warm)
    cold_ms = round((time.perf_counter() - t_cold0) * 1000.0, 1)
    logger.record_stage("cold_start_ocr", cold_ms, elements=len(warm_tree.elements))
    logger.save_step_artifact(0, "synthetic_540.jpg", cli.encode_jpeg(small_warm))
    logger.save_step_artifact(0, "tree.txt", warm_tree.listing())

    for _ in range(1, rounds + 1):
        t0 = time.perf_counter()
        small = cli.resize_to_width(full_img, cfg.screen_width)
        _ = cli.encode_jpeg(small, quality=80)
        logger.record_stage("resize_jpeg", (time.perf_counter() - t0) * 1000.0)

        tree = builder.build(small)
        logger.record_stage("uitree_ocr", tree.ocr_ms, elements=len(tree.elements))
        logger.record_stage("uitree_cv", tree.cv_ms)
        logger.record_stage("uitree_total", tree.total_ms)

        t_diff0 = time.perf_counter()
        _ = cli.frames_changed(small, cli.resize_to_width(full_img_alt, cfg.screen_width))
        logger.record_stage("frame_diff", (time.perf_counter() - t_diff0) * 1000.0)

    h264_bench = cli._bench_ffmpeg_h264()
    summary = logger.finalize(status="done", answer="benchmark complete")
    summary["h264_decode_1080x2340"] = h264_bench
    logger.summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    lat = summary["latencies"]
    res = summary["resources"]
    print("=== iPhone Hub Offline Benchmark ===")
    print(f"Synthetic Frame  : 1179x2556 -> {cfg.screen_width}px | detected {len(warm_tree.elements)} UI elements")
    print(f"Cold Start OCR   : {cold_ms:.1f} ms")
    print(f"Resize + JPEG    : P50={lat['resize_jpeg']['p50_ms']} ms | P95={lat['resize_jpeg']['p95_ms']} ms")
    print(
        f"UITree Total     : P50={lat['uitree_total']['p50_ms']} ms | P95={lat['uitree_total']['p95_ms']} ms "
        f"(OCR P50={lat['uitree_ocr']['p50_ms']} ms, CV P50={lat['uitree_cv']['p50_ms']} ms)"
    )
    print(f"Frame Diff (MAD) : P50={lat['frame_diff']['p50_ms']} ms")
    if h264_bench.get("available"):
        print(
            f"H.264 60f Decode : VA-API={h264_bench.get('vaapi_60f_ms')} ms ({h264_bench.get('vaapi_fps')} fps) | "
            f"SW={h264_bench.get('software_60f_ms')} ms ({h264_bench.get('software_fps')} fps)"
        )
    print(
        f"Resource Usage   : Peak RSS={res['proc_rss_mb_peak']} MB | P95 CPU={res['proc_cpu_pct_p95']}% "
        f"| Peak CPU={res['proc_cpu_pct_peak']}% ({res['proc_cores_equiv_peak']} cores) | Temp={res['cpu_temp_c_peak']}°C"
    )
    print(f"Min Spec Est.    : {res['estimated_min_spec']['note']}")
    print(f"Artifacts saved  : {logger.root}")
    return 0


def cmd_tree(args: argparse.Namespace, cfg: Config) -> int:
    from . import cli

    bgr = cv2.imread(args.image)
    if bgr is None:
        print(f"Error: cannot read image {args.image}", file=sys.stderr)
        return 1
    small = cli.resize_to_width(bgr, cfg.screen_width)
    tree = cli.UITreeBuilder().build(small)
    print(f"Built UITree in {tree.total_ms} ms (OCR {tree.ocr_ms} ms, CV {tree.cv_ms} ms), {len(tree.elements)} elements:")
    print(tree.listing())
    return 0
