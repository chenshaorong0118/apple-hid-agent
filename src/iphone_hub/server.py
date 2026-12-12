from __future__ import annotations

import hmac
import json
import re
import secrets
import select
import socket
import threading
import time
from collections import deque
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

import cv2
import numpy as np

from .brain import OpenAIBrain
from .bt_audio import collect_audio_status, enable_bt_pairing, ensure_hfp_routing, inspect_pipewire_hfp
from .config import Config
from .decisions import LunaDecisionJev
from .hid import HIDBackend, MockHID, SerialHID
from .loop import AgentLoop, LoopConfig
from .screen import MockScreen, ScreenBackend, UxPlayScreen
from .telemetry import RunLogger
from .uitree import UITreeBuilder
from .voice import VoiceCallConfig, VoiceCallSession, perform_web_search

_PHONE_DIGITS_RE = re.compile(r"^[+\d][\d\s\-*#]{2,}$")
_HANGUP_LABELS = ("挂断", "结束通话", "hang up", "end call", "end")
_CALL_TIMER_RE = re.compile(r"\b(\d{2}:\d{2})\b")


def detect_call_timer_on_screen(bgr: np.ndarray, tree_builder: UITreeBuilder) -> str | None:
    """
    Fast (<35ms) detector for a live iOS/WeChat/FaceTime call timer (e.g. '00:00', '00:01')
    in the top-center strip (y: 5%..15%, x: 30%..70%, excluding the left status-bar clock).
    """
    if bgr is None or bgr.size == 0:
        return None
    h, w = bgr.shape[:2]
    crop = bgr[int(h * 0.05) : int(h * 0.15), int(w * 0.30) : int(w * 0.70)]
    if crop.size == 0:
        return None
    # Also confirm there is a red hang-up button on screen so we never false-trigger outside a call
    if find_red_hangup_button(bgr) is None:
        return None
    tree = tree_builder.build(crop)
    for elem in tree.elements:
        if elem.label:
            m = _CALL_TIMER_RE.search(elem.label)
            if m:
                return f"ui_timer:{m.group(1)}"
    return None


def find_red_hangup_button(bgr: np.ndarray) -> tuple[int, int] | None:
    """
    Locate the prominent crimson circular Hang Up button in the bottom third (y >= 65%)
    of an iOS Phone / WeChat / FaceTime / WhatsApp call screen.
    Returns normalized (x1000, y1000) centroid or None.
    """
    if bgr is None or bgr.size == 0:
        return None
    h, w = bgr.shape[:2]
    y0 = int(h * 0.65)
    roi = bgr[y0:, :]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    # Red wraps around H=0 and H=180 in OpenCV HSV
    m1 = cv2.inRange(hsv, np.array([0, 115, 115]), np.array([12, 255, 255]))
    m2 = cv2.inRange(hsv, np.array([168, 115, 115]), np.array([180, 255, 255]))
    mask = cv2.bitwise_or(m1, m2)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    min_area = max(180.0, (w * h) * 0.0025)
    best_score = 0.0
    best_spot: tuple[int, int] | None = None
    for c in contours:
        area = cv2.contourArea(c)
        if area < min_area:
            continue
        x, y, bw, bh = cv2.boundingRect(c)
        ratio = bw / float(max(1, bh))
        if not (0.60 <= ratio <= 1.65):
            continue
        # Prefer centered, large circular red buttons
        cx = x + bw / 2.0
        cy = y0 + y + bh / 2.0
        center_bonus = 1.0 - 0.35 * abs((cx / w) - 0.5)
        score = area * center_bonus
        if score > best_score:
            best_score = score
            best_spot = (int(round(cx / w * 1000.0)), int(round(cy / h * 1000.0)))
    return best_spot


def build_dial_goal(target: str, channel: str = "phone") -> str:
    target = target.strip()
    ch = channel.strip().lower()
    if ch == "phone":
        if _PHONE_DIGITS_RE.match(target):
            return (
                f"打开电话（Phone）App，切换到拨号键盘（Keypad），准确输入号码 {target} 并点击绿色呼叫按钮。"
                "看到屏幕进入正在呼叫或通话界面后立刻 done。"
            )
        return (
            f"打开电话（Phone）App，搜索或找到联系人“{target}”，点击发起普通语音电话呼叫。"
            "看到屏幕进入正在呼叫或通话界面后立刻 done。"
        )
    if ch == "wechat":
        return (
            f"打开微信（WeChat/Weixin），找到联系人“{target}”并进入聊天窗口，点击右下角加号后点击语音通话发起语音呼叫。"
            "看到屏幕进入正在呼叫或通话界面后立刻 done。"
        )
    if ch == "facetime":
        return (
            f"打开 FaceTime，找到或输入“{target}”，点击语音通话发起呼叫。"
            "看到屏幕进入正在呼叫或通话界面后立刻 done。"
        )
    return target


class HubController:
    """Thread-safe runtime controller backing the Web Console, AI Screen Agent, and BT HFP Voice Engine."""

    def __init__(
        self,
        cfg: Config,
        *,
        hid: HIDBackend | None = None,
        screen: ScreenBackend | None = None,
        mock: bool = False,
    ) -> None:
        self.cfg = cfg
        self.mock = mock
        self._hid: HIDBackend | None = hid
        self._hid_lock = threading.Lock()
        self._screen: ScreenBackend = (
            screen
            if screen is not None
            else (MockScreen() if mock else UxPlayScreen(cfg.airplay_name, auto_start=False))
        )
        self._tree_builder: UITreeBuilder | None = None
        self._tree_lock = threading.Lock()

        self._job_lock = threading.Lock()
        self._job_thread: threading.Thread | None = None
        self._stop_event: threading.Event | None = None
        self._job_state: dict[str, Any] = {
            "running": False,
            "run_id": None,
            "goal": None,
            "started_at": None,
            "status": "idle",
            "answer": "",
            "summary": None,
            "error": None,
        }
        self._events: deque[dict[str, Any]] = deque(maxlen=200)

        self._call_lock = threading.Lock()
        self._call: VoiceCallSession | None = None
        self._dial_run_id: str | None = None
        self._call_events: deque[dict[str, Any]] = deque(maxlen=200)

    def _get_hid(self) -> HIDBackend:
        with self._hid_lock:
            if self._hid is None:
                self._hid = MockHID() if self.mock else SerialHID(port=self.cfg.serial_port, baud=self.cfg.serial_baud)
            return self._hid

    def _get_tree_builder(self) -> UITreeBuilder:
        with self._tree_lock:
            if self._tree_builder is None:
                self._tree_builder = UITreeBuilder()
            return self._tree_builder

    def get_audio_status(self) -> dict[str, Any]:
        if self.mock:
            base: dict[str, Any] = {
                "bluetooth": {"controller": {"ok": True, "name": "mock", "powered": True, "hfp_hf_supported": True}, "devices": [], "connected_devices": []},
                "pipewire": {"ok": True, "virtual_sinks_ready": True, "hfp_call_active": False},
                "bt_audio_ready": True,
            }
        else:
            base = collect_audio_status()
        with self._call_lock:
            call_snap = self._call.snapshot() if self._call is not None else {"active": False, "state": "idle", "transcript": [], "searches": []}
            call_evs = list(self._call_events)[-40:]
        base["voice_config"] = {
            "model": self.cfg.voice_model,
            "voice": self.cfg.voice_name,
            "language": self.cfg.voice_language,
            "web_search": self.cfg.voice_web_search,
            "search_model": self.cfg.voice_search_model,
            "audio_mode": self.cfg.audio_mode,
        }
        base["call"] = call_snap
        base["call_events"] = call_evs
        return base

    def get_status(self) -> dict[str, Any]:
        screen_st = self._screen.status()
        hid_st: dict[str, Any]
        try:
            hid_st = self._get_hid().status_info()
        except Exception as exc:
            hid_st = {
                "ok": False,
                "port": self.cfg.serial_port or None,
                "ble_connected": False,
                "encrypted": False,
                "orient": None,
                "error": str(exc),
            }
        with self._job_lock:
            job = dict(self._job_state)
            events = list(self._events)[-40:]
        audio = self.get_audio_status()
        return {
            "screen": screen_st,
            "hid": hid_st,
            "ready": bool(screen_st.get("airplay_connected") and screen_st.get("has_frame") and hid_st.get("ble_connected")),
            "models": {
                "decisions_enabled": self.cfg.decisions_enabled,
                "decisions_model": self.cfg.decisions_model,
                "fast_model": self.cfg.fast_model,
                "plan_model": self.cfg.plan_model,
                "voice_model": self.cfg.voice_model,
                "voice_web_search": self.cfg.voice_web_search,
                "voice_search_model": self.cfg.voice_search_model,
                "api_configured": bool(self.cfg.openai_api_key),
            },
            "job": job,
            "events": events,
            "audio": audio,
        }

    def latest_jpeg(self) -> bytes | None:
        return self._screen.latest_jpeg()

    def auto_orient_now(self) -> dict[str, Any]:
        st = self._screen.status()
        w, h = st.get("width"), st.get("height")
        if not w or not h:
            return {"ok": False, "error": "No active AirPlay frame to detect orientation"}
        want_landscape = int(w) > int(h)
        target = (self.cfg.landscape_orient if self.cfg.landscape_orient in (1, 3) else 1) if want_landscape else 0
        res = self._get_hid().set_orient(target)
        return {
            "ok": res.ok,
            "orient": target,
            "width": w,
            "height": h,
            "rtt_ms": res.rtt_ms,
            "reply": res.reply,
        }

    def execute_hid(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = str(payload.get("action", "")).strip().lower()
        if action == "auto_orient":
            return self.auto_orient_now()
        hid = self._get_hid()
        if action == "status":
            return hid.status_info()
        if action == "tap":
            res = hid.tap(int(payload["x"]), int(payload["y"]), int(payload.get("hold_ms", 45)))
        elif action == "hold":
            res = hid.hold(int(payload["x"]), int(payload["y"]), int(payload.get("ms", 800)))
        elif action == "swipe":
            res = hid.swipe(
                int(payload["x1"]),
                int(payload["y1"]),
                int(payload["x2"]),
                int(payload["y2"]),
                int(payload.get("ms", 260)),
            )
        elif action == "pinch":
            res = hid.pinch(
                int(payload["cx"]),
                int(payload["cy"]),
                int(payload["r1"]),
                int(payload["r2"]),
                int(payload.get("ms", 360)),
            )
        elif action == "type":
            text = str(payload.get("text", ""))
            res = hid.type_text(text)
            if res.ok and payload.get("enter"):
                kres = hid.key("enter")
                return {
                    "ok": kres.ok,
                    "cmd": f"{res.cmd} + enter",
                    "reply": f"{res.reply} | {kres.reply}",
                    "rtt_ms": round(res.rtt_ms + kres.rtt_ms, 1),
                }
        elif action == "key":
            res = hid.key(str(payload["combo"]))
        elif action == "clear":
            res = hid.clear()
        elif action == "home":
            res = hid.home()
        elif action == "back":
            res = hid.back()
        elif action == "orient":
            res = hid.set_orient(int(payload["value"]))
        else:
            return {"ok": False, "error": f"Unknown HID action: {action}"}
        return {"ok": res.ok, "cmd": res.cmd, "reply": res.reply, "rtt_ms": res.rtt_ms}

    def start_run(
        self,
        goal: str,
        *,
        max_steps: int = 20,
        use_jev: bool = True,
        safety_confirm: bool | None = None,
        brain: Any | None = None,
        jev: Any | None = None,
        call_id: str | None = None,
    ) -> dict[str, Any]:
        goal = goal.strip()
        if not goal:
            return {"ok": False, "error": "Goal cannot be empty"}

        with self._job_lock:
            if self._job_state["running"]:
                return {"ok": False, "error": "An agent run is already in progress"}
            stop_event = threading.Event()
            self._stop_event = stop_event
            self._events.clear()
            logger = RunLogger(self.cfg.runs_dir, goal=goal)
            self._job_state = {
                "running": True,
                "run_id": logger.run_id,
                "call_id": call_id,
                "goal": goal,
                "started_at": time.time(),
                "status": "running",
                "answer": "",
                "summary": None,
                "error": None,
            }

        def _on_event(ev: dict[str, Any]) -> None:
            with self._job_lock:
                self._events.append(ev)

        def _worker() -> None:
            try:
                hid = self._get_hid()
                if not self.mock:
                    hid_info = hid.status_info()
                    if not hid_info.get("ble_connected"):
                        raise RuntimeError("ESP32-S3 未通过蓝牙连接到手机/iPad（请在设备蓝牙设置里连接 iHIDCore-Hub）")
                    scr_info = self._screen.status()
                    if not scr_info.get("airplay_connected"):
                        raise RuntimeError(f"AirPlay 未连接（请在控制中心开启屏幕镜像并选择 {self.cfg.airplay_name}）")

                use_brain = brain or OpenAIBrain(
                    api_key=self.cfg.openai_api_key,
                    base_url=self.cfg.openai_base_url,
                    fast_model=self.cfg.fast_model,
                    plan_model=self.cfg.plan_model,
                )
                use_jev_obj = jev
                if use_jev_obj is None and use_jev and self.cfg.decisions_enabled and self.cfg.openai_api_key:
                    use_jev_obj = LunaDecisionJev(
                        api_key=self.cfg.openai_api_key,
                        base_url=self.cfg.openai_base_url,
                        model=self.cfg.decisions_model,
                        confidence_threshold=self.cfg.decisions_threshold,
                        done_threshold=self.cfg.decisions_done_threshold,
                    )

                loop = AgentLoop(
                    screen=self._screen,
                    hid=hid,
                    brain=use_brain,
                    tree_builder=self._get_tree_builder(),
                    logger=logger,
                    cfg=LoopConfig(
                        max_steps=max(1, min(60, int(max_steps))),
                        screen_width=self.cfg.screen_width,
                        safety_confirm=self.cfg.safety_confirm if safety_confirm is None else bool(safety_confirm),
                        auto_orient=self.cfg.auto_orient,
                        landscape_orient=self.cfg.landscape_orient,
                    ),
                    jev=use_jev_obj,
                    stop_event=stop_event,
                    on_event=_on_event,
                )
                summary = loop.run(goal)
                with self._job_lock:
                    self._job_state["running"] = False
                    self._job_state["status"] = summary.get("status", "done")
                    self._job_state["answer"] = summary.get("answer", "")
                    self._job_state["summary"] = summary
            except Exception as exc:
                logger.log("error", error=str(exc))
                summary = logger.finalize(status="error", answer=str(exc))
                with self._job_lock:
                    self._events.append({"event": "error", "ts": round(time.time(), 3), "error": str(exc)})
                    self._job_state["running"] = False
                    self._job_state["status"] = "error"
                    self._job_state["error"] = str(exc)
                    self._job_state["summary"] = summary

        try:
            self._job_thread = threading.Thread(target=_worker, name=f"hub-run-{logger.run_id}", daemon=True)
            self._job_thread.start()
        except Exception as exc:
            with self._job_lock:
                self._job_state.update(running=False, status="error", error=str(exc))
            logger.monitor.stop()
            raise
        return {"ok": True, "run_id": logger.run_id}

    def stop_run(self, *, owner: tuple[str, str] | None = None) -> dict[str, Any]:
        with self._job_lock:
            if owner is not None and owner != (self._job_state.get("call_id"), self._job_state["run_id"]):
                return {"ok": False, "message": "Dial run no longer current"}
            if not self._job_state["running"] or self._stop_event is None:
                return {"ok": False, "message": "No active run"}
            self._stop_event.set()
            self._events.append({"event": "stop_requested", "ts": round(time.time(), 3)})
            return {"ok": True, "message": "Stop signal sent"}

    def start_call(
        self,
        *,
        brief: str,
        target: str = "",
        channel: str = "phone",
        audio_mode: str | None = None,
        voice: str | None = None,
        web_search: bool | None = None,
        wait_for_answer: bool = True,
        ai_speak_first: bool = True,
        auto_dial: bool = True,
    ) -> dict[str, Any]:
        brief = brief.strip()
        if not brief:
            return {"ok": False, "error": "请填写通话任务说明 (brief)"}
        if not self.cfg.openai_api_key and not self.mock:
            return {"ok": False, "error": "OPENAI_API_KEY 未配置"}

        with self._call_lock:
            if self._call is not None and self._call.snapshot().get("active"):
                return {"ok": False, "error": "已有正在进行的 AI 语音通话，请先结束当前通话"}
            self._call_events.clear()
            vcfg = VoiceCallConfig(
                brief=brief,
                api_key=self.cfg.openai_api_key,
                base_url=self.cfg.openai_base_url,
                model=self.cfg.voice_model,
                voice=(voice or self.cfg.voice_name),
                language=self.cfg.voice_language,
                web_search_enabled=self.cfg.voice_web_search if web_search is None else bool(web_search),
                search_model=self.cfg.voice_search_model,
                audio_mode=(audio_mode or self.cfg.audio_mode),
                wait_for_answer=bool(wait_for_answer),
                ai_speak_first=bool(ai_speak_first),
                target=target.strip(),
                runs_dir=self.cfg.runs_dir,
            )

            def _on_call_ev(ev: dict[str, Any]) -> None:
                with self._call_lock:
                    self._call_events.append(ev)

            def _on_ai_end(_summary: str) -> None:
                if not self.mock and vcfg.audio_mode == "bluetooth":
                    res = self.hangup_call_on_device(force=False)
                    with self._call_lock:
                        self._call_events.append({"event": "auto_hangup", "ts": round(time.time(), 3), **res})

            def _check_ui_answered() -> str | None:
                if self.mock:
                    return None
                raw = self._screen.latest_jpeg()
                if not raw:
                    return None
                arr = np.frombuffer(raw, dtype=np.uint8)
                bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
                if bgr is None:
                    return None
                return detect_call_timer_on_screen(bgr, self._get_tree_builder())

            session = VoiceCallSession(
                vcfg,
                on_event=_on_call_ev,
                on_end_call=_on_ai_end,
                check_ui_answered=_check_ui_answered if not self.mock else None,
            )
            self._call = session
            self._dial_run_id = None
            dial_result = None
            try:
                if not self.mock:
                    session.start()
                else:
                    session.state = "armed" if wait_for_answer else "live"
                    session.gate_state = session.state

                if auto_dial and target.strip() and channel.strip().lower() != "manual":
                    dial_result = self.start_run(
                        build_dial_goal(target, channel=channel), max_steps=15, use_jev=True,
                        safety_confirm=False, call_id=session.call_id,
                    )
                    if not dial_result.get("ok"):
                        raise RuntimeError(dial_result.get("error") or "Dial run failed")
                    self._dial_run_id = dial_result["run_id"]
            except Exception as exc:
                session.stop(reason="start_failed")
                self._call = None
                return {"ok": False, "error": str(exc)}

        return {
            "ok": True,
            "call_id": session.call_id,
            "audio_mode": vcfg.audio_mode,
            "voice_model": vcfg.model,
            "web_search": vcfg.web_search_enabled,
            "dial": dial_result,
        }

    def stop_call(self, reason: str = "stopped_by_user", *, hangup_device: bool = False) -> dict[str, Any]:
        with self._call_lock:
            call_id = self._call.call_id if self._call is not None else None
            if self._call is not None:
                if self._dial_run_id is not None:
                    self.stop_run(owner=(self._call.call_id, self._dial_run_id))
                    self._dial_run_id = None
                self._call.stop(reason=reason)
                if self.mock:
                    self._call.state = "ended"
        hangup_res = self.hangup_call_on_device(force=True) if hangup_device else None
        if call_id is None and hangup_res is None:
            return {"ok": False, "message": "No active call"}
        return {"ok": True, "call_id": call_id, "hangup": hangup_res}

    def hangup_call_on_device(self, *, force: bool = True) -> dict[str, Any]:
        """
        3-stage verified Hang-Up with visual & coordinate fallback taps (补点):
          Stage 1: OpenCV red circular Hang Up button centroid in bottom third (works on Phone/WeChat/FaceTime)
          Stage 2: OCR label ("挂断" / "Hang Up" / "End Call") fallback tap above label
          Stage 3: Canonical bottom-center (500, 840) fallback tap
        Each stage re-checks PipeWire HFP SCO state to confirm the call actually ended.
        """
        def _still_in_call() -> bool | None:
            if self.mock:
                return False
            pw = inspect_pipewire_hfp()
            return pw.get("hfp_call_active") if pw.get("pipewire_ok") else None

        if not self.mock and not force:
            active = _still_in_call()
            if active is None:
                return {"ok": False, "error": "PipeWire call state unknown", "attempts": []}
            if active is False:
                return {"ok": True, "already_ended": True, "attempts": []}

        attempts: list[dict[str, Any]] = []
        try:
            hid = self._get_hid()
        except Exception as exc:
            return {"ok": False, "error": f"HID unavailable for hangup tap: {exc}", "attempts": attempts}

        def _wait_hangup(max_s: float = 1.4) -> bool | None:
            if self.mock:
                return True
            deadline = time.perf_counter() + max_s
            while time.perf_counter() < deadline:
                if _still_in_call() is False:
                    return True
                time.sleep(0.20)
            active = _still_in_call()
            return None if active is None else not active

        def _verify(stage: str) -> dict[str, Any]:
            ended = _wait_hangup()
            result = {"ok": ended is True, "hung_up": ended, "stage": stage, "attempts": attempts}
            if ended is None:
                result["error"] = "PipeWire call state unknown"
            return result

        frame = None
        try:
            frame = self._screen.grab(target_width=self.cfg.screen_width)
        except Exception:
            frame = None

        # Stage 1: Visual crimson circular button detection (<3ms)
        if frame is not None:
            red_spot = find_red_hangup_button(frame.bgr)
            if red_spot is not None:
                res = hid.tap(red_spot[0], red_spot[1])
                attempts.append({"stage": "red_button", "spot": red_spot, "ok": res.ok, "reply": res.reply})
                result = _verify("red_button")
                if result["hung_up"] is not False:
                    return result

        # Stage 2: OCR label fallback ("挂断" / "Hang Up" / "End Call")
        if frame is not None:
            try:
                tree = self._get_tree_builder().build(frame.bgr)
                for lbl in _HANGUP_LABELS:
                    status, pairs = tree.find_text_elements(lbl)
                    hits = [(e, s) for e, s in pairs if e.cy >= 650] if status != "none" else []
                    if hits:
                        elem, _ = hits[0]
                        tx, ty = elem.cx, max(660, elem.cy - 55)
                        res = hid.tap(tx, ty)
                        attempts.append({"stage": f"ocr:{lbl}", "spot": (tx, ty), "ok": res.ok, "reply": res.reply})
                        result = _verify(f"ocr:{lbl}")
                        if result["hung_up"] is not False:
                            return result
                        break
            except Exception as exc:
                attempts.append({"stage": "ocr_error", "error": str(exc)})

        # Stage 3: Canonical bottom-center fallback tap (二次补点)
        res = hid.tap(500, 840)
        attempts.append({"stage": "fallback_center_500_840", "spot": (500, 840), "ok": res.ok, "reply": res.reply})
        return _verify("fallback_center_500_840")

    def open_call_gate(self) -> dict[str, Any]:
        with self._call_lock:
            if self._call is None:
                return {"ok": False, "error": "No active call"}
            ok = self._call.open_gate_now("manual")
            return {"ok": ok, "call_id": self._call.call_id}

    def nudge_call(self, text: str) -> dict[str, Any]:
        with self._call_lock:
            if self._call is None:
                return {"ok": False, "error": "No active call"}
            ok = self._call.nudge(text)
            return {"ok": ok, "call_id": self._call.call_id}

    def dtmf_call(self, digits: str) -> dict[str, Any]:
        with self._call_lock:
            if self._call is None:
                return {"ok": False, "error": "No active call"}
            ok = self._call.send_dtmf(digits)
            return {"ok": ok, "call_id": self._call.call_id, "digits": digits}

    def test_web_search(self, query: str) -> dict[str, Any]:
        query = query.strip()
        if not query:
            return {"ok": False, "error": "Query cannot be empty"}
        if self.mock:
            return {"ok": True, "query": query, "answer": f"[mock] search result for {query}", "ms": 5.0, "model": self.cfg.voice_search_model}
        return perform_web_search(
            query,
            api_key=self.cfg.openai_api_key,
            base_url=self.cfg.openai_base_url,
            model=self.cfg.voice_search_model,
        )

    def list_runs(self, limit: int = 12) -> list[dict[str, Any]]:
        root = self.cfg.runs_dir
        if not root.exists():
            return []
        items: list[dict[str, Any]] = []
        dirs = sorted(
            (p for p in root.iterdir() if p.is_dir()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for d in dirs:
            sp = d / "summary.json"
            if sp.exists():
                try:
                    data = json.loads(sp.read_text(encoding="utf-8"))
                    items.append(
                        {
                            "kind": "agent",
                            "run_id": data.get("run_id", d.name),
                            "goal": data.get("goal", ""),
                            "status": data.get("status", ""),
                            "answer": data.get("answer", ""),
                            "duration_s": data.get("elapsed_s", data.get("duration_s")),
                            "rounds": data.get("counters", {}).get("rounds"),
                            "actions": data.get("counters", {}).get("actions"),
                            "jev_hits": data.get("counters", {}).get("jev_hits", 0),
                            "tokens": data.get("tokens", {}),
                        }
                    )
                except Exception:
                    continue
            else:
                cp = d / "call_summary.json"
                if cp.exists():
                    try:
                        cdata = json.loads(cp.read_text(encoding="utf-8"))
                        items.append(
                            {
                                "kind": "call",
                                "run_id": cdata.get("call_id", d.name),
                                "goal": f"📞 {cdata.get('target') or '通话'} — {cdata.get('brief', '')}",
                                "status": cdata.get("state", ""),
                                "answer": cdata.get("summary") or cdata.get("end_reason", ""),
                                "duration_s": round((cdata.get("ended_at") or time.time()) - (cdata.get("started_at") or time.time()), 1),
                                "rounds": len(cdata.get("transcript") or []),
                                "actions": len(cdata.get("searches") or []),
                                "jev_hits": 0,
                                "tokens": {},
                            }
                        )
                    except Exception:
                        continue
            if len(items) >= limit:
                break
        return items

    def close(self) -> None:
        self.stop_run()
        self.stop_call("server_shutdown")
        self._screen.close()
        with self._hid_lock:
            if self._hid is not None:
                self._hid.close()
                self._hid = None


WEB_UI_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>iPhone Hub — Zero-App Hardware AI &amp; BT Voice Console</title>
<style>
  :root {
    --bg: #0b0f17; --card: #131a26; --border: #233044; --text: #e6edf7;
    --muted: #8ea0b8; --accent: #3b82f6; --ok: #22c55e; --warn: #f59e0b; --err: #ef4444;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: var(--bg); color: var(--text); }
  header { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; padding: 12px 18px; border-bottom: 1px solid var(--border); background: #0f1521; }
  header h1 { margin: 0; font-size: 16px; font-weight: 600; letter-spacing: 0.2px; }
  .badges { display: flex; flex-wrap: wrap; gap: 8px; font-size: 12px; }
  .badge { padding: 4px 10px; border-radius: 999px; background: #1a2436; border: 1px solid var(--border); color: var(--muted); }
  .badge.ok { color: #86efac; border-color: #166534; background: #052e16; }
  .badge.err { color: #fca5a5; border-color: #7f1d1d; background: #3b0a0a; }
  .badge.info { color: #93c5fd; border-color: #1e3a8a; background: #0c1f4a; }
  .badge.warn { color: #fde68a; border-color: #92400e; background: #451a03; }
  main { display: grid; grid-template-columns: minmax(320px, 1.05fr) minmax(380px, 1.15fr); gap: 16px; padding: 16px; max-width: 1600px; margin: 0 auto; }
  @media (max-width: 1020px) { main { grid-template-columns: 1fr; } }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 14px; display: flex; flex-direction: column; gap: 11px; }
  .card h2 { margin: 0; font-size: 13px; text-transform: uppercase; letter-spacing: 0.5px; color: var(--muted); display: flex; justify-content: space-between; align-items: center; gap: 8px; }
  .stage-wrap { position: relative; background: #05080d; border-radius: 10px; border: 1px solid var(--border); overflow: hidden; display: flex; align-items: center; justify-content: center; min-height: 420px; max-height: 76vh; user-select: none; }
  #screen { max-width: 100%; max-height: 75vh; display: block; cursor: crosshair; touch-action: none; }
  .offline-msg { padding: 28px; text-align: center; color: var(--muted); font-size: 14px; line-height: 1.7; display: none; }
  .ripple { position: absolute; width: 22px; height: 22px; margin: -11px 0 0 -11px; border: 2px solid #60a5fa; border-radius: 50%; pointer-events: none; animation: pop 0.45s ease-out forwards; }
  @keyframes pop { from { transform: scale(0.4); opacity: 1; } to { transform: scale(1.9); opacity: 0; } }
  .row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  input[type="text"], textarea, input[type="number"], select {
    background: #0d131f; border: 1px solid var(--border); color: var(--text); border-radius: 8px; padding: 7px 10px; font-size: 13px; font-family: inherit;
  }
  textarea { width: 100%; min-height: 58px; resize: vertical; }
  button {
    background: #1d293d; color: var(--text); border: 1px solid var(--border); border-radius: 8px; padding: 7px 11px;
    font-size: 12px; font-weight: 500; cursor: pointer; transition: background 0.15s;
  }
  button:hover { background: #263650; }
  button.primary { background: var(--accent); border-color: #2563eb; color: #fff; }
  button.primary:hover { background: #2563eb; }
  button.ok-btn { background: #15803d; border-color: #16a34a; color: #fff; }
  button.ok-btn:hover { background: #16a34a; }
  button.danger { background: #7f1d1d; border-color: #b91c1c; color: #fee2e2; }
  button:disabled { opacity: 0.45; cursor: not-allowed; }
  .log-box { background: #090e16; border: 1px solid var(--border); border-radius: 8px; padding: 10px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; line-height: 1.55; height: 185px; overflow-y: auto; white-space: pre-wrap; }
  .runs-list { display: flex; flex-direction: column; gap: 6px; max-height: 150px; overflow-y: auto; }
  .run-item { padding: 7px 10px; background: #0d131f; border: 1px solid var(--border); border-radius: 8px; font-size: 12px; display: flex; justify-content: space-between; gap: 10px; }
  .run-goal { color: var(--text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 65%; }
  .muted { color: var(--muted); font-size: 12px; }
  label.chk { display: inline-flex; align-items: center; gap: 5px; font-size: 12px; color: var(--muted); }
</style>
</head>
<body>
<header>
  <h1>iPhone Hub · 零 App 硬件控屏 + 传统蓝牙 HFP AI 电话</h1>
  <div class="badges">
    <span id="b-airplay" class="badge">AirPlay: 检查中…</span>
    <span id="b-ble" class="badge">BLE HID: 检查中…</span>
    <span id="b-bt" class="badge">BT HFP: 检查中…</span>
    <span id="b-model" class="badge info">Models: …</span>
  </div>
</header>

<main>
  <section class="card">
    <h2>
      <span>实时屏幕（点击 = Tap · 拖拽 = Swipe · 长按 = Hold）</span>
      <span id="coord-hud" class="muted">x: — y: —</span>
    </h2>
    <div class="stage-wrap" id="stage">
      <img id="screen" src="/api/stream.mjpg" alt="Live iOS Screen" draggable="false" />
      <div id="offline" class="offline-msg">
        当前未收到 AirPlay 画面。<br>
        请在 iPhone / iPad 控制中心打开 <b>屏幕镜像</b> 并选择 <b id="ap-name">iPhoneHub</b>。<br>
        控制蓝牙请连接 <b>iHIDCore-Hub</b>；通话音频透传请在手机蓝牙连接 <b id="bt-name">your-linux-host</b>。
      </div>
    </div>
    <div class="row">
      <button onclick="hidAct({action:'home'})">Home</button>
      <button onclick="hidAct({action:'back'})">Back</button>
      <button onclick="hidAct({action:'key', combo:'cmd+space'})">Spotlight</button>
      <button onclick="hidAct({action:'key', combo:'enter'})">Enter</button>
      <button onclick="hidAct({action:'key', combo:'backspace'})">⌫</button>
      <button onclick="hidAct({action:'clear'})">清空</button>
      <button onclick="hidAct({action:'auto_orient'})">自动旋转</button>
      <button onclick="hidAct({action:'orient', value:0})">竖屏 0</button>
      <button onclick="hidAct({action:'orient', value:1})">横屏 1</button>
    </div>
    <div class="row">
      <input id="type-input" type="text" style="flex:1" placeholder="直接输入中文 / 日文 / Emoji（经 HID 0x10 绕过输入法直出）" onkeydown="if(event.key==='Enter'){sendText(false);}" />
      <button class="primary" onclick="sendText(false)">发送</button>
      <button onclick="sendText(true)">+Enter</button>
    </div>
  </section>

  <section style="display:flex; flex-direction:column; gap:14px;">
    <div class="card">
      <h2>
        <span>📞 AI 拨打电话 · 传统蓝牙 HFP 透传 + 实时联网搜索</span>
        <span id="call-badge" class="badge">idle</span>
      </h2>
      <div class="row">
        <button onclick="enableBtPair()">📡 开启蓝牙配对 (3分钟)</button>
        <button onclick="routeBtNow()">🔀 刷新 HFP 音频路由</button>
        <button onclick="testWebSearch()">🌐 测试联网搜索</button>
        <span id="bt-detail" class="muted"></span>
      </div>
      <div class="row">
        <input id="call-target" type="text" style="flex:1; min-width:140px" placeholder="号码或联系人（如 10086 / 张三）" />
        <select id="call-channel">
          <option value="phone">电话自动拨号</option>
          <option value="wechat">微信语音</option>
          <option value="facetime">FaceTime 语音</option>
          <option value="manual">仅接管通话音频(不操作屏幕)</option>
        </select>
        <select id="call-audio-mode">
          <option value="bluetooth">传统蓝牙 HFP 透传</option>
          <option value="local">本机麦/扬声器测试</option>
          <option value="usb">USB 音频 (ESP32 UAC)</option>
        </select>
      </div>
      <textarea id="call-brief" placeholder="给 AI 的通话任务（例如：打给餐厅订今晚7点两人的位置；如果对方问到天气或地址，直接联网搜索回答，订好后礼貌告别）"></textarea>
      <div class="row" style="justify-content:space-between;">
        <div class="row">
          <label class="chk"><input type="checkbox" id="call-search" checked /> 联网搜索 (web_search)</label>
          <label class="chk"><input type="checkbox" id="call-wait" checked /> 等对方接听再开口</label>
          <select id="call-voice" title="音色">
            <option value="marin">音色: marin</option>
            <option value="cedar">音色: cedar</option>
            <option value="coral">音色: coral</option>
            <option value="sage">音色: sage</option>
            <option value="alloy">音色: alloy</option>
            <option value="shimmer">音色: shimmer</option>
          </select>
        </div>
        <div class="row">
          <button id="btn-call-start" class="ok-btn" onclick="startCall()">📞 AI 拨打并接管</button>
          <button id="btn-call-gate" onclick="openCallGate()" disabled>🎙 立即开口</button>
          <button id="btn-call-stop" class="danger" onclick="stopCall(false)" disabled>■ 停止 AI</button>
          <button class="danger" onclick="hangupDevice()">📵 挂断并补点</button>
        </div>
      </div>
      <div class="row">
        <input id="nudge-input" type="text" style="flex:1" placeholder="通话中耳语指令（如：改约明天中午 / 问一下能否停车）" onkeydown="if(event.key==='Enter'){sendNudge();}" />
        <button onclick="sendNudge()">发耳语</button>
        <input id="dtmf-input" type="text" style="width:76px" placeholder="DTMF 0#" onkeydown="if(event.key==='Enter'){sendDtmf();}" />
        <button onclick="sendDtmf()">按键音</button>
      </div>
      <div id="call-log" class="log-box">待机。先点“开启蓝牙配对”在手机蓝牙连接 Linux 宿主机，再输入号码与通话任务即可由电脑一键拨打并 AI 接管通话（支持实时联网搜索）。</div>
    </div>

    <div class="card">
      <h2>
        <span>🧠 AI 屏幕操控 Agent</span>
        <span id="job-badge" class="badge">idle</span>
      </h2>
      <textarea id="goal-input" placeholder="输入自然语言任务，例如：打开备忘录新建一条记录写上你好世界；或打开设置查看关于本机"></textarea>
      <div class="row" style="justify-content:space-between;">
        <div class="row">
          <label class="chk"><input type="checkbox" id="use-jev" checked /> Cloud Jev (Decisions API)</label>
          <label class="chk"><input type="checkbox" id="safe-chk" /> 拦截高风险点击</label>
          <label class="chk">步数 <input type="number" id="max-steps" value="20" min="1" max="50" style="width:56px; padding:4px 6px;" /></label>
        </div>
        <div class="row">
          <button id="btn-run" class="primary" onclick="startRun()">▶ 开始执行</button>
          <button id="btn-stop" class="danger" onclick="stopRun()" disabled>■ 停止</button>
        </div>
      </div>
      <div id="log-box" class="log-box">就绪。直接点屏幕手动操作，或在上方输入任务让 AI 接管。</div>
    </div>

    <div class="card">
      <h2>
        <span>最近任务与通话记录</span>
        <button onclick="loadRuns()" style="padding:3px 8px; font-size:11px;">刷新</button>
      </h2>
      <div id="runs-list" class="runs-list"></div>
    </div>
  </section>
</main>

<script>
if (new URLSearchParams(location.search).has('token')) history.replaceState(null, '', location.pathname);
const img = document.getElementById('screen');
const stage = document.getElementById('stage');
const offline = document.getElementById('offline');
const hud = document.getElementById('coord-hud');
const logBox = document.getElementById('log-box');
const callLog = document.getElementById('call-log');
let downInfo = null;

function normCoord(ev) {
  const r = img.getBoundingClientRect();
  const x = Math.max(0, Math.min(1000, Math.round(((ev.clientX - r.left) / r.width) * 1000)));
  const y = Math.max(0, Math.min(1000, Math.round(((ev.clientY - r.top) / r.height) * 1000)));
  return { x, y, px: ev.clientX - stage.getBoundingClientRect().left, py: ev.clientY - stage.getBoundingClientRect().top };
}

function showRipple(px, py) {
  const el = document.createElement('div');
  el.className = 'ripple';
  el.style.left = px + 'px';
  el.style.top = py + 'px';
  stage.appendChild(el);
  setTimeout(() => el.remove(), 480);
}

img.addEventListener('pointermove', (ev) => {
  if (!img.naturalWidth) return;
  const c = normCoord(ev);
  hud.textContent = `x: ${c.x}  y: ${c.y}`;
});

img.addEventListener('pointerdown', (ev) => {
  if (ev.button !== 0 || !img.naturalWidth) return;
  img.setPointerCapture(ev.pointerId);
  downInfo = { ...normCoord(ev), t: performance.now() };
});

img.addEventListener('pointerup', async (ev) => {
  if (!downInfo) return;
  const up = normCoord(ev);
  const dt = performance.now() - downInfo.t;
  const dist = Math.hypot(up.x - downInfo.x, up.y - downInfo.y);
  const start = downInfo;
  downInfo = null;
  showRipple(up.px, up.py);
  if (dist > 35) {
    await hidAct({ action: 'swipe', x1: start.x, y1: start.y, x2: up.x, y2: up.y, ms: Math.min(600, Math.max(180, Math.round(dt))) });
  } else if (dt >= 520) {
    await hidAct({ action: 'hold', x: start.x, y: start.y, ms: Math.min(2000, Math.round(dt)) });
  } else {
    await hidAct({ action: 'tap', x: start.x, y: start.y });
  }
});

async function hidAct(payload) {
  try {
    const r = await fetch('/api/hid', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(payload) });
    const d = await r.json();
    appendLog(logBox, `[HID] ${d.cmd || payload.action} -> ${d.ok ? 'OK' : 'ERR'} (${d.rtt_ms ?? '-'} ms) ${d.reply || d.error || ''}`);
    pollStatus();
  } catch (e) { appendLog(logBox, `[HID] Error: ${e}`); }
}

async function sendText(enter) {
  const inp = document.getElementById('type-input');
  const text = inp.value;
  if (!text) return;
  inp.value = '';
  await hidAct({ action: 'type', text, enter });
}

async function enableBtPair() {
  const r = await fetch('/api/audio/bt-pair', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({timeout_s: 180}) });
  const d = await r.json();
  appendLog(callLog, `[BT] 配对模式: ${d.ok ? '已开启 180 秒，请在手机蓝牙里连接 ' + (d.controller?.name || 'Linux 宿主机') : '失败 ' + JSON.stringify(d)}`);
  pollStatus();
}

async function routeBtNow() {
  const r = await fetch('/api/audio/bt-route', { method: 'POST', headers: {'Content-Type':'application/json'}, body: '{}' });
  const d = await r.json();
  appendLog(callLog, `[HFP] 路由检查: ok=${d.ok} hfp_active=${d.hfp_call_active} actions=${(d.actions||[]).join(', ') || 'none'}`);
  pollStatus();
}

async function testWebSearch() {
  const q = prompt('输入一个联网搜索测试问题：', '今天北京天气怎么样？');
  if (!q) return;
  appendLog(callLog, `[🔍 搜索中] ${q} ...`);
  const r = await fetch('/api/audio/search-test', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({query: q}) });
  const d = await r.json();
  appendLog(callLog, `[🔍 ${d.ms ?? '-'}ms] ${d.answer || d.error}`);
}

async function startCall() {
  const brief = document.getElementById('call-brief').value.trim();
  const target = document.getElementById('call-target').value.trim();
  const channel = document.getElementById('call-channel').value;
  const audio_mode = document.getElementById('call-audio-mode').value;
  const voice = document.getElementById('call-voice').value;
  const web_search = document.getElementById('call-search').checked;
  const wait_for_answer = document.getElementById('call-wait').checked;
  if (!brief) { alert('请先填写通话任务说明'); return; }
  const r = await fetch('/api/call/start', {
    method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify({ target, brief, channel, audio_mode, voice, web_search, wait_for_answer, auto_dial: channel !== 'manual' }),
  });
  const d = await r.json();
  if (!d.ok) {
    appendLog(callLog, `[CALL] 启动失败: ${d.error}`);
  } else {
    callLog.textContent = `[CALL] 已启动 ${d.call_id} (${d.voice_model}, search=${d.web_search}, audio=${d.audio_mode})\\n`;
    if (d.dial && !d.dial.ok) appendLog(callLog, `[DIAL] 屏幕拨号提示: ${d.dial.error}`);
  }
  pollStatus();
}

async function stopCall(hangup) {
  await fetch('/api/call/stop', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({hangup_device: !!hangup}) });
  pollStatus();
}

async function hangupDevice() {
  const r = await fetch('/api/call/hangup', { method: 'POST', headers: {'Content-Type':'application/json'}, body: '{}' });
  const d = await r.json();
  appendLog(callLog, `[HANGUP] ok=${d.ok} stage=${d.stage || '-'} attempts=${(d.attempts||[]).length} ${d.error || ''}`);
  pollStatus();
}

async function openCallGate() {
  await fetch('/api/call/open-gate', { method: 'POST', headers: {'Content-Type':'application/json'}, body: '{}' });
  pollStatus();
}

async function sendNudge() {
  const inp = document.getElementById('nudge-input');
  const text = inp.value.trim();
  if (!text) return;
  inp.value = '';
  await fetch('/api/call/nudge', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({text}) });
  pollStatus();
}

async function sendDtmf() {
  const inp = document.getElementById('dtmf-input');
  const digits = inp.value.trim();
  if (!digits) return;
  inp.value = '';
  await fetch('/api/call/dtmf', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({digits}) });
  pollStatus();
}

async function startRun() {
  const goal = document.getElementById('goal-input').value.trim();
  if (!goal) return;
  const payload = {
    goal,
    use_jev: document.getElementById('use-jev').checked,
    safety_confirm: document.getElementById('safe-chk').checked,
    max_steps: parseInt(document.getElementById('max-steps').value || '20', 10),
  };
  const r = await fetch('/api/run', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(payload) });
  const d = await r.json();
  if (!d.ok) appendLog(logBox, `[RUN] 无法启动: ${d.error}`);
  else logBox.textContent = `[RUN] 已启动 ${d.run_id}: ${goal}\\n`;
  pollStatus();
}

async function stopRun() {
  await fetch('/api/stop', { method: 'POST', headers: {'Content-Type':'application/json'}, body: '{}' });
  pollStatus();
}

function appendLog(box, line) {
  box.textContent += (box.textContent ? '\\n' : '') + line;
  box.scrollTop = box.scrollHeight;
}

function formatEvent(ev) {
  if (ev.event === 'start') return `▶ [${ev.run_id}] ${ev.goal}`;
  if (ev.event === 'auto_orient') return `↻ 自动旋转对齐: ${ev.frame_w}x${ev.frame_h} -> orient=${ev.orient}`;
  if (ev.event === 'jev') return `⚡ Step ${ev.step} Jev(${ev.ms}ms): ${ev.choice} conf=${ev.confidence} goal=${ev.goal_prob} ${ev.accepted ? '✓命中' : '↗升级Planner'}`;
  if (ev.event === 'decision') return `🧠 Step ${ev.step} [${ev.model} ${ev.ms}ms]: ${(ev.actions||[]).join(' ; ')} — ${ev.think||''}`;
  if (ev.event === 'action') return `   ↳ ${ev.desc} (${ev.ok ? 'ok' : 'err'})`;
  if (ev.event === 'settled') return `   ↳ 画面${ev.changed ? '已变化' : '无变化'} (mad=${ev.mad})`;
  if (ev.event === 'guard') return `🛡 Step ${ev.step} ${ev.kind}: 拦截重复动作 ${ev.action}`;
  if (ev.event === 'finished') return `■ 结束 [${ev.status}]: ${ev.answer || ''}`;
  if (ev.event === 'error') return `❌ 错误: ${ev.error}`;
  return JSON.stringify(ev);
}

function formatTranscript(item) {
  if (item.role === 'caller') return `👤 对方: ${item.text}`;
  if (item.role === 'ai') return `🤖 AI: ${item.text}`;
  if (item.role === 'search') return `🌐 联网搜索 (${item.ms ?? '-'}ms): ${item.text}`;
  if (item.role === 'nudge') return `🎯 耳语指令: ${item.text}`;
  if (item.role === 'dtmf') return `🔢 ${item.text}`;
  return `${item.role}: ${item.text}`;
}

let lastEventCount = 0;
let lastCallLineCount = 0;
async function pollStatus() {
  try {
    const r = await fetch('/api/status');
    const d = await r.json();
    const ap = d.screen || {};
    const hid = d.hid || {};
    const audio = d.audio || {};
    const bt = (audio.bluetooth || {}).controller || {};
    const btDevs = (audio.bluetooth || {}).connected_devices || [];
    const pw = audio.pipewire || {};

    document.getElementById('ap-name').textContent = ap.airplay_name || 'iPhoneHub';
    document.getElementById('bt-name').textContent = bt.name || 'your-linux-host';

    const bAp = document.getElementById('b-airplay');
    if (ap.airplay_connected && ap.has_frame) {
      bAp.className = 'badge ok';
      bAp.textContent = `AirPlay: ${ap.width}×${ap.height} (${ap.orientation})`;
      img.style.display = 'block';
      offline.style.display = 'none';
    } else {
      bAp.className = 'badge err';
      bAp.textContent = ap.uxplay_running ? 'AirPlay: 等待投屏' : 'AirPlay: 离线';
      img.style.display = 'none';
      offline.style.display = 'block';
    }

    const bBle = document.getElementById('b-ble');
    if (hid.ok && hid.ble_connected) {
      bBle.className = 'badge ok';
      bBle.textContent = `BLE HID: 已连 · orient=${hid.orient}`;
    } else {
      bBle.className = 'badge err';
      bBle.textContent = hid.ok ? 'BLE HID: 未连手机' : 'ESP32: 串口未就绪';
    }

    const bBt = document.getElementById('b-bt');
    if (pw.hfp_call_active) {
      bBt.className = 'badge ok';
      bBt.textContent = `BT HFP: 通话透传中 (${btDevs.map(x=>x.name).join(',') || 'SCO'})`;
    } else if (btDevs.length && pw.virtual_sinks_ready) {
      bBt.className = 'badge ok';
      bBt.textContent = `BT HFP: 已连 ${btDevs[0].name}`;
    } else if (audio.bt_audio_ready) {
      bBt.className = 'badge warn';
      bBt.textContent = bt.discoverable ? `BT HFP: 可发现配对中 (${bt.name})` : `BT HFP: 就绪·待手机连接`;
    } else {
      bBt.className = 'badge err';
      bBt.textContent = 'BT HFP: PipeWire 未就绪';
    }
    document.getElementById('bt-detail').textContent = `PipeWire虚拟汇:${pw.virtual_sinks_ready ? 'OK' : 'MISS'} · 已连:${btDevs.map(x=>x.name).join(',') || '无'}`;

    const m = d.models || {};
    document.getElementById('b-model').textContent = `${m.decisions_model} Jev + ${m.plan_model} + ${m.voice_model}`;

    const job = d.job || {};
    const jb = document.getElementById('job-badge');
    jb.textContent = job.status || 'idle';
    jb.className = 'badge ' + (job.running ? 'info' : (job.status === 'done' ? 'ok' : (job.status === 'error' ? 'err' : '')));
    document.getElementById('btn-run').disabled = !!job.running;
    document.getElementById('btn-stop').disabled = !job.running;

    if (d.events && d.events.length && (job.running || d.events.length !== lastEventCount)) {
      logBox.textContent = d.events.map(formatEvent).join('\\n');
      logBox.scrollTop = logBox.scrollHeight;
      if (lastEventCount > 0 && !job.running) loadRuns();
      lastEventCount = d.events.length;
    }

    const call = audio.call || {};
    const cb = document.getElementById('call-badge');
    cb.textContent = call.active ? `${call.state} (gate:${call.gate_state} rms:${call.caller_rms||0})` : (call.state || 'idle');
    cb.className = 'badge ' + (call.state === 'live' ? 'ok' : (call.active ? 'warn' : (call.state === 'error' ? 'err' : '')));
    document.getElementById('btn-call-start').disabled = !!call.active;
    document.getElementById('btn-call-stop').disabled = !call.active;
    document.getElementById('btn-call-gate').disabled = !(call.active && call.gate_state === 'armed');

    const tr = call.transcript || [];
    if (tr.length && (call.active || tr.length !== lastCallLineCount)) {
      callLog.textContent = tr.map(formatTranscript).join('\\n');
      callLog.scrollTop = callLog.scrollHeight;
      if (lastCallLineCount > 0 && !call.active) loadRuns();
      lastCallLineCount = tr.length;
    }
  } catch (e) {}
}

async function loadRuns() {
  try {
    const r = await fetch('/api/runs');
    const list = await r.json();
    const box = document.getElementById('runs-list');
    if (!list.length) { box.innerHTML = '<div class="muted">暂无历史记录</div>'; return; }
    box.innerHTML = list.map(x => `
      <div class="run-item">
        <span class="run-goal" title="${(x.goal||'').replace(/"/g,'&quot;')}">${x.goal || x.run_id}</span>
        <span class="muted">${x.status} · ${x.duration_s ?? '-'}s · ${x.kind === 'call' ? ('对话' + (x.rounds??0) + '句/搜' + (x.actions??0) + '次') : ((x.rounds??'-') + 'r · Jev ' + (x.jev_hits??0))}</span>
      </div>
    `).join('');
  } catch (e) {}
}

setInterval(pollStatus, 1200);
pollStatus();
loadRuns();
</script>
</body>
</html>
"""


def create_server(controller: HubController, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    token = controller.cfg.web_api_token.strip()
    loopback = host.lower() in {"127.0.0.1", "::1", "localhost"}
    if not loopback and not token and not controller.cfg.web_allow_insecure_no_auth:
        raise ValueError("WEB_API_TOKEN is required for non-loopback binds")
    session_key = secrets.token_urlsafe(32)
    stopping = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, data: Any, status: int = 200) -> None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self) -> bool:
            if not token:
                return True
            auth = self.headers.get("Authorization", "")
            scheme, _, value = auth.partition(" ")
            if scheme.lower() == "bearer" and hmac.compare_digest(value.encode(), token.encode()):
                return True
            query = parse_qs(urlparse(self.path).query)
            if hmac.compare_digest(query.get("token", [""])[0].encode(), token.encode()):
                return True
            cookies = SimpleCookie()
            try:
                cookies.load(self.headers.get("Cookie", ""))
            except CookieError:
                return False
            cookie = cookies.get("hub_session")
            return cookie is not None and hmac.compare_digest(cookie.value.encode(), session_key.encode())

        def _check_request(self) -> bool:
            if not self._authorized():
                status, error = HTTPStatus.UNAUTHORIZED, "Authentication required"
            elif self.command == "POST":
                origin = self.headers.get("Origin")
                host_header = self.headers.get("Host", "")
                if origin is not None and (not host_header or origin not in (f"http://{host_header}", f"https://{host_header}")):
                    status, error = HTTPStatus.FORBIDDEN, "Invalid Origin"
                elif self.headers.get_content_type() != "application/json":
                    status, error = HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Expected application/json"
                else:
                    return True
            else:
                return True
            self.close_connection = True
            self._send_json({"ok": False, "error": error}, status=status)
            return False

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(min(length, 1_048_576))
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:
            if not self._check_request():
                return
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                body = WEB_UI_HTML.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                if token:
                    self.send_header("Set-Cookie", f"hub_session={session_key}; Path=/; HttpOnly; SameSite=Strict")
                    self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if path == "/api/status":
                self._send_json(controller.get_status())
                return

            if path == "/api/audio/status":
                self._send_json(controller.get_audio_status())
                return

            if path == "/api/runs":
                self._send_json(controller.list_runs())
                return

            if path == "/api/frame.jpg":
                jpg = controller.latest_jpeg()
                if jpg is None:
                    self._send_json({"ok": False, "error": "No live AirPlay frame"}, status=HTTPStatus.SERVICE_UNAVAILABLE)
                    return
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(jpg)))
                self.end_headers()
                self.wfile.write(jpg)
                return

            if path == "/api/stream.mjpg":
                boundary = b"frame"
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    self.connection.settimeout(5.0)
                    last_frame = time.monotonic()
                    while not stopping.is_set():
                        jpg = controller.latest_jpeg()
                        if jpg:
                            last_frame = time.monotonic()
                            header = (
                                b"--" + boundary + b"\r\n"
                                b"Content-Type: image/jpeg\r\n"
                                b"Content-Length: " + str(len(jpg)).encode("ascii") + b"\r\n\r\n"
                            )
                            self.wfile.write(header)
                            self.wfile.write(jpg)
                            self.wfile.write(b"\r\n")
                            self.wfile.flush()
                            stopping.wait(0.10)
                        else:
                            if time.monotonic() - last_frame >= 30.0:
                                return
                            # No more input is expected on this close-delimited stream.
                            if select.select([self.connection], [], [], 0.40)[0]:
                                return
                    return
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return

            self._send_json({"ok": False, "error": "Not found"}, status=HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            if not self._check_request():
                return
            path = urlparse(self.path).path
            try:
                payload = self._read_json()
            except Exception as exc:
                self._send_json({"ok": False, "error": f"Invalid JSON: {exc}"}, status=HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/hid":
                try:
                    res = controller.execute_hid(payload)
                    self._send_json(res, status=HTTPStatus.OK if res.get("ok", True) else HTTPStatus.BAD_REQUEST)
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
                return

            if path == "/api/run":
                res = controller.start_run(
                    goal=str(payload.get("goal", "")),
                    max_steps=int(payload.get("max_steps", 20)),
                    use_jev=bool(payload.get("use_jev", True)),
                    safety_confirm=payload.get("safety_confirm"),
                )
                self._send_json(res, status=HTTPStatus.OK if res.get("ok") else HTTPStatus.CONFLICT)
                return

            if path == "/api/stop":
                self._send_json(controller.stop_run())
                return

            if path == "/api/audio/bt-pair":
                res = enable_bt_pairing(int(payload.get("timeout_s", 180)))
                self._send_json(res, status=HTTPStatus.OK if res.get("ok") else HTTPStatus.INTERNAL_SERVER_ERROR)
                return

            if path == "/api/audio/bt-route":
                self._send_json(ensure_hfp_routing())
                return

            if path == "/api/audio/search-test":
                try:
                    res = controller.test_web_search(str(payload.get("query", "")))
                    self._send_json(res, status=HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
                return

            if path == "/api/call/start":
                res = controller.start_call(
                    brief=str(payload.get("brief", "")),
                    target=str(payload.get("target", "")),
                    channel=str(payload.get("channel", "phone")),
                    audio_mode=payload.get("audio_mode"),
                    voice=payload.get("voice"),
                    web_search=payload.get("web_search"),
                    wait_for_answer=bool(payload.get("wait_for_answer", True)),
                    ai_speak_first=bool(payload.get("ai_speak_first", True)),
                    auto_dial=bool(payload.get("auto_dial", True)),
                )
                self._send_json(res, status=HTTPStatus.OK if res.get("ok") else HTTPStatus.CONFLICT)
                return

            if path == "/api/call/stop":
                self._send_json(
                    controller.stop_call(
                        str(payload.get("reason", "stopped_by_user")),
                        hangup_device=bool(payload.get("hangup_device", False)),
                    )
                )
                return

            if path == "/api/call/hangup":
                self._send_json(controller.stop_call("user_hangup", hangup_device=True))
                return

            if path == "/api/call/open-gate":
                self._send_json(controller.open_call_gate())
                return

            if path == "/api/call/nudge":
                self._send_json(controller.nudge_call(str(payload.get("text", ""))))
                return

            if path == "/api/call/dtmf":
                self._send_json(controller.dtmf_call(str(payload.get("digits", ""))))
                return

            self._send_json({"ok": False, "error": "Not found"}, status=HTTPStatus.NOT_FOUND)

    class ReusableThreadingHTTPServer(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True
        address_family = socket.AF_INET6 if ":" in host else socket.AF_INET

        def shutdown(self) -> None:
            stopping.set()
            super().shutdown()

        def server_close(self) -> None:
            stopping.set()
            super().server_close()

    return ReusableThreadingHTTPServer((host, port), Handler)
