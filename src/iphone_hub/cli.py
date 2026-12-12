from __future__ import annotations

import argparse
import errno
import grp
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import cv2
import psutil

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


def _cmd_exists(name: str) -> str | None:
    return shutil.which(name)


def _run_quick(cmd: list[str], timeout: float = 4.0) -> tuple[int, str]:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout + "\n" + r.stderr).strip()
    except Exception as exc:
        return -1, str(exc)


def _daemon_base(cfg: Config) -> str:
    host = f"[{cfg.web_host}]" if ":" in cfg.web_host else cfg.web_host
    return f"http://{host}:{cfg.web_port}"


def _daemon_request(cfg: Config, path: str, payload: dict[str, Any] | None = None, timeout: float = 3.0) -> dict[str, Any] | None:
    url = _daemon_base(cfg) + path
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    if cfg.web_api_token:
        req.add_unredirected_header("Authorization", f"Bearer {cfg.web_api_token}")
    try:
        try:
            resp = urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as exc:
            with exc:
                detail = json.loads(exc.read().decode("utf-8"))
            return {**detail, "ok": False, "error": detail.get("error") or f"HTTP {exc.code}"}
        except OSError as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, (ConnectionRefusedError, socket.gaierror)) or getattr(reason, "errno", None) in (
                errno.ECONNREFUSED, errno.ENETUNREACH, errno.EHOSTUNREACH,
            ):
                return None
            raise
        with resp:
            result = json.loads(resp.read().decode("utf-8"))
            if not isinstance(result, dict):
                raise ValueError("Expected JSON object")
            return result
    except Exception as exc:
        return {"ok": False, "error": f"Daemon response uncertain ({exc}). No direct retry."}


def collect_doctor(cfg: Config) -> dict[str, Any]:
    vm = psutil.virtual_memory()
    user_groups = sorted(
        {grp.getgrgid(g).gr_name for g in os.getgroups()}
        | {g.gr_name for g in grp.getgrall() if os.getenv("USER", "") in g.gr_mem}
    )

    va_rc, va_out = _run_quick(["vainfo", "--display", "drm", "--device", "/dev/dri/renderD128"])
    va_h264 = va_rc == 0 and "VAProfileH264" in va_out
    va_hevc = va_rc == 0 and "VAProfileHEVC" in va_out

    gst_va_rc, _ = _run_quick(["gst-inspect-1.0", "vah264dec"])
    gst_sw_rc, _ = _run_quick(["gst-inspect-1.0", "avdec_h264"])
    avahi_rc, avahi_out = _run_quick(["systemctl", "is-active", "avahi-daemon"])
    bt_rc, bt_out = _run_quick(["systemctl", "is-active", "bluetooth"])
    pw_rc, pw_out = _run_quick(["systemctl", "--user", "is-active", "pipewire"])
    ux_rc, ux_out = _run_quick(["systemctl", "--user", "is-active", "iphone-hub-uxplay.service"])
    web_rc, web_out = _run_quick(["systemctl", "--user", "is-active", "iphone-hub-web.service"])
    iw_rc, iw_out = _run_quick(["iw", "dev"])

    serial_port = discover_serial_port(cfg.serial_port)
    audio_st = collect_audio_status()

    wifi_5g = False
    wifi_line = ""
    if iw_rc == 0:
        for ln in iw_out.splitlines():
            if "channel " in ln:
                wifi_line = ln.strip()
                if "5" in ln and "MHz" in ln:
                    wifi_5g = True

    return {
        "host": {
            "logical_cpus": psutil.cpu_count(logical=True),
            "ram_total_gb": round(vm.total / (1024**3), 1),
            "ram_avail_gb": round(vm.available / (1024**3), 1),
            "wifi_5ghz": wifi_5g,
            "wifi_channel": wifi_line or "unknown",
        },
        "tools": {
            "uxplay": bool(_cmd_exists("uxplay")),
            "ffmpeg": bool(_cmd_exists("ffmpeg")),
            "uv": bool(_cmd_exists("uv") or (Path.home() / ".local/bin/uv").exists()),
            "pw_cat": bool(_cmd_exists("pw-cat")),
            "pw_link": bool(_cmd_exists("pw-link")),
            "bluetoothctl": bool(_cmd_exists("bluetoothctl")),
        },
        "video_decode": {
            "vaapi_h264": va_h264,
            "vaapi_hevc": va_hevc,
            "gst_vah264dec": gst_va_rc == 0,
            "gst_avdec_h264": gst_sw_rc == 0,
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
            "web_url": _daemon_base(cfg),
        },
    }


def cmd_doctor(args: argparse.Namespace, cfg: Config) -> int:
    data = collect_doctor(cfg)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0

    def mark(ok: bool) -> str:
        return "OK" if ok else "MISS"

    print("=== iPhone Hub Doctor ===")
    h = data["host"]
    print(f"Host       : {h['logical_cpus']} vCPU | RAM {h['ram_avail_gb']}/{h['ram_total_gb']} GB | Wi-Fi: {h['wifi_channel']}")
    t = data["tools"]
    print(f"Tools      : uxplay={mark(t['uxplay'])} ffmpeg={mark(t['ffmpeg'])} pw-cat={mark(t['pw_cat'])} pw-link={mark(t['pw_link'])} btctl={mark(t['bluetoothctl'])}")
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
        f"virtual_sinks={mark(bool(pw.get('virtual_sinks_ready')))} connected={[d['name'] for d in au['bluetooth']['connected_devices']]}"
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
    bt_devs = (au.get("bluetooth") or {}).get("connected_devices") or []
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
        f"HFP={'ACTIVE' if pw.get('hfp_call_active') else 'IDLE'} | "
        f"connected={[d.get('name') for d in bt_devs]} | call={call.get('state', 'idle')}"
    )
    print(
        f"Models     : Jev={'ON (' + md['decisions_model'] + ')' if md['decisions_enabled'] else 'OFF'} | "
        f"Planner={md['plan_model']} | Voice={md.get('voice_model')} "
        f"(WebSearch={'ON:' + str(md.get('voice_search_model')) if md.get('voice_web_search') else 'OFF'})"
    )
    print(f"Ready      : {'YES (Zero-App Ready)' if st['ready'] else 'NO'}")
    return 0 if st["ready"] else 1


def cmd_status(args: argparse.Namespace, cfg: Config) -> int:
    if not args.mock and not args.direct:
        st = _daemon_request(cfg, "/api/status", timeout=3.0)
        if st is not None and "screen" not in st:
            print(f"Error (daemon): {st.get('error', 'Invalid status')}", file=sys.stderr)
            return 1
        if st is not None:
            if args.json:
                print(json.dumps(st, ensure_ascii=False, indent=2))
                return 0 if st["ready"] else 1
            return _print_status(st, via_daemon=True)

    ctrl = HubController(cfg, mock=args.mock)
    try:
        st = ctrl.get_status()
        if args.json:
            print(json.dumps(st, ensure_ascii=False, indent=2))
            return 0 if st["ready"] else 1
        return _print_status(st, via_daemon=False)
    finally:
        ctrl.close()


def cmd_bt(args: argparse.Namespace, cfg: Config) -> int:
    action = args.bt_cmd
    if action == "status":
        data = collect_audio_status()
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0 if data.get("bt_audio_ready") else 1
    if action == "pair":
        res = enable_bt_pairing(args.timeout)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        if res.get("ok"):
            print(f"\n蓝牙已开启可发现 {args.timeout} 秒：请在 iPhone 设置 → 蓝牙 里点击连接 '{res['controller'].get('name')}'。")
        return 0 if res.get("ok") else 1
    if action == "route":
        res = ensure_hfp_routing()
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1
    return 1


def cmd_search(args: argparse.Namespace, cfg: Config) -> int:
    res = perform_web_search(
        args.query,
        api_key=cfg.openai_api_key,
        base_url=cfg.openai_base_url,
        model=cfg.voice_search_model,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


def cmd_call(args: argparse.Namespace, cfg: Config) -> int:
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
    res = _daemon_request(cfg, "/api/call/start", payload=payload, timeout=5.0)
    if res is None:
        print(f"Error: iphone-hub-web daemon is not running on {_daemon_base(cfg)}. Start it with `iphone-hub serve` or `systemctl --user start iphone-hub-web`.", file=sys.stderr)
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
            au = _daemon_request(cfg, "/api/audio/status", timeout=3.0)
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
        _daemon_request(cfg, "/api/call/stop", payload={}, timeout=3.0)
        return 130


def cmd_call_ctl(args: argparse.Namespace, cfg: Config) -> int:
    if args.cmd == "hangup":
        if not getattr(args, "direct", False):
            res = _daemon_request(cfg, "/api/call/hangup", payload={}, timeout=8.0)
            if res is not None:
                print(json.dumps(res, ensure_ascii=False))
                return 0 if res.get("ok") else 1
        ctrl = HubController(cfg)
        try:
            res = ctrl.hangup_call_on_device(force=True)
            print(json.dumps(res, ensure_ascii=False))
            return 0 if res.get("ok") else 1
        finally:
            ctrl.close()
    if args.cmd == "call-stop":
        res = _daemon_request(cfg, "/api/call/stop", payload={"hangup_device": bool(getattr(args, "hangup", False))}, timeout=8.0)
    elif args.cmd == "nudge":
        res = _daemon_request(cfg, "/api/call/nudge", payload={"text": args.text}, timeout=3.0)
    elif args.cmd == "dtmf":
        res = _daemon_request(cfg, "/api/call/dtmf", payload={"digits": args.digits}, timeout=3.0)
    else:
        return 1
    if res is None:
        print("Error: daemon unreachable", file=sys.stderr)
        return 1
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("ok") else 1


def _bench_ffmpeg_h264() -> dict[str, Any]:
    if not _cmd_exists("ffmpeg"):
        return {"available": False}
    out: dict[str, Any] = {"available": True}
    with tempfile.TemporaryDirectory(prefix="hub-bench-") as td:
        clip = Path(td) / "test.h264"
        rc, _ = _run_quick(
            [
                "ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc2=size=1080x2340:rate=30:duration=2",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(clip),
            ],
            timeout=20.0,
        )
        if rc != 0 or not clip.exists():
            return {"available": True, "error": "failed to synthesize H.264 clip"}

        t0 = time.perf_counter()
        sw_rc, _ = _run_quick(["ffmpeg", "-i", str(clip), "-f", "null", "-"], timeout=15.0)
        sw_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        out["software_60f_ms"] = sw_ms if sw_rc == 0 else None
        out["software_fps"] = round(60.0 / (sw_ms / 1000.0), 1) if (sw_rc == 0 and sw_ms > 0) else None

        t1 = time.perf_counter()
        va_rc, _ = _run_quick(
            ["ffmpeg", "-hwaccel", "vaapi", "-hwaccel_device", "/dev/dri/renderD128", "-i", str(clip), "-f", "null", "-"],
            timeout=15.0,
        )
        va_ms = round((time.perf_counter() - t1) * 1000.0, 1)
        out["vaapi_60f_ms"] = va_ms if va_rc == 0 else None
        out["vaapi_fps"] = round(60.0 / (va_ms / 1000.0), 1) if (va_rc == 0 and va_ms > 0) else None
    return out


def cmd_bench(args: argparse.Namespace, cfg: Config) -> int:
    rounds = max(3, int(args.rounds))
    logger = RunLogger(cfg.runs_dir, run_id=f"bench-{time.strftime('%Y%m%d-%H%M%S')}", goal=f"offline-bench-{rounds}r")
    builder = UITreeBuilder(cache_size=0)
    full_img = generate_synthetic_iphone_screen(1179, 2556)
    full_img_alt = full_img.copy()
    cv2.rectangle(full_img_alt, (60, 160), (420, 230), (235, 240, 250), -1)

    t_cold0 = time.perf_counter()
    small_warm = resize_to_width(full_img, cfg.screen_width)
    warm_tree = builder.build(small_warm)
    cold_ms = round((time.perf_counter() - t_cold0) * 1000.0, 1)
    logger.record_stage("cold_start_ocr", cold_ms, elements=len(warm_tree.elements))
    logger.save_step_artifact(0, "synthetic_540.jpg", encode_jpeg(small_warm))
    logger.save_step_artifact(0, "tree.txt", warm_tree.listing())

    for _ in range(1, rounds + 1):
        t0 = time.perf_counter()
        small = resize_to_width(full_img, cfg.screen_width)
        _ = encode_jpeg(small, quality=80)
        logger.record_stage("resize_jpeg", (time.perf_counter() - t0) * 1000.0)

        tree = builder.build(small)
        logger.record_stage("uitree_ocr", tree.ocr_ms, elements=len(tree.elements))
        logger.record_stage("uitree_cv", tree.cv_ms)
        logger.record_stage("uitree_total", tree.total_ms)

        t_diff0 = time.perf_counter()
        _ = frames_changed(small, resize_to_width(full_img_alt, cfg.screen_width))
        logger.record_stage("frame_diff", (time.perf_counter() - t_diff0) * 1000.0)

    h264_bench = _bench_ffmpeg_h264()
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
    bgr = cv2.imread(args.image)
    if bgr is None:
        print(f"Error: cannot read image {args.image}", file=sys.stderr)
        return 1
    small = resize_to_width(bgr, cfg.screen_width)
    tree = UITreeBuilder().build(small)
    print(f"Built UITree in {tree.total_ms} ms (OCR {tree.ocr_ms} ms, CV {tree.cv_ms} ms), {len(tree.elements)} elements:")
    print(tree.listing())
    return 0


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
    payload = _build_hid_payload(args)
    if not args.mock and not args.direct:
        res = _daemon_request(cfg, "/api/hid", payload=payload, timeout=5.0)
        if res is not None:
            print(f"ok={res.get('ok')} rtt={res.get('rtt_ms', '-')}ms reply={res.get('reply') or res.get('error', '')} (via daemon)")
            return 0 if res.get("ok") else 1

    if args.cmd == "orient" and str(args.value).lower() == "auto":
        ctrl = HubController(cfg, mock=args.mock)
        try:
            res = ctrl.auto_orient_now()
            print(json.dumps(res, ensure_ascii=False))
            return 0 if res.get("ok") else 1
        finally:
            ctrl.close()

    hid = MockHID() if args.mock else SerialHID(port=cfg.serial_port, baud=cfg.serial_baud)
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


def _run_via_daemon(args: argparse.Namespace, cfg: Config) -> int | None:
    start = _daemon_request(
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
            st = _daemon_request(cfg, "/api/status", timeout=3.0)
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
        _daemon_request(cfg, "/api/stop", payload={}, timeout=3.0)
        return 130


def cmd_run(args: argparse.Namespace, cfg: Config) -> int:
    if not args.mock and not args.direct:
        rc = _run_via_daemon(args, cfg)
        if rc is not None:
            return rc

    hid = MockHID() if args.mock else SerialHID(port=cfg.serial_port, baud=cfg.serial_baud)
    screen = MockScreen(Path(args.mock_image) if args.mock_image else None) if args.mock else UxPlayScreen(cfg.airplay_name)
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

        logger = RunLogger(cfg.runs_dir, goal=args.goal)
        brain = OpenAIBrain(
            api_key=cfg.openai_api_key,
            base_url=cfg.openai_base_url,
            fast_model=cfg.fast_model,
            plan_model=cfg.plan_model,
        )
        jev = None
        if cfg.decisions_enabled and not args.no_jev:
            jev = LunaDecisionJev(
                api_key=cfg.openai_api_key,
                base_url=cfg.openai_base_url,
                model=cfg.decisions_model,
                confidence_threshold=cfg.decisions_threshold,
                done_threshold=cfg.decisions_done_threshold,
            )
        loop = AgentLoop(
            screen=screen,
            hid=hid,
            brain=brain,
            tree_builder=UITreeBuilder(),
            logger=logger,
            cfg=LoopConfig(
                max_steps=args.max_steps,
                screen_width=cfg.screen_width,
                safety_confirm=False if args.auto_confirm else cfg.safety_confirm,
                auto_orient=cfg.auto_orient,
                landscape_orient=cfg.landscape_orient,
            ),
            jev=jev,
        )
        summary = loop.run(args.goal)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        print(f"\nRun logs & screenshots: {logger.root}")
        return 0 if summary["status"] == "done" else 1
    finally:
        screen.close()
        hid.close()


def cmd_serve(args: argparse.Namespace, cfg: Config) -> int:
    host = args.host or cfg.web_host
    port = int(args.port or cfg.web_port)
    ctrl = HubController(cfg, mock=args.mock)
    try:
        server = create_server(ctrl, host=host, port=port)
    except ValueError as exc:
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
    p_cs.add_argument("--hangup", action="store_true", help="Also execute 3-stage Hang Up + fallback tap on device")
    p_hu = sub.add_parser("hangup", help="Execute 3-stage verified Hang Up + fallback tap on iPhone/iPad")
    p_hu.add_argument("--direct", action="store_true", help="Use local SerialHID directly instead of web daemon")
    p_ndg = sub.add_parser("nudge", help="Send a mid-call Whisper Nudge to the live AI voice session")
    p_ndg.add_argument("text")
    p_dtmf = sub.add_parser("dtmf", help="Send DTMF keypad tones into the active Bluetooth HFP call")
    p_dtmf.add_argument("digits")

    p_bench = sub.add_parser("bench", help="Run offline OCR/CV/H.264/resource benchmark and estimate minimum spec")
    p_bench.add_argument("--rounds", type=int, default=10, help="Number of benchmark iterations (default: 10)")

    p_tree = sub.add_parser("tree", help="Run UITree (OCR+CV) on an image file")
    p_tree.add_argument("image", help="Path to screenshot")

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

    p_or = sub.add_parser("orient", help="Set touch orientation (0=portrait, 1/3=landscape, 2=upside-down, or auto)")
    p_or.add_argument("value", help="0, 1, 2, 3, or auto")
    p_or.add_argument("--mock", action="store_true")
    p_or.add_argument("--direct", action="store_true")

    p_run = sub.add_parser("run", help="Run closed-loop iPhone/iPad AI agent task")
    p_run.add_argument("goal", help="Task description")
    p_run.add_argument("--mock", action="store_true", help="Use synthetic screen and MockHID")
    p_run.add_argument("--mock-image", default="", help="Optional screenshot path for --mock")
    p_run.add_argument("--max-steps", type=int, default=20)
    p_run.add_argument("--auto-confirm", action="store_true", help="Skip interactive confirmation on high-risk actions")
    p_run.add_argument("--no-jev", action="store_true", help="Disable gpt-6-luna Decisions API fast-path")
    p_run.add_argument("--direct", action="store_true", help="Run in-process instead of via running web daemon")

    p_srv = sub.add_parser("serve", help="Start the live Web Console + REST API server")
    p_srv.add_argument("--host", default="", help="Bind host (default from WEB_HOST or 127.0.0.1)")
    p_srv.add_argument("--port", type=int, default=0, help="Bind port (default from WEB_PORT or 8765)")
    p_srv.add_argument("--mock", action="store_true", help="Use MockScreen + MockHID")
    return p


def main(argv: list[str] | None = None) -> int:
    cfg = Config.load()
    args = build_parser().parse_args(argv)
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
    if args.cmd in {"tap", "swipe", "type", "key", "home", "back", "clear", "orient"}:
        return cmd_hid(args, cfg)
    if args.cmd == "run":
        return cmd_run(args, cfg)
    if args.cmd == "serve":
        return cmd_serve(args, cfg)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
