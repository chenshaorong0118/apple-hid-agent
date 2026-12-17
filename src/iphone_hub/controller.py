from __future__ import annotations

import json
import sys
import threading
import time
from collections import deque
from functools import wraps as wraps
from typing import Any, Callable as Callable

import cv2 as cv2
import numpy as np  # noqa: F401 - controller_call uses this patch point

from .brain import OpenAIBrain
from .bt_audio import collect_audio_status, enable_bt_pairing, ensure_hfp_routing, inspect_pipewire_hfp
from .call_detection import (
    _CALL_TIMER_RE as _CALL_TIMER_RE, _HANGUP_LABELS as _HANGUP_LABELS,
    build_dial_goal, detect_call_timer_on_screen, find_red_hangup_button,
)
from .config import Config
from .controller_call import ControllerCall, _voice_write as _voice_write
from .decisions import LunaDecisionJev
from .hid import MockHID, SerialHID
from .loop import AgentLoop, LoopConfig
from .manual_control import ControlDenied, ManualControl
from .ports import AudioBridge, HIDActuator, PipeWireAudioBridge, ScreenSource
from .screen import (
    MAX_FRAME_AGE_S as MAX_FRAME_AGE_S, MockScreen, ScreenUnavailable, UxPlayScreen,
    frames_changed as frames_changed, require_live_screen, resize_to_width as resize_to_width, screen_status,
)
from .task_lease import LeaseDenied as LeaseDenied, TaskLease
from .telemetry import RunLogger
from .uitree import UITreeBuilder
from .voice import (
    AudioStreamFactory, VoiceCallConfig as VoiceCallConfig, VoiceCallSession, perform_web_search as perform_web_search,
)

# Keep legacy server overrides live even when applied after construction.
_DEFAULTS = {
    "collect_audio_status": collect_audio_status,
    "enable_bt_pairing": enable_bt_pairing,
    "ensure_hfp_routing": ensure_hfp_routing,
    "inspect_pipewire_hfp": inspect_pipewire_hfp,
    "RunLogger": RunLogger,
    "VoiceCallSession": VoiceCallSession,
    "build_dial_goal": build_dial_goal,
    "detect_call_timer_on_screen": detect_call_timer_on_screen,
    "find_red_hangup_button": find_red_hangup_button,
}


def _dependency(name: str) -> Any:
    server = sys.modules.get(f"{__package__}.server")
    legacy = getattr(server, name, _DEFAULTS[name])
    return globals()[name] if legacy is _DEFAULTS[name] else legacy


class HubController(ControllerCall):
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
        self._idle_audio = self.audio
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
        self.lease = TaskLease(self)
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
            lease = self.lease.status_locked()
            job = dict(self._job_state)
            events = list(self._events)[-40:]
        audio = self.get_audio_status()
        screen_st = screen_status(self._screen)
        return {
            **({"lease": lease} if lease else {}),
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
                "api_configured": bool(self.cfg.openai_api_key if self.cfg.vision_backend == "openai_ocr"
                                       else self.cfg.gemini_api_key),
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

                from .live_brain import make_vision_brain
                vision = self.cfg.vision_backend != "openai_ocr" and not call_id
                use_brain = brain or (make_vision_brain(self.cfg) if vision else OpenAIBrain(
                    api_key=self.cfg.openai_api_key,
                    base_url=self.cfg.openai_base_url,
                    fast_model=self.cfg.fast_model,
                    plan_model=self.cfg.plan_model,
                ))
                use_jev_obj = None if vision else jev
                if not vision and use_jev_obj is None and use_jev and self.cfg.decisions_enabled and self.cfg.openai_api_key:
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
                    tree_builder=None if vision else self._get_tree_builder(),
                    logger=logger,
                    cfg=LoopConfig(
                        use_ocr=not vision,
                        fast_settle=self.cfg.fast_settle_enabled or vision,
                        save_debug_frames=self.cfg.save_debug_frames,
                        max_steps=max(1, min(60, int(max_steps))),
                        screen_width=self.cfg.screen_width,
                        safety_confirm=self.cfg.safety_confirm if safety_confirm is None else bool(safety_confirm),
                        auto_orient=self.cfg.auto_orient,
                        landscape_orient=self.cfg.landscape_orient,
                        action_cache_enabled=call_id is None and self.cfg.action_cache_enabled is True,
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
