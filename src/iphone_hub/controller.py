from __future__ import annotations

import json
import sys
import threading
import time
from collections import OrderedDict, deque
from importlib import import_module
from typing import TYPE_CHECKING, Any

import cv2 as cv2
import numpy as np  # noqa: F401 - controller_call uses this patch point

from .backends import make_backends, model_status
from .config import Config, extension_error, provider_key_error
from .controller_call import ControllerCall, _voice_write as _voice_write
from .device_session import DeviceSession
from .action_result import outcome
from .manual_control import CAPABILITIES, ControlDenied, migration_required, valid_text
from .ports import AudioBridge, HIDActuator, ScreenSource
from .screen import (
    MAX_FRAME_AGE_S as MAX_FRAME_AGE_S, MockScreen, UxPlayScreen,
    frames_changed as frames_changed, require_live_screen as require_live_screen, resize_to_width as resize_to_width, screen_status,
)
from .task_lease import LeaseDenied as LeaseDenied, TaskLease
from .task_device import TaskDevice
from .writer_lease import Writer, as_worker

if TYPE_CHECKING:
    from .voice import AudioStreamFactory, VoiceCallSession

# Retained optional integration hooks. Resolve at point of use; a KVM-only
# process never imports PipeWire, a voice transport, or a model SDK.
_LAZY_EXPORTS = {
    "RunLogger": "telemetry", "PipeWireAudioBridge": "audio_pipewire", "AudioStreamFactory": "voice",
    "VoiceCallConfig": "voice", "VoiceCallSession": "voice", "perform_web_search": "voice",
    "collect_audio_status": "bt_audio", "enable_bt_pairing": "bt_audio",
    "ensure_hfp_routing": "bt_audio", "inspect_pipewire_hfp": "bt_audio",
    "find_red_hangup_button": "call_detection", "AgentLoop": "loop", "LoopConfig": "loop",
}


def __getattr__(name: str):
    if name not in _LAZY_EXPORTS:
        raise AttributeError(name)
    return getattr(import_module("." + _LAZY_EXPORTS[name], __package__), name)


def _dependency(name: str) -> Any:
    server = sys.modules.get(f"{__package__}.server")
    if server is not None and name in vars(server):
        return vars(server)[name]
    if name in globals():
        return globals()[name]
    return __getattr__(name)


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
        self.voice_error = "" if audio is not None or audio_stream_factory is not None else extension_error(cfg, "voice")
        self.voice_enabled = not self.voice_error
        self.audio = audio
        if self.voice_enabled and self.audio is None:
            self.audio = _dependency("PipeWireAudioBridge")(_dependency)
        self._idle_audio = self.audio
        self._audio_stream_factory = audio_stream_factory
        self._mock_audio = mock and audio is None

        self._closed = False
        self._screen: ScreenSource = (
            screen
            if screen is not None
            else (MockScreen() if mock else UxPlayScreen(cfg.airplay_name, auto_start=False))
        )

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

        self._event_seq = self._run_start_seq = 0
        self._run_history = OrderedDict()
        self._call_history = OrderedDict()
        self._starting_call = None
        self.device = DeviceSession(self, hid)
        self.links = self.device.links
        self.writers = self.device.writers
        self._run_owner: Writer | None = None
        self.manual = self.device.gate
        self.lease = TaskLease(self)
        self._call_lock = threading.Lock()
        self._call: VoiceCallSession | None = None
        self._call_events: deque[dict[str, Any]] = deque(maxlen=200)

    @property
    def _hid(self) -> HIDActuator | None:
        return self.device.driver

    def _get_hid(self, cfg: Config | None = None) -> HIDActuator:
        return self.device.actuator()

    def _append_event_locked(self, event: dict[str, Any]) -> None:
        self._event_seq += 1
        self._events.append({**event, "seq": self._event_seq})

    def _run_snapshot_locked(self) -> dict[str, Any]:
        return {"job": dict(self._job_state), "events": list(self._events)[-40:],
                "event_seq": self._event_seq, "events_dropped": max(0, self._event_seq - self._run_start_seq - 40)}

    def get_status(self, run_id: str | None = None) -> dict[str, Any]:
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
        audio = self.get_audio_status()
        screen_st = screen_status(self._screen)
        self.links.screen_status(screen_st)
        with self._job_lock:
            association = self.links.status_locked()
            lease = self.lease.status_locked()
            writer = self.writers.status_locked()
            busy = self.manual._busy() or hid_st.get("busy") is True
            stopped = self.manual.inhibited.is_set()
            needs_observation = self.manual._needs_observation
            epoch = self.manual._epoch
            if run_id is None or run_id == self._job_state["run_id"]:
                run = self._run_snapshot_locked()
            else:
                run = self._run_history.get(run_id, {"job": {}, "events": [], "event_seq": 0, "events_dropped": 0})
        airplay = "no_frame"
        if screen_st.get("frame_state") == "stale" or (screen_st.get("has_frame") and not screen_st.get("airplay_connected")):
            airplay = "stale"
        elif screen_st.get("has_frame"):
            airplay = "connected"
        ble = "no_board" if not hid_st.get("ok") else "connected" if hid_st.get("ble_connected") else "disconnected"
        call = audio.get("call") or {}
        state = call.get("state") if call.get("audio_mode", "bluetooth") == "bluetooth" else None
        hfp = "idle" if audio.get("bt_audio_ready") or audio.get("hfp_link_ready") else "unavailable"
        if state in ("connecting", "armed", "ringing"):
            hfp = "ringing_or_armed"
        elif state == "live" or (audio.get("pipewire") or {}).get("hfp_call_active"):
            hfp = "active"
        cfg = self.cfg.snapshot()
        vision_install_error = extension_error(cfg, "vision")
        vision_error = vision_install_error or provider_key_error(cfg, "vision")
        # Local HFP diagnostics and stopping an existing call don't require a
        # model key. Only advertising/starting a new model session does.
        voice_error = self.voice_error or ("" if self.mock else provider_key_error(cfg, "voice"))
        return {
            "extensions": {
                "vision": {"available": not vision_install_error, "enabled": not vision_error, "error": vision_error},
                "voice": {"available": self.voice_enabled, "enabled": not voice_error, "error": voice_error},
            },
            "connection_states": {"airplay": airplay, "ble": ble, "hfp": hfp},
            "device_association": association,
            "control_capabilities": dict(CAPABILITIES),
            **({"writer": writer} if writer else {}),
            **({"lease": lease} if lease else {}),
            "screen": screen_st,
            "control_epoch": epoch, "stopped": stopped, "abort_inflight": False,
            "hid": hid_st,
            "needs_observation": needs_observation,
            "ready": bool(not stopped and not busy and not needs_observation
                          and screen_st.get("airplay_connected") is True
                          and screen_st.get("has_frame") is True and hid_st.get("ble_connected")),
            "models": {
                **model_status(cfg),
                "voice_model": self.cfg.public_value(self.cfg.voice_model) if self.voice_enabled else None,
                "voice_web_search": self.cfg.voice_web_search,
                "voice_search_model": self.cfg.public_value(self.cfg.voice_search_model) if self.voice_enabled else None,
            },
            **run,
            "audio": audio,
        }

    def latest_jpeg(self) -> bytes | None:
        return self._screen.latest_jpeg()

    def auto_orient_now(self, *, control_epoch: str, frame_id: str) -> dict[str, Any]:
        return self.execute_hid({"action": "auto_orient", "control_epoch": control_epoch, "frame_id": frame_id})

    def execute_hid(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Compatibility route. Never borrow a new picture for a caller's old coordinates."""
        if payload == {"action": "status"}:
            return self.manual.hid_status()
        if not payload.get("control_epoch") or (payload.get("action") != "home" and not payload.get("frame_id")):
            return migration_required()
        if payload.get("action") == "type" and not valid_text(payload.get("text")):
            return outcome("type", "rejected", "Expected single-line text (1-128 UTF-16 units, no controls)")
        try:
            return self.manual.execute(payload, legacy=True)
        except ControlDenied as exc:
            return outcome("input", "rejected", str(exc))
        except (TypeError, ValueError):
            return outcome("input", "rejected", "Invalid HID action or parameters")

    def start_run(
        self,
        goal: str,
        *,
        max_steps: int = 20,
        brain: Any | None = None,
    ) -> dict[str, Any]:
        goal = goal.strip()
        if not goal:
            return {"ok": False, "error": "Goal cannot be empty"}

        with self._job_lock:
            if self._closed:
                return {"ok": False, "error": "Controller closed"}
            if self.manual.inhibited.is_set():
                return {"ok": False, "error": "Emergency stop latched; operator rearm required"}
            run_cfg = self.cfg.snapshot()
            if brain is None and (error := extension_error(run_cfg, "vision", require_provider=True)):
                return {"ok": False, "error": error}
            try:
                owner = self.writers.claim_locked("run")
            except ControlDenied as exc:
                return {"ok": False, "error": str(exc)}
            self._run_owner = owner
            stop_event = threading.Event()
            self._stop_event = stop_event
            if previous := self._job_state["run_id"]:
                self._run_history[previous] = self._run_snapshot_locked()
                if len(self._run_history) > 16:
                    self._run_history.popitem(last=False)
            self._events.clear()
            self._run_start_seq = self._event_seq
            self._job_state = {
                "running": True,
                "run_id": None,
                "goal": goal,
                "started_at": time.time(),
                "status": "running",
                "answer": "",
                "summary": None,
                "error": None,
            }

        def finish_locked(**result: Any) -> None:
            if self._stop_event is stop_event:
                self._job_state.update(running=False, **result)
                self._run_owner = None
                if owner.scope == "run":
                    self.writers.release_locked(owner)

        def _on_event(ev: dict[str, Any]) -> None:
            with self._job_lock:
                self._append_event_locked(ev)

        # Directory creation and monitor setup must not delay emergency stop.
        try:
            logger = _dependency("RunLogger")(run_cfg.runs_dir, goal=goal, persist_sensitive=run_cfg.save_debug_frames)
        except Exception as exc:
            with self._job_lock:
                finish_locked(status="error", error=str(exc))
            raise

        def _worker() -> None:
            result = {"status": "error"}
            try:
                self._get_hid(run_cfg)
                device = TaskDevice(self, owner)
                if not self.mock:
                    hid_info = device.status_info()
                    if not hid_info.get("ble_connected"):
                        raise RuntimeError("ESP32-S3 未通过蓝牙连接到手机/iPad（请在设备蓝牙设置里连接 iHIDCore-Hub）")

                # Model construction, loop and provider transports belong to the task,
                # not the device daemon's import path.
                use_brain = make_backends(run_cfg, brain=brain)
                loop = _dependency("AgentLoop")(
                    screen=device,
                    hid=device,
                    brain=use_brain,
                    logger=logger,
                    cfg=_dependency("LoopConfig")(
                        fast_settle=run_cfg.fast_settle_enabled,
                        save_debug_frames=run_cfg.save_debug_frames,
                        max_steps=max(1, min(60, int(max_steps))),
                        screen_width=run_cfg.screen_width,
                        auto_orient=run_cfg.auto_orient,
                        landscape_orient=run_cfg.landscape_orient,
                    ),
                    stop_event=stop_event,
                    on_event=_on_event,
                    # Serving an unattended HTTP request cannot prompt an operator.
                    confirm_fn=lambda *_: False,
                )
                summary = loop.run(goal)
                result = dict(status=summary.get("status", "done"), answer=summary.get("answer", ""), summary=summary)
            except Exception as exc:
                result = dict(status="error", error=str(exc))
                try:
                    logger.log("error", error_type=type(exc).__name__, error=str(exc))
                except OSError:
                    pass
                if logger._finalized is None:
                    try:
                        logger.finalize(status="error", answer=str(exc))
                    except OSError:
                        if logger._finalized is None:
                            logger.monitor.stop()
                result["summary"] = logger._finalized
                with self._job_lock:
                    self._append_event_locked({"event": "error", "ts": round(time.time(), 3), "error": str(exc)})
            finally:
                with self._job_lock:
                    finish_locked(**result)

        def authorized_worker() -> None:
            with as_worker(owner, stop_event):
                _worker()

        try:
            with self._job_lock:
                self._job_state["run_id"] = logger.run_id
                cancelled = self._closed or stop_event.is_set()
                if not cancelled:
                    self._job_thread = threading.Thread(target=authorized_worker, name=f"hub-run-{logger.run_id}", daemon=True)
                    self._job_thread.start()
                else:
                    finish_locked(status="stopped")
            if cancelled:
                logger.monitor.stop()
                return {"ok": False, "error": "Control stopped"}
        except Exception as exc:
            with self._job_lock:
                finish_locked(status="error", error=str(exc))
            logger.monitor.stop()
            raise
        return {"ok": True, "run_id": logger.run_id}

    def stop_run(self, *, run_id: str | None = None) -> dict[str, Any]:
        with self._job_lock:
            if run_id is not None and run_id != self._job_state["run_id"]:
                return {"ok": False, "message": "Run no longer current"}
            if not self._job_state["running"] or self._stop_event is None:
                return {"ok": False, "message": "No active run"}
            self._stop_event.set()
            self.manual._retire()
            if self._run_owner is not None and self._run_owner.scope == "run":
                self.writers.release_locked(self._run_owner)
            self._append_event_locked({"event": "stop_requested", "ts": round(time.time(), 3)})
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
                            "duration_s": data["total_ms"] / 1000 if "total_ms" in data else data.get("elapsed_s", data.get("duration_s")),
                            "rounds": data.get("counters", {}).get("rounds"),
                            "actions": data.get("counters", {}).get("actions"),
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
                                "rounds": cdata.get("transcript_count", len(cdata.get("transcript") or [])),
                                "actions": cdata.get("search_count", len(cdata.get("searches") or [])),
                                "tokens": {},
                            }
                        )
                    except Exception:
                        continue
            if len(items) >= limit:
                break
        return items

    def close(self) -> None:
        with self._call_lock, self._job_lock:
            if self._closed:
                return
            self._closed = True
            self.manual.latch_locked()
            job, call = self._job_thread, self._call
        self.stop_run()
        self.stop_call("server_shutdown", wait=False)
        for worker in (job, getattr(call, "_thread", None)):
            if worker is not threading.current_thread() and worker and worker.is_alive():
                worker.join(timeout=2.0)
        self.manual.drain()
        try:
            self._screen.close()
        finally:
            self.device.close()
