from __future__ import annotations

import json
import sys
import threading
import time
from collections import deque
from typing import Any

import cv2
import numpy as np

from .brain import OpenAIBrain
from .bt_audio import collect_audio_status, enable_bt_pairing, ensure_hfp_routing, inspect_pipewire_hfp
from .call_detection import _HANGUP_LABELS, build_dial_goal, detect_call_timer_on_screen, find_red_hangup_button
from .config import Config
from .decisions import LunaDecisionJev
from .hid import MockHID, SerialHID
from .loop import AgentLoop, LoopConfig
from .manual_control import ControlDenied, ManualControl
from .ports import AudioBridge, HIDActuator, PipeWireAudioBridge, ScreenSource
from .screen import MockScreen, ScreenUnavailable, UxPlayScreen, frames_changed, require_live_screen, screen_status
from .telemetry import RunLogger
from .uitree import UITreeBuilder
from .voice import AudioStreamFactory, VoiceCallConfig, VoiceCallSession, perform_web_search

# Keep legacy server overrides live even when applied after construction.
_DEFAULTS = {
    name: globals()[name]
    for name in (
        "collect_audio_status", "enable_bt_pairing", "ensure_hfp_routing", "inspect_pipewire_hfp",
        "RunLogger", "VoiceCallSession", "build_dial_goal", "detect_call_timer_on_screen", "find_red_hangup_button",
    )
}


def _dependency(name: str) -> Any:
    server = sys.modules.get(f"{__package__}.server")
    legacy = getattr(server, name, _DEFAULTS[name])
    return globals()[name] if legacy is _DEFAULTS[name] else legacy


class HubController:
    """Thread-safe runtime controller backing the Web Console, AI Screen Agent, and BT HFP Voice Engine."""

    def __init__(
        self,
        cfg: Config,
        *,
        hid: HIDActuator | None = None,
        screen: ScreenSource | None = None,
        audio: AudioBridge | None = None,
        audio_stream_factory: AudioStreamFactory | None = None,
        mock: bool = False,
    ) -> None:
        self.cfg = cfg
        self.mock = mock
        self.audio: AudioBridge = audio if audio is not None else PipeWireAudioBridge(_dependency)
        self._audio_stream_factory = audio_stream_factory
        self._mock_audio = mock and audio is None
        self._hid: HIDActuator | None = hid
        self._hid_lock = threading.Lock()
        self._screen: ScreenSource = (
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

        self.manual = ManualControl(self)
        self._call_lock = threading.Lock()
        self._call: VoiceCallSession | None = None
        self._dial_run_id: str | None = None
        self._call_events: deque[dict[str, Any]] = deque(maxlen=200)

    def _get_hid(self) -> HIDActuator:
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
        if self._mock_audio:
            base: dict[str, Any] = {
                "bluetooth": {"controller": {"ok": True, "name": "mock", "powered": True, "hfp_hf_supported": True}, "devices": [], "connected_devices": []},
                "pipewire": {"ok": True, "virtual_sinks_ready": True, "hfp_call_active": False},
                "bt_audio_ready": True,
            }
        else:
            base = self.audio.status()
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
        hid_st: dict[str, Any]
        try:
            hid_st = self.manual.hid_status()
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
        screen_st = screen_status(self._screen)
        return {
            "screen": screen_st,
            "hid": hid_st,
            "ready": bool(screen_st.get("airplay_connected") is True and screen_st.get("has_frame") is True
                          and hid_st.get("ble_connected")),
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
        return self.execute_hid({"action": "auto_orient"})

    def _auto_orient(self, epoch: str) -> dict[str, Any]:
        hid = self._get_hid()
        try:
            st = require_live_screen(self._screen)
        except ScreenUnavailable as exc:
            return {"ok": False, "error": str(exc)}
        w, h = st.get("width"), st.get("height")
        if not w or not h:
            return {"ok": False, "error": "No active AirPlay frame to detect orientation"}
        want_landscape = int(w) > int(h)
        target = (self.cfg.landscape_orient if self.cfg.landscape_orient in (1, 3) else 1) if want_landscape else 0
        if epoch != self.manual.epoch:
            return {"ok": False, "error": "Control stopped"}
        res = hid.set_orient(target)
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
        if action == "status":
            return self.manual.hid_status()
        try:
            with self.manual.reserve() as (epoch, _):
                if action == "auto_orient":
                    return self._auto_orient(epoch)
                return self._execute_hid(action, payload, epoch)
        except ControlDenied as exc:
            return {"ok": False, "error": str(exc)}

    def _execute_hid(self, action: str, payload: dict[str, Any], epoch: str) -> dict[str, Any]:
        hid = self._get_hid()
        # Manual Home can request wake without targeting anything on screen.
        if action != "home":
            try:
                st = require_live_screen(self._screen)
            except ScreenUnavailable as exc:
                return {"ok": False, "error": str(exc)}
        if epoch != self.manual.epoch:
            return {"ok": False, "error": "Control stopped"}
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
                try:
                    require_live_screen(self._screen, st.get("frame_generation", "0"))
                except ScreenUnavailable as exc:
                    return {"ok": False, "error": f"Text sent; Enter withheld: {exc}"}
                if epoch != self.manual.epoch:
                    return {"ok": False, "error": "Control stopped; Enter withheld"}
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
            if not self.manual.admit_run_locked():
                return {"ok": False, "error": "An agent run or manual input is already in progress"}
            stop_event = threading.Event()
            self._stop_event = stop_event
            self._events.clear()
            logger = _dependency("RunLogger")(self.cfg.runs_dir, goal=goal)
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

        # start_call holds _call_lock here. Call IDs have one-second granularity;
        # bind this worker to the actual session before any slow setup.
        dial_session = self._call if call_id else None

        def _worker() -> None:
            try:
                hid = self._get_hid()
                if not self.mock:
                    hid_info = hid.status_info()
                    if not hid_info.get("ble_connected"):
                        raise RuntimeError("ESP32-S3 未通过蓝牙连接到手机/iPad（请在设备蓝牙设置里连接 iHIDCore-Hub）")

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
                if call_id and not self.mock:
                    self._await_dial_ready(call_id, stop_event, owner=dial_session)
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

    def _await_dial_ready(
        self, call_id: str, stop: threading.Event, *, owner: VoiceCallSession | None = None,
    ) -> None:
        deadline = time.monotonic() + 20
        session = owner if owner is not None else self._call
        while not stop.is_set() and time.monotonic() < deadline:
            with self._call_lock:
                if session is None or self._call is not session or session.call_id != call_id:
                    raise RuntimeError("通话已取消，未拨号")
                state = session.snapshot()
            if state["state"] == "connecting":
                stop.wait(0.1)
                continue
            if state["state"] not in ("armed", "live") or not state["active"]:
                break
            if state["audio_mode"] == "bluetooth":
                # Host and paired device only: the SCO stream can appear after dialing.
                audio = self.audio.status()
                phones = audio["bluetooth"]["connected_devices"]
                if audio["bt_audio_ready"] is not True or not any(
                    p.get("paired") is True and p.get("has_hfp") is True and p.get("connected", True) is True
                    for p in phones
                ):
                    raise RuntimeError("手机免提未连接，未拨号")
            elif state["audio_mode"] not in ("usb", "local"):
                raise RuntimeError("未知音频模式，未拨号")

            # Never hold _call_lock across a blocking probe; recheck after it.
            with self._call_lock:
                if self._call is not session:
                    raise RuntimeError("通话已取消，未拨号")
                current = session.snapshot()
                if (
                    current["active"] and current["state"] in ("armed", "live")
                    and not stop.is_set() and time.monotonic() < deadline
                ):
                    return
            break
        raise RuntimeError("语音会话未就绪或已停止，未拨号")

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

            # An old asynchronous farewell must not hang up a new call or outlive manual stop.
            call_epoch = self.manual.epoch

            def _on_ai_end(_summary: str) -> None:
                if not self.mock and vcfg.audio_mode == "bluetooth":
                    res = self.hangup_call_on_device(force=False, epoch=call_epoch, owner=session)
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
                return _dependency("detect_call_timer_on_screen")(bgr, self._get_tree_builder())

            session = _dependency("VoiceCallSession")(
                vcfg,
                on_event=_on_call_ev,
                audio_bridge=self.audio,
                audio_stream_factory=self._audio_stream_factory,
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
                        _dependency("build_dial_goal")(target, channel=channel), max_steps=15, use_jev=True,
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
        epoch = self.manual.epoch
        with self._call_lock:
            owner = self._call
            call_id = self._call.call_id if self._call is not None else None
            if self._call is not None:
                if self._dial_run_id is not None:
                    self.stop_run(owner=(self._call.call_id, self._dial_run_id))
                    self._dial_run_id = None
                self._call.stop(reason=reason)
                if self.mock:
                    self._call.state = "ended"
        hangup_res = self.hangup_call_on_device(force=True, epoch=epoch, owner=owner) if hangup_device else None
        if call_id is None and hangup_res is None:
            return {"ok": False, "message": "No active call"}
        return {"ok": True, "call_id": call_id, "hangup": hangup_res}

    def hangup_call_on_device(
        self, *, force: bool = True, epoch: str | None = None, owner: VoiceCallSession | None = None,
    ) -> dict[str, Any]:
        try:
            with self.manual.reserve(epoch) as (current, _):
                return self._hangup(force, current, owner)
        except ControlDenied as exc:
            return {"ok": False, "hung_up": None, "error": str(exc), "attempts": []}

    def _hangup(self, force: bool, epoch: str, owner: VoiceCallSession | None) -> dict[str, Any]:
        """
        Verified Hang-Up with visual or OCR targets:
          Stage 1: OpenCV red circular Hang Up button centroid in bottom third (works on Phone/WeChat/FaceTime)
          Stage 2: OCR label ("挂断" / "Hang Up" / "End Call") fallback tap above label
          Mock only: canonical bottom-center (500, 840) fallback tap
        Each stage re-checks PipeWire HFP SCO state to confirm the call actually ended.
        """
        def _still_in_call() -> bool | None:
            if self.mock:
                return False
            try:
                pw = self.audio.inspect_hfp()
                active = pw.get("hfp_call_active")
                return active if pw.get("pipewire_ok") is True and isinstance(active, bool) else None
            except Exception:
                return None

        if not self.mock:
            active = _still_in_call()
            if active is None:
                return {"ok": False, "hung_up": None, "error": "PipeWire call state unknown", "attempts": []}
            if active is False and not force:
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
                active = _still_in_call()
                if active is not True:
                    return True if active is False else None
                time.sleep(0.20)
            active = _still_in_call()
            return None if active is None else not active

        def _stop(error: str) -> dict[str, Any]:
            return {"ok": False, "hung_up": None, "error": error, "attempts": attempts}

        try:
            generation = require_live_screen(self._screen).get("frame_generation", "0")
            frame = self._screen.grab(target_width=self.cfg.screen_width)
            if frame is None:
                return _stop("No AirPlay frame")
        except Exception as exc:
            return _stop(str(exc))

        def _tap(stage: str, spot: tuple[int, int]) -> dict[str, Any]:
            # OCR and HFP verification can take seconds. Never apply a fallback to
            # an unavailable screen, a different call UI, or after an ambiguous tap.
            try:
                if not self.mock:
                    now_active = _still_in_call()
                    if now_active is None:
                        return _stop("PipeWire call state unknown")
                    if active and not now_active:
                        return {"ok": True, "hung_up": True, "already_ended": True, "attempts": attempts}
                current = self._screen.grab(target_width=self.cfg.screen_width)
                if (frame.bgr.shape != current.bgr.shape or
                        frames_changed(frame.bgr, current.bgr, threshold=12)[0]):
                    return _stop("Call screen changed; hangup not confirmed")
                require_live_screen(self._screen, generation)
            except Exception as exc:
                return _stop(str(exc))
            if epoch != self.manual.epoch or (owner is not None and owner is not self._call):
                return _stop("Control stopped or call replaced; tap withheld")
            res = hid.tap(*spot)
            attempts.append({"stage": stage, "spot": spot, "ok": res.ok, "reply": res.reply})
            if not res.ok:
                return _stop("Hangup tap not confirmed; no further taps")
            ended = _wait_hangup()
            if ended is None:
                return _stop("PipeWire call state unknown")
            return {"ok": ended, "hung_up": ended, "stage": stage, "attempts": attempts}

        result = None
        red_spot = _dependency("find_red_hangup_button")(frame.bgr)
        if red_spot is not None:
            result = _tap("red_button", red_spot)
            if result["hung_up"] is not False:
                return result

        try:
            tree = self._get_tree_builder().build(frame.bgr)
        except Exception as exc:
            return _stop(f"Hangup OCR failed: {exc}")
        for lbl in _HANGUP_LABELS:
            status, pairs = tree.find_text_elements(lbl)
            hits = [e for e, _ in pairs if e.cy >= 650] if status != "none" else []
            if hits:
                elem = hits[0]
                result = _tap(f"ocr:{lbl}", (elem.cx, max(660, elem.cy - 55)))
                if result["hung_up"] is not False:
                    return result
                break
        if self.mock:
            return _tap("fallback_center_500_840", (500, 840))
        if result is not None:
            return {**result, "error": "Call still active; no blind fallback"}
        return _stop("No hangup control detected; hangup not confirmed")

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
