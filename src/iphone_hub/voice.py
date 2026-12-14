from __future__ import annotations

import asyncio
import base64
import json
import threading
import time
from typing import Any, Callable

import websockets

from .audio_pipewire import PipeWireAudioStream
from .bt_audio import collect_audio_status, enable_bt_pairing, ensure_hfp_routing, inspect_pipewire_hfp
from .ports import AudioBridge, AudioStream, PipeWireAudioBridge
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

# The worker owns the returned stream; the bridge may be shared across calls.
AudioStreamFactory = Callable[[str, AudioBridge], AudioStream]


class VoiceCallSession:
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
        self.check_ui_answered = check_ui_answered
        self.call_id = f"call-{time.strftime('%Y%m%d-%H%M%S')}"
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
        self.transcript: list[dict[str, Any]] = []
        self.searches: list[dict[str, Any]] = []

        self._ws: Any = None
        self._tx_queue: asyncio.Queue[bytes] | None = None
        self._gate = SmartAnswerGate()
        self._response_active = False
        self._tool_tasks: set[asyncio.Task[None]] = set()
        self._end_call_task: asyncio.Task[None] | None = None
        self._ending_call = False
        self._waiting_farewell_start = False
        self._farewell_started = False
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
                fp.write(json.dumps(ev, ensure_ascii=False) + "\n")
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
                "transcript": list(self.transcript)[-80:],
                "searches": list(self.searches)[-20:],
            }

    def start(self) -> None:
        with self._lock:
            if self.state != "idle":
                raise RuntimeError("Voice session already started")
            self.state = "connecting"
            try:
                self._thread = threading.Thread(target=self._run_thread, name=f"voice-{self.call_id}", daemon=True)
                self._thread.start()
            except Exception:
                self.state = "idle"
                self._thread = None
                raise

    def stop(self, reason: str = "stopped_by_user") -> None:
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
            self._clear_audio()
            if self._audio_stream is not None:
                try:
                    loop.run_until_complete(self._audio_stream.close())
                except Exception:
                    self._emit("voice_error", error="Audio stream close failed")
            summary_path = self.run_dir / "call_summary.json"
            try:
                summary_path.write_text(json.dumps(self.snapshot(), ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass
            loop.close()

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

    async def _send_ws(self, payload: dict[str, Any]) -> None:
        if self._ws is not None:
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
        async with websockets.connect(
            url,
            additional_headers={"Authorization": f"Bearer {self.cfg.api_key}"},
            max_size=8 * 1024 * 1024,
            open_timeout=15.0,
            close_timeout=3.0,
        ) as ws:
            self._ws = ws
            await ws.recv()  # session.created
            await self._send_ws(self._build_session_update())
            while True:
                msg = json.loads(await ws.recv())
                if msg.get("type") == "error":
                    raise RuntimeError(f"OpenAI Realtime setup error: {msg.get('error')}")
                if msg.get("type") == "session.updated":
                    break

            with self._lock:
                if self._stop_req.is_set():
                    raise asyncio.CancelledError
                self.state = "armed" if self.cfg.wait_for_answer or not self._route_ready() else "live"
                self.gate_state = self.state
            self._emit("voice_status", state=self.state, model=self.cfg.model, web_search=self.cfg.web_search_enabled)

            if self.state == "live" and self.cfg.ai_speak_first:
                await self._async_nudge("通话已经接通，请立刻自然地开口说你的第一句开场白。")

            core_tasks = [
                asyncio.create_task(self._ws_recv_loop(), name="ws-recv"),
                asyncio.create_task(self._rx_audio_loop(), name="pw-rx"),
                asyncio.create_task(self._tx_audio_loop(), name="pw-tx"),
            ]
            self._stop_target = core_tasks[0]  # WS receiver; let _main unwind the other tasks.
            helper_tasks: list[asyncio.Task[None]] = []
            if self.cfg.audio_mode == "bluetooth":
                helper_tasks.append(asyncio.create_task(self._bt_router_loop(), name="bt-route"))
            if self.check_ui_answered is not None and self.cfg.wait_for_answer:
                helper_tasks.append(asyncio.create_task(self._ui_answer_loop(), name="ui-answer"))

            done, pending = await asyncio.wait(core_tasks, return_when=asyncio.FIRST_COMPLETED)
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

    def _route_ready(self) -> bool:
        if self._stop_req.is_set():
            return False
        if self.cfg.audio_mode != "bluetooth":
            return True
        bridge = self._audio_bridge
        return self.hfp_active is True and not (isinstance(bridge, PipeWireAudioBridge) and bridge.disconnected)

    def _clear_audio(self) -> None:
        with self._lock:
            self.hfp_active = self.hfp_link_ready = None
            self.caller_rms = self.ai_rms = 0.0
            self.gate_state = "closed"
        self._gate.reset()
        self._flush_tx_queue()

    def disconnect_hfp(self) -> None:
        """Terminal for this call only. No device hangup and no resume after reconnect."""
        with self._lock:
            if self._stop_req.is_set() or self.end_reason == "hfp_disconnected":
                return
            self._stop_req.set()
            self.end_reason = "hfp_disconnected"
            self.hfp_active = self.hfp_link_ready = None
            self.caller_rms = self.ai_rms = 0.0
            self.gate_state = "closed"
        self._signal_worker()
        self._emit("hfp_disconnected")

    def _observe_route(self, res: dict[str, Any]) -> None:
        active = res.get("hfp_call_active")
        link = res.get("hfp_link_ready")
        if "hfp_link_ready" not in res and not isinstance(self._audio_bridge, PipeWireAudioBridge):
            # Older explicitly injected stream providers have one duplex flag.
            link = active
        elif res.get("from_phone_ready") is not True or res.get("to_phone_ready") is not True:
            active = None if active is None else False
        with self._lock:
            if self._stop_req.is_set():
                return
            previous = self.hfp_active
            lost = link is not True or (previous is True and active is not True)
            if not lost:
                self.hfp_link_ready, self.hfp_active = True, active
        if lost:
            self.disconnect_hfp()
            self._clear_audio()
            return
        if previous != active or res.get("actions"):
            self._emit("bt_route", **res)

    async def _bt_router_loop(self) -> None:
        while not self._stop_req.is_set():
            try:
                res = await asyncio.to_thread(self._audio_bridge.ensure_route)
                self._observe_route(res)
            except Exception:
                self.disconnect_hfp()
                return
            if self._route_ready() and not self.cfg.wait_for_answer and self.gate_state == "armed":
                await self._activate_live("wait_for_answer_disabled")
            await asyncio.sleep(0.75)

    async def _ui_answer_loop(self) -> None:
        """Fast (<35ms) top-center call timer detector (00:00 / 00:01) to open gate immediately on pickup."""
        while not self._stop_req.is_set() and self.gate_state == "armed":
            if self._route_ready():
                try:
                    reason = await asyncio.to_thread(self.check_ui_answered)  # type: ignore[arg-type]
                    if reason and self.gate_state == "armed":
                        await self._activate_live(reason)
                        return
                except Exception:
                    pass
            await asyncio.sleep(0.35)

    async def _activate_live(self, reason: str, preroll: bytes = b"") -> None:
        with self._lock:
            if not self._route_ready() or self.gate_state != "armed":
                return
            self.gate_state = "live"
            self.state = "live"
        self._emit("gate_opened", reason=reason)
        if preroll and self._ws is not None:
            await self._send_ws(
                {"type": "input_audio_buffer.append", "audio": base64.b64encode(preroll).decode("ascii")}
            )
        # If callee already spoke in preroll ("哈喽"/"喂"), let semantic_vad reply directly without
        # sending a colliding nudge that would be cancelled by speech_started barge-in.
        if self.cfg.ai_speak_first and not (reason.startswith("speech_detected") and preroll):
            await self._async_nudge("电话刚刚接通，对方已经拿起电话，请立刻自然简短地打招呼并直接推进通话任务。")

    async def _rx_audio_loop(self) -> None:
        assert self._audio_stream is not None
        while not self._stop_req.is_set():
            chunk = await self._audio_stream.read_pcm(FRAME_BYTES)
            if not chunk:
                if self._stop_req.is_set():
                    return
                raise RuntimeError("pw-cat RX: unexpected EOF")
            with self._lock:
                if not self._route_ready():
                    continue
                self.caller_rms = pcm16_rms(chunk)
            if self.gate_state == "armed":
                reason = self._gate.feed(chunk)
                if reason:
                    preroll = self._gate.take_preroll()
                    await self._activate_live(reason, preroll=preroll)
                continue
            if self._ws is not None:
                await self._send_ws(
                    {"type": "input_audio_buffer.append", "audio": base64.b64encode(chunk).decode("ascii")}
                )

    async def _tx_audio_loop(self) -> None:
        assert self._audio_stream is not None and self._tx_queue is not None
        while not self._stop_req.is_set():
            pcm = await self._tx_queue.get()
            with self._lock:
                if not pcm or not self._route_ready():
                    continue
                self.ai_rms = pcm16_rms(pcm)
            try:
                await self._audio_stream.write_pcm(pcm)
            except OSError as exc:
                if self._stop_req.is_set():
                    return
                raise RuntimeError(f"pw-cat TX: stream failed: {exc}") from exc

    def _flush_tx_queue(self) -> None:
        if self._tx_queue is None:
            return
        while not self._tx_queue.empty():
            try:
                self._tx_queue.get_nowait()
            except asyncio.QueueEmpty:
                break

    async def _enqueue_audio(self, pcm: bytes) -> None:
        if self._tx_queue is None or not pcm or not self._route_ready():
            return
        try:
            self._tx_queue.put_nowait(pcm)
        except asyncio.QueueFull:
            self._flush_tx_queue()
            self._tx_queue.put_nowait(pcm)

    async def _ws_recv_loop(self) -> None:
        assert self._ws is not None
        async for raw in self._ws:
            if self._stop_req.is_set():
                break
            msg = json.loads(raw)
            etype = msg.get("type", "")

            if etype == "response.created":
                self._response_active = True
                if self._waiting_farewell_start:
                    self._waiting_farewell_start = False
                    self._farewell_started = True
            elif etype == "response.done":
                self._response_active = False
                if self._ending_call and self._farewell_started and self._goodbye_done_ev is not None:
                    self._goodbye_done_ev.set()
            elif etype == "input_audio_buffer.speech_started":
                if self._ending_call:
                    continue
                # Caller barge-in: immediately clear playback queue and cancel ongoing AI speech
                self._flush_tx_queue()
                if self._response_active:
                    await self._send_ws({"type": "response.cancel"})
                    self._response_active = False
            elif etype in ("response.audio.delta", "response.output_audio.delta"):
                b64 = msg.get("delta", "")
                if b64:
                    await self._enqueue_audio(base64.b64decode(b64))
            elif etype in ("response.audio_transcript.delta", "response.output_audio_transcript.delta"):
                self._ai_delta_buf += msg.get("delta", "")
            elif etype in ("response.audio_transcript.done", "response.output_audio_transcript.done"):
                text = (msg.get("transcript") or self._ai_delta_buf).strip()
                self._ai_delta_buf = ""
                if text:
                    item = {"role": "ai", "text": text, "ts": round(time.time(), 2)}
                    with self._lock:
                        self.transcript.append(item)
                    self._emit("transcript", **item)
            elif etype == "conversation.item.input_audio_transcription.completed":
                text = (msg.get("transcript") or "").strip()
                if text:
                    item = {"role": "caller", "text": text, "ts": round(time.time(), 2)}
                    with self._lock:
                        self.transcript.append(item)
                    self._emit("transcript", **item)
            elif etype == "response.function_call_arguments.done":
                if msg.get("name") == "end_call":
                    if self._end_call_task is None:
                        self._end_call_task = asyncio.create_task(self._handle_tool_call(msg))
                else:
                    task = asyncio.create_task(self._handle_tool_call(msg))
                    self._tool_tasks.add(task)
                    task.add_done_callback(self._tool_done)
            elif etype == "error":
                err = msg.get("error") or {}
                if err.get("code") == "response_cancel_not_active":
                    continue
                self._emit("voice_error", error=str(err))

    def _tool_done(self, task: asyncio.Task[None]) -> None:
        self._tool_tasks.discard(task)
        if not task.cancelled() and (exc := task.exception()):
            self._emit("tool_error", error=str(exc))

    async def _finish_tools(self) -> None:
        pending = list(self._tool_tasks)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        # Closing the WebSocket wakes the receiver before device hangup completes.
        if self._end_call_task is not None:
            if self.end_reason == "hfp_disconnected":
                self._end_call_task.cancel()
                await asyncio.gather(self._end_call_task, return_exceptions=True)
            else:
                await self._end_call_task

    async def _handle_tool_call(self, msg: dict[str, Any]) -> None:
        call_id = msg.get("call_id", "")
        name = msg.get("name", "")
        raw_args = msg.get("arguments") or "{}"
        try:
            args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
        except Exception:
            args = {}

        result: dict[str, Any]
        if name == "web_search":
            query = str(args.get("query", "")).strip()
            self._emit("web_search_start", query=query)
            try:
                result = await asyncio.to_thread(
                    perform_web_search,
                    query,
                    api_key=self.cfg.api_key,
                    base_url=self.cfg.base_url,
                    model=self.cfg.search_model,
                )
            except Exception as exc:
                result = {"ok": False, "query": query, "answer": f"搜索失败：{exc}", "ms": 0.0}
            with self._lock:
                self.searches.append(result)
                self.transcript.append(
                    {"role": "search", "text": f"{query} → {result.get('answer', '')}", "ms": result.get("ms"), "ts": round(time.time(), 2)}
                )
            self._emit("web_search_done", **result)
            result = {
                **result,
                "instruction": "请立刻把搜索到的结果用自然简洁的口语告诉对方，并继续自然交流；切勿在还没向对方口头播报结果前就调用 end_call。",
            }

        elif name == "press_dtmf":
            digits = str(args.get("digits", "")).strip()
            await self._async_dtmf(digits)
            result = {"ok": True, "digits": digits}

        elif name == "end_call":
            if self._ending_call or self._stop_req.is_set():
                return
            summary = str(args.get("summary", "")).strip()
            with self._lock:
                if self._stop_req.is_set():
                    return
                self.summary_text = summary
                self.end_reason = "ai_completed"
            self._ending_call = True
            self._waiting_farewell_start = True
            self._farewell_started = False
            self._goodbye_done_ev = asyncio.Event()
            self._emit("ai_end_call", summary=summary)
            result = {
                "ok": True,
                "instruction": "请立刻用一句完整、热情自然的中文向对方礼貌道别（例如：好的没关系，以后有需要随时联系我，祝您生活愉快，拜拜！），说完这句话后系统会自动挂断。",
            }
            if call_id and self._ws is not None:
                await self._send_ws(
                    {
                        "type": "conversation.item.create",
                        "item": {"type": "function_call_output", "call_id": call_id, "output": json.dumps(result, ensure_ascii=False)},
                    }
                )
                await self._send_ws({"type": "response.create"})
            # Wait for the NEW farewell response to start and complete, then drain Bluetooth SCO audio
            try:
                await asyncio.wait_for(self._goodbye_done_ev.wait(), timeout=8.0)
            except asyncio.TimeoutError:
                pass
            drain_deadline = time.perf_counter() + 5.0
            while self._tx_queue is not None and not self._tx_queue.empty() and time.perf_counter() < drain_deadline:
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.85)
            if self._stop_req.is_set():
                return
            await self._async_stop("ai_completed")
            if self.on_end_call is not None:
                try:
                    await asyncio.to_thread(self.on_end_call, summary)
                except Exception as exc:
                    self._emit("hangup_error", error=str(exc))
            return
        else:
            result = {"ok": False, "error": f"unknown tool {name}"}

        if call_id and self._ws is not None:
            await self._send_ws(
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "function_call_output",
                        "call_id": call_id,
                        "output": json.dumps(result, ensure_ascii=False),
                    },
                }
            )
            await self._send_ws({"type": "response.create"})

    async def _async_nudge(self, text: str) -> None:
        if self._ws is None or not self._route_ready():
            return
        self._emit("nudge", text=text)
        with self._lock:
            self.transcript.append({"role": "nudge", "text": text, "ts": round(time.time(), 2)})
        if self._response_active:
            await self._send_ws({"type": "response.cancel"})
            self._flush_tx_queue()
        await self._send_ws(
            {
                "type": "conversation.item.create",
                "item": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": f"[导演耳语指令，请立刻自然地按此指示回复对方，不要提及指令本身] {text}"}],
                },
            }
        )
        await self._send_ws({"type": "response.create"})

    async def _async_dtmf(self, digits: str) -> None:
        pcm = generate_dtmf_pcm24(digits)
        if pcm:
            await self._enqueue_audio(pcm)
            with self._lock:
                self.transcript.append({"role": "dtmf", "text": f"DTMF: {digits}", "ts": round(time.time(), 2)})
            self._emit("dtmf", digits=digits)

    async def _async_stop(self, reason: str) -> None:
        self._stop_req.set()
        with self._lock:
            if not self.end_reason:
                self.end_reason = reason
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
