from __future__ import annotations

import asyncio
import base64 as base64
import json
import secrets
import threading
import time
from collections import deque
from collections.abc import Iterable
from typing import Any, Callable
from uuid import uuid4 as uuid4

import websockets

from .audio_pipewire import PipeWireAudioStream
from .bt_audio import collect_audio_status, enable_bt_pairing, ensure_hfp_routing, inspect_pipewire_hfp
from .ports import AudioBridge, AudioStream, PipeWireAudioBridge
from .voice_audio import VoiceAudio
from .voice_dsp import (
    DTMF_FREQS,
    FRAME_BYTES,
    FRAME_MS,
    FRAME_SAMPLES,
    SAMPLE_RATE,
    SmartAnswerGate,
    generate_dtmf_pcm24,
    is_narrowband_ringback,
    pcm16_rms,
)
from .voice_prompts import VoiceCallConfig, build_call_instructions, perform_web_search
from .voice_turns import VoiceTurns

__all__ = [
    "VoiceCallConfig", "VoiceCallSession", "AudioStreamFactory", "build_call_instructions", "perform_web_search",
    "DTMF_FREQS", "FRAME_BYTES", "FRAME_MS", "FRAME_SAMPLES", "SAMPLE_RATE", "SmartAnswerGate",
    "generate_dtmf_pcm24", "is_narrowband_ringback", "pcm16_rms",
    "collect_audio_status", "enable_bt_pairing", "ensure_hfp_routing", "inspect_pipewire_hfp",
]

_RETRY_DELAY_S = 5.0
_SETUP_TIMEOUT_S = 15.0

# The worker owns the returned stream; the bridge may be shared across calls.
AudioStreamFactory = Callable[[str, AudioBridge], AudioStream]


class _History(deque):
    """Bound retained entries without resetting the CLI cursor on eviction."""

    def __init__(self, limit: int):
        super().__init__(maxlen=limit)
        self.total = 0

    def append(self, item: dict[str, Any]) -> None:
        super().append(item)
        self.total += 1

    def extend(self, items: Iterable[dict[str, Any]]) -> None:
        for item in items:
            self.append(item)


class VoiceCallSession(VoiceAudio, VoiceTurns):
    """
    Full-duplex OpenAI Realtime (gpt-realtime-2.1) voice call engine bridged to Linux PipeWire
    Classic Bluetooth HFP-HF (or local/USB audio), with live web_search, DTMF, Smart Answer Gate,
    barge-in flush, and Whisper Nudge.
    """

    def __init__(
        self,
        cfg: VoiceCallConfig,
        *,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        on_end_call: Callable[[str], None] | None = None,
        audio_stream: AudioStream | None = None,
        audio_stream_factory: AudioStreamFactory | None = None,
        audio_bridge: AudioBridge | None = None,
        check_ui_answered: Callable[[], str | None] | None = None,
    ) -> None:
        if audio_stream is not None and audio_stream_factory is not None:
            raise ValueError("Specify either audio_stream or audio_stream_factory, not both")
        self.cfg = cfg
        self.on_event = on_event
        self.on_end_call = on_end_call
        self.writer_ready: Callable[[], bool] | None = None
        self.writer_revoked: threading.Event | None = None
        self.on_closed: Callable[[], None] | None = None
        self.check_ui_answered = check_ui_answered
        self.call_id = f"call-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(4)}"
        self.run_dir = self.cfg.runs_dir / self.call_id
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self._events_path = self.run_dir / "events.jsonl"

        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_req = threading.Event()
        self._stop_target: asyncio.Task[None] | None = None
        self._lock = threading.Lock()

        self.state: str = "idle"  # idle | connecting | armed | live | ended | error
        self.gate_state: str = "armed" if cfg.wait_for_answer else "live"
        self.hfp_active: bool | None = None
        self.hfp_link_ready: bool | None = None
        self.caller_rms: float = 0.0
        self.ai_rms: float = 0.0
        self.started_at: float = time.time()
        self.ended_at: float | None = None
        self.end_reason: str = ""
        self.summary_text: str = ""
        self.transcript = _History(80)
        self.searches = _History(20)

        self._ws: Any = None
        self._tx_queue: asyncio.Queue[bytes] | None = None
        self._gate = SmartAnswerGate()
        self._core_tasks: list[asyncio.Task[None]] = []
        self._tx_epoch = 0
        self._tx_inflight = False
        self._response_active = False
        self._response_id = ""
        self._discard_response = False
        # IDs are scoped to this one-shot session, not the wall-clock call label.
        self._committed: set[str] = set()
        self._responses: deque[str] = deque(maxlen=64)
        self._transcribed: deque[str] = deque(maxlen=64)
        self._pending_turn = ""
        self._turn_retry: asyncio.Task[None] | None = None
        self._tool_tasks: set[asyncio.Task[None]] = set()
        self._end_call_task: asyncio.Task[None] | None = None
        self._ending_call = False
        self._farewell_tag = ""
        self._farewell_id: str | None = None
        self._farewell_complete = False
        self._goodbye_done_ev: asyncio.Event | None = None
        # Resolve legacy voice.* routing overrides at call time.
        self._audio_bridge = audio_bridge if audio_bridge is not None else PipeWireAudioBridge(globals().__getitem__).for_call()
        self._audio_stream = audio_stream
        self._audio_stream_factory = audio_stream_factory
        self._ai_delta_buf: str = ""

    def _emit(self, kind: str, **data: Any) -> None:
        ev = {"event": kind, "ts": round(time.time(), 3), "call_id": self.call_id, **data}
        try:
            with self._events_path.open("a", encoding="utf-8") as fp:
                metadata = {k: ev[k] for k in ("event", "ts", "call_id")}
                fp.write(json.dumps(metadata, ensure_ascii=False) + "\n")
        except Exception:
            pass
        if self.on_event:
            try:
                self.on_event(ev)
            except Exception:
                pass

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "call_id": self.call_id,
                "active": self.state in ("connecting", "armed", "live"),
                "state": self.state,
                "gate_state": self.gate_state,
                "target": self.cfg.target,
                "brief": self.cfg.brief,
                "model": self.cfg.model,
                "voice": self.cfg.voice,
                "web_search_enabled": self.cfg.web_search_enabled,
                "search_model": self.cfg.search_model,
                "audio_mode": self.cfg.audio_mode,
                "hfp_active": self.hfp_active,
                "hfp_link_ready": self.hfp_link_ready,
                "caller_rms": round(self.caller_rms, 1),
                "ai_rms": round(self.ai_rms, 1),
                "started_at": self.started_at,
                "ended_at": self.ended_at,
                "end_reason": self.end_reason,
                "summary": self.summary_text,
                "transcript": [{**item, "seq": i + 1} for i, item in enumerate(
                    self.transcript, start=self.transcript.total - len(self.transcript)
                )],
                "searches": list(self.searches),
            }

    def start(self) -> None:
        with self._lock:
            if self.state != "idle" or self._stop_req.is_set():
                raise RuntimeError("Voice session already started")
            self.state = "connecting"
            self._thread = threading.Thread(target=self._run_thread, name=f"voice-{self.call_id}", daemon=True)
        try:
            self._thread.start()
        except Exception:
            with self._lock:
                self.state = "idle"
                self._thread = None
            raise

    def stop(self, reason: str = "stopped_by_user") -> None:
        self.request_stop(reason)

    def request_stop(self, reason: str) -> None:
        with self._lock:
            if self._stop_req.is_set():
                return
            self._stop_req.set()
            if not self.end_reason:
                self.end_reason = reason
        self._signal_worker()

    def _signal_worker(self) -> None:
        loop = self._loop
        if loop and loop.is_running():
            try:
                loop.call_soon_threadsafe(self._wake_worker)
            except RuntimeError:
                if not loop.is_closed():
                    raise

    def _wake_worker(self) -> None:
        # Cancel startup or wake FIRST_COMPLETED. Never close an injected
        # stream concurrently with its start/read/write methods.
        if self._stop_target is not None:
            self._stop_target.cancel()

    def open_gate_now(self, reason: str = "manual") -> bool:
        if self._route_ready() and self._loop and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(self._activate_live(reason), self._loop)
            return True
        return False

    def nudge(self, text: str) -> bool:
        text = text.strip()
        if not text or not self._route_ready() or not (self._loop and self._loop.is_running()):
            return False
        asyncio.run_coroutine_threadsafe(self._async_nudge(text), self._loop)
        return True

    def send_dtmf(self, digits: str) -> bool:
        digits = digits.strip()
        if not digits or not self._route_ready() or not (self._loop and self._loop.is_running()):
            return False
        asyncio.run_coroutine_threadsafe(self._async_dtmf(digits), self._loop)
        return True

    def _run_thread(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            self._stop_target = loop.create_task(self._main())
            loop.run_until_complete(self._stop_target)
        except asyncio.CancelledError:
            with self._lock:
                self.state = "ended" if self._stop_req.is_set() else "error"
                self.ended_at = time.time()
        except Exception as exc:
            with self._lock:
                self.state = "error"
                self.end_reason = str(exc)
                self.ended_at = time.time()
            self._emit("voice_error", error=str(exc))
        finally:
            # The worker is the sole closer, even on partial start or setup failure.
            self._stop_target = None
            self._stop_req.set()
            self._clear_audio()
            # This worker owns its loop. Include child tasks left by failed setup.
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            if self._audio_stream is not None:
                try:
                    loop.run_until_complete(self._audio_stream.close())
                except Exception:
                    self._emit("voice_error", error="Audio stream close failed")
            summary_path = self.run_dir / "call_summary.json"
            try:
                reason = self.end_reason
                if reason not in {"completed", "stopped_by_user", "server_shutdown", "hfp_disconnected"}:
                    reason = "error" if self.state == "error" else "other"
                metadata = {
                    "call_id": self.call_id, "state": self.state, "end_reason": reason,
                    "started_at": self.started_at, "ended_at": self.ended_at,
                    "audio_mode": self.cfg.audio_mode if self.cfg.audio_mode in {"usb", "local", "bluetooth"} else "unknown",
                    "transcript_count": self.transcript.total, "search_count": self.searches.total,
                }
                summary_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            finally:
                loop.close()
                if self.on_closed is not None:
                    self.on_closed()

    def _build_session_update(self) -> dict[str, Any]:
        tools: list[dict[str, Any]] = [
            {
                "type": "function",
                "name": "press_dtmf",
                "description": "Send DTMF phone keypad tones (0-9, *, #, comma for 500ms pause) to navigate IVR menus.",
                "parameters": {
                    "type": "object",
                    "properties": {"digits": {"type": "string", "description": "Digits such as '0', '1', '123#'"}},
                    "required": ["digits"],
                },
            },
            {
                "type": "function",
                "name": "end_call",
                "description": "End the AI voice call session cleanly after completing the task and saying goodbye.",
                "parameters": {
                    "type": "object",
                    "properties": {"summary": {"type": "string", "description": "Brief outcome summary of the call"}},
                    "required": ["summary"],
                },
            },
        ]
        if self.cfg.web_search_enabled:
            tools.insert(
                0,
                {
                    "type": "function",
                    "name": "web_search",
                    "description": "Search the live internet for up-to-date facts, weather, hours, addresses, phone numbers, prices, news, or schedules.",
                    "parameters": {
                        "type": "object",
                        "properties": {"query": {"type": "string", "description": "Concise search query"}},
                        "required": ["query"],
                    },
                },
            )

        transcribe: dict[str, Any] = {"model": "gpt-4o-mini-transcribe"}
        if self.cfg.language in ("zh", "en", "ja", "ko"):
            transcribe["language"] = self.cfg.language

        return {
            "type": "session.update",
            "session": {
                "type": "realtime",
                "output_modalities": ["audio"],
                "instructions": build_call_instructions(
                    self.cfg.brief,
                    web_search_enabled=self.cfg.web_search_enabled,
                    language=self.cfg.language,
                ),
                "audio": {
                    "input": {
                        "format": {"type": "audio/pcm", "rate": SAMPLE_RATE},
                        "transcription": transcribe,
                        "turn_detection": {
                            "type": "semantic_vad",
                            "eagerness": "high",
                            "create_response": True,
                            "interrupt_response": True,
                        },
                    },
                    "output": {
                        "format": {"type": "audio/pcm", "rate": SAMPLE_RATE},
                        "voice": self.cfg.voice or "marin",
                    },
                },
                "tools": tools,
                "tool_choice": "auto",
            },
        }

    def _ws_url(self) -> str:
        base = (self.cfg.base_url or "https://api.openai.com/v1").rstrip("/")
        if base.startswith("https://"):
            ws_base = "wss://" + base[len("https://") :]
        elif base.startswith("http://"):
            ws_base = "ws://" + base[len("http://") :]
        else:
            ws_base = base
        if not ws_base.endswith("/realtime"):
            ws_base = ws_base + "/realtime"
        return f"{ws_base}?model={self.cfg.model}"

    def _transport_open(self) -> bool:
        # A deadline can fire after EOF/failure but before FIRST_COMPLETED wakes.
        return (self._ws is not None and not self._stop_req.is_set()
                and not any(task.done() for task in self._core_tasks))

    async def _send_ws(self, payload: dict[str, Any]) -> None:
        if self._transport_open():
            await self._ws.send(json.dumps(payload))

    async def _main(self) -> None:
        self._emit("voice_status", state="connecting", model=self.cfg.model, audio_mode=self.cfg.audio_mode)
        # The controller may have rolled back the dial while publishing connecting.
        if self._stop_req.is_set():
            with self._lock:
                self.state = "ended"
                self.ended_at = time.time()
            return
        self._tx_queue = asyncio.Queue(maxsize=250)

        if self.cfg.audio_mode == "bluetooth":
            r = await asyncio.to_thread(self._audio_bridge.ensure_route)
            self._observe_route(r)

        if self._stop_req.is_set():
            raise asyncio.CancelledError
        if self._audio_stream is None:
            factory = self._audio_stream_factory
            if factory is None:
                factory = PipeWireAudioStream
            self._audio_stream = factory(self.cfg.audio_mode, self._audio_bridge)
            if self._audio_stream is None:
                raise RuntimeError("Audio stream factory returned no stream")
        await self._audio_stream.start()
        if self._stop_req.is_set():
            raise asyncio.CancelledError

        url = self._ws_url()
        setup_deadline = asyncio.get_running_loop().time() + _SETUP_TIMEOUT_S
        async with websockets.connect(
            url,
            additional_headers={"Authorization": f"Bearer {self.cfg.api_key}"},
            max_size=8 * 1024 * 1024,
            open_timeout=_SETUP_TIMEOUT_S,
            close_timeout=3.0,
        ) as ws:
            self._ws = ws
            try:
                async with asyncio.timeout_at(setup_deadline):
                    created = json.loads(await ws.recv())
                    if created.get("type") != "session.created":
                        raise RuntimeError("Expected session.created during Realtime setup")
                    await self._send_ws(self._build_session_update())
                    while True:
                        msg = json.loads(await ws.recv())
                        if msg.get("type") == "error":
                            raise RuntimeError("Realtime session update failed")
                        if msg.get("type") == "session.updated":
                            break
            except TimeoutError as exc:
                raise RuntimeError("Realtime session setup timed out") from exc

            with self._lock:
                if self._stop_req.is_set():
                    raise asyncio.CancelledError
                self.state = "armed" if self.cfg.wait_for_answer or not self._route_ready() else "live"
                self.gate_state = self.state
            self._emit("voice_status", state=self.state, model=self.cfg.model, web_search=self.cfg.web_search_enabled)

            if self.state == "live" and self.cfg.ai_speak_first:
                await self._async_nudge("通话已经接通，请立刻自然地开口说你的第一句开场白。")

            self._core_tasks = [
                asyncio.create_task(self._ws_recv_loop(), name="ws-recv"),
                asyncio.create_task(self._rx_audio_loop(), name="pw-rx"),
                asyncio.create_task(self._tx_audio_loop(), name="pw-tx"),
            ]
            self._stop_target = self._core_tasks[0]  # WS receiver; let _main unwind the other tasks.
            helper_tasks: list[asyncio.Task[None]] = []
            if self.cfg.audio_mode == "bluetooth":
                helper_tasks.append(asyncio.create_task(self._bt_router_loop(), name="bt-route"))
            if self.check_ui_answered is not None and self.cfg.wait_for_answer:
                helper_tasks.append(asyncio.create_task(self._ui_answer_loop(), name="ui-answer"))

            done, pending = await asyncio.wait(self._core_tasks, return_when=asyncio.FIRST_COMPLETED)
            self._clear_pending_turn()
            if (self._tx_inflight or any(t.cancelled() or t.exception() for t in done)
                    or (self.cfg.audio_mode == "bluetooth" and not self._stop_req.is_set())):
                # Unexpected transport EOF is not permission to hang up the phone.
                self._farewell_complete = False
            for t in list(pending) + helper_tasks:
                t.cancel()
            await asyncio.gather(*pending, *helper_tasks, return_exceptions=True)
            errors = [t.exception() for t in done if not t.cancelled()]
            stopping = self._stop_req.is_set()
            await self._finish_tools()
            for exc in errors:
                if exc and not stopping:
                    raise exc

        with self._lock:
            if self.state != "error":
                self.state = "ended"
                if not self.end_reason:
                    self.end_reason = "completed"
                self.ended_at = time.time()
        self._emit("voice_ended", reason=self.end_reason, summary=self.summary_text)
