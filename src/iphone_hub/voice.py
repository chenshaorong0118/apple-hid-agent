from __future__ import annotations

import asyncio
import base64
import json
import math
import os
import re
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import numpy as np
import websockets
from openai import OpenAI

from .bt_audio import FROM_PHONE_SINK, TO_PHONE_SINK, ensure_hfp_routing, inspect_pipewire_hfp

SAMPLE_RATE = 24000
FRAME_MS = 20
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000  # 480 samples
FRAME_BYTES = FRAME_SAMPLES * 2  # 960 bytes (s16le mono)

DTMF_FREQS: dict[str, tuple[float, float]] = {
    "1": (697.0, 1209.0), "2": (697.0, 1336.0), "3": (697.0, 1477.0), "A": (697.0, 1633.0),
    "4": (770.0, 1209.0), "5": (770.0, 1336.0), "6": (770.0, 1477.0), "B": (770.0, 1633.0),
    "7": (852.0, 1209.0), "8": (852.0, 1336.0), "9": (852.0, 1477.0), "C": (852.0, 1633.0),
    "*": (941.0, 1209.0), "0": (941.0, 1336.0), "#": (941.0, 1477.0), "D": (941.0, 1633.0),
}


def pcm16_rms(pcm: bytes) -> float:
    if len(pcm) < 2:
        return 0.0
    arr = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
    if arr.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(arr * arr)))


def is_narrowband_ringback(pcm: bytes) -> bool:
    """Detect pure single/dual-tone telephone ringback (e.g. 450Hz CN / 440+480Hz US) vs broadband speech."""
    if len(pcm) < 512:
        return False
    arr = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
    spec = np.abs(np.fft.rfft(arr * np.hanning(len(arr))))
    if spec.size < 16:
        return False
    # Look at 250Hz..3400Hz telephone band
    freqs = np.fft.rfftfreq(len(arr), d=1.0 / SAMPLE_RATE)
    mask = (freqs >= 250.0) & (freqs <= 3400.0)
    band = spec[mask]
    if band.size < 8:
        return False
    total = float(np.sum(band)) + 1e-6
    # Top 3 bins concentration: pure ringback tone concentrates >62% energy in <=3 bins around 400-520Hz
    top3 = float(np.sum(np.sort(band)[-3:]))
    peak_freq = float(freqs[mask][int(np.argmax(band))])
    return (top3 / total) > 0.62 and (360.0 <= peak_freq <= 540.0)


def generate_dtmf_pcm24(digits: str, tone_ms: int = 120, gap_ms: int = 70, amplitude: float = 0.35) -> bytes:
    """Synthesize ITU-T Q.23 DTMF tones at 24kHz mono PCM16."""
    chunks: list[np.ndarray] = []
    tone_n = int(SAMPLE_RATE * tone_ms / 1000)
    gap_n = int(SAMPLE_RATE * gap_ms / 1000)
    pause_n = int(SAMPLE_RATE * 500 / 1000)
    t = np.arange(tone_n, dtype=np.float32) / float(SAMPLE_RATE)
    # 5ms cosine fade in/out to avoid click artifacts
    fade = min(120, tone_n // 4)
    env = np.ones(tone_n, dtype=np.float32)
    if fade > 0:
        ramp = 0.5 * (1.0 - np.cos(np.linspace(0.0, math.pi, fade, dtype=np.float32)))
        env[:fade] = ramp
        env[-fade:] = ramp[::-1]

    for ch in digits.upper():
        if ch == ",":
            chunks.append(np.zeros(pause_n, dtype=np.int16))
            continue
        pair = DTMF_FREQS.get(ch)
        if not pair:
            continue
        f1, f2 = pair
        sig = 0.5 * (np.sin(2.0 * math.pi * f1 * t) + np.sin(2.0 * math.pi * f2 * t)) * env * amplitude * 32767.0
        chunks.append(np.clip(sig, -32767, 32767).astype(np.int16))
        chunks.append(np.zeros(gap_n, dtype=np.int16))

    if not chunks:
        return b""
    return np.concatenate(chunks).tobytes()


class SmartAnswerGate:
    """Filters telephone ringback tones & silence until real human speech is detected."""

    def __init__(self, rms_threshold: float = 200.0, hold_frames: int = 8, preroll_frames: int = 30) -> None:
        self.rms_threshold = rms_threshold
        self.hold_frames = hold_frames  # 8 * 20ms = 160ms sustained non-ringback speech
        self._preroll: deque[bytes] = deque(maxlen=preroll_frames)
        self._speech_streak = 0
        self._ring_buf = bytearray()

    def reset(self) -> None:
        self._preroll.clear()
        self._speech_streak = 0
        self._ring_buf.clear()

    def feed(self, frame20ms: bytes) -> str | None:
        self._preroll.append(frame20ms)
        rms = pcm16_rms(frame20ms)
        if rms < self.rms_threshold:
            self._speech_streak = max(0, self._speech_streak - 1)
            return None

        self._ring_buf.extend(frame20ms)
        if len(self._ring_buf) > FRAME_BYTES * 5:
            del self._ring_buf[: len(self._ring_buf) - FRAME_BYTES * 5]

        if len(self._ring_buf) >= FRAME_BYTES * 3 and is_narrowband_ringback(bytes(self._ring_buf)):
            self._speech_streak = 0
            return None

        self._speech_streak += 1
        if self._speech_streak >= self.hold_frames:
            return f"speech_detected (rms={rms:.0f})"
        return None

    def take_preroll(self) -> bytes:
        data = b"".join(self._preroll)
        self._preroll.clear()
        return data


def perform_web_search(
    query: str,
    *,
    api_key: str,
    base_url: str = "",
    model: str = "gpt-6-luna",
) -> dict[str, Any]:
    """Run live OpenAI Responses API web_search and return concise spoken-friendly facts."""
    t0 = time.perf_counter()
    client = OpenAI(api_key=api_key, base_url=base_url or "https://api.openai.com/v1")
    resp = client.responses.create(
        model=model,
        tools=[{"type": "web_search"}],
        input=(
            f"请实时联网搜索并简洁准确地回答以下问题（供电话语音口头转述，不要使用 Markdown 链接或复杂排版，控制在 200 字以内）：\n{query}"
        ),
    )
    text = (getattr(resp, "output_text", "") or "").strip()
    # Strip markdown links/URLs so voice model never reads raw URLs aloud on a phone call
    text = re.sub(r"\(\[([^\]]+)\]\(https?://[^)]+\)\)", "", text)
    text = re.sub(r"\[([^\]]+)\]\(https?://[^)]+\)", r"\1", text)
    text = re.sub(r"https?://\S+", "", text).strip()
    ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return {"ok": bool(text), "query": query, "answer": text or "未搜索到明确结果", "ms": ms, "model": model}


def build_call_instructions(brief: str, *, web_search_enabled: bool = True, language: str = "zh") -> str:
    search_rule = (
        "- 你已配备实时联网搜索工具 `web_search`。只要对方问到实时信息（天气、时间、营业时间、电话、地址、价格、新闻、航班车次等）或你不确定的事实，先用一句自然的口语告知对方（例如“稍等一下，我帮您查一下”），然后立刻调用 `web_search`，拿到结果后简洁口语化地转述。\n"
        if web_search_enabled
        else ""
    )
    lang_hint = "默认使用自然、礼貌、简洁的中文口语沟通（对方说英文则切换英文）。" if language == "zh" else "Speak concisely and naturally in the caller's language."
    return (
        "你是一个通过蓝牙通话链路接入真实电话的 AI 语音助手。\n"
        f"本次通话任务：{brief}\n\n"
        "通话规则：\n"
        f"- {lang_hint}\n"
        "- 每次发言尽量简短自然（1–2 句话），像真人打电话一样，不要念 Markdown、项目符号或网址。\n"
        f"{search_rule}"
        "- 如遇语音导航（如“按 0 转人工”），可调用 `press_dtmf` 发送按键音。\n"
        "- 当任务完成并向对方礼貌告别后，调用 `end_call` 结束本次 AI 语音会话并总结通话结果。\n"
    )


@dataclass
class VoiceCallConfig:
    brief: str
    api_key: str
    base_url: str = ""
    model: str = "gpt-realtime-2.1"
    voice: str = "marin"
    language: str = "zh"
    web_search_enabled: bool = True
    search_model: str = "gpt-6-luna"
    audio_mode: str = "bluetooth"  # bluetooth | local | usb
    wait_for_answer: bool = True
    ai_speak_first: bool = True
    target: str = ""
    runs_dir: Path = Path("runs")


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
        check_ui_answered: Callable[[], str | None] | None = None,
    ) -> None:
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
        self._lock = threading.Lock()

        self.state: str = "idle"  # idle | connecting | armed | live | ended | error
        self.gate_state: str = "armed" if cfg.wait_for_answer else "live"
        self.hfp_active: bool | None = None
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
        self._rx_proc: asyncio.subprocess.Process | None = None
        self._tx_proc: asyncio.subprocess.Process | None = None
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
        self._stop_req.set()
        if self._loop and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(self._async_stop(reason), self._loop)

    def open_gate_now(self, reason: str = "manual") -> bool:
        if self._loop and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(self._activate_live(reason), self._loop)
            return True
        return False

    def nudge(self, text: str) -> bool:
        text = text.strip()
        if not text or not (self._loop and self._loop.is_running()):
            return False
        asyncio.run_coroutine_threadsafe(self._async_nudge(text), self._loop)
        return True

    def send_dtmf(self, digits: str) -> bool:
        digits = digits.strip()
        if not digits or not (self._loop and self._loop.is_running()):
            return False
        asyncio.run_coroutine_threadsafe(self._async_dtmf(digits), self._loop)
        return True

    def _run_thread(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._main())
        except Exception as exc:
            with self._lock:
                self.state = "error"
                self.end_reason = str(exc)
                self.ended_at = time.time()
            self._emit("voice_error", error=str(exc))
        finally:
            try:
                loop.run_until_complete(self._cleanup_procs())
            except Exception:
                pass
            summary_path = self.run_dir / "call_summary.json"
            try:
                summary_path.write_text(json.dumps(self.snapshot(), ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass
            loop.close()

    def _pw_env(self) -> dict[str, str]:
        env = dict(os.environ)
        if "XDG_RUNTIME_DIR" not in env:
            env["XDG_RUNTIME_DIR"] = f"/run/user/{os.getuid()}"
        return env

    def _resolve_pw_targets(self) -> tuple[list[str], list[str]]:
        base_rx = ["pw-cat", "--record", "--raw", "--rate", str(SAMPLE_RATE), "--channels", "1", "--format", "s16", "--latency", "20ms"]
        base_tx = ["pw-cat", "--playback", "--raw", "--rate", str(SAMPLE_RATE), "--channels", "1", "--format", "s16", "--latency", "20ms"]

        mode = self.cfg.audio_mode.lower()
        if mode == "bluetooth":
            rx = base_rx + ["--target", FROM_PHONE_SINK, "-P", '{ stream.capture.sink=true node.name="iphone-hub-rx" }', "-"]
            tx = base_tx + ["--target", TO_PHONE_SINK, "-P", '{ node.name="iphone-hub-tx" }', "-"]
            return rx, tx
        if mode == "usb":
            pw = inspect_pipewire_hfp()
            src = pw["usb_sources"][0]["name"] if pw["usb_sources"] else None
            snk = pw["usb_sinks"][0]["name"] if pw["usb_sinks"] else None
            rx = base_rx + (["--target", src] if src else []) + ["-P", '{ node.name="iphone-hub-rx" }', "-"]
            tx = base_tx + (["--target", snk] if snk else []) + ["-P", '{ node.name="iphone-hub-tx" }', "-"]
            return rx, tx
        # local mic + speaker test mode
        rx = base_rx + ["-P", '{ node.name="iphone-hub-rx" }', "-"]
        tx = base_tx + ["-P", '{ node.name="iphone-hub-tx" }', "-"]
        return rx, tx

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
            r = await asyncio.to_thread(ensure_hfp_routing)
            self.hfp_active = r.get("hfp_call_active")
            self._emit("bt_route", **r)

        rx_cmd, tx_cmd = self._resolve_pw_targets()
        env = self._pw_env()
        self._rx_proc = await asyncio.create_subprocess_exec(
            *rx_cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=env
        )
        self._tx_proc = await asyncio.create_subprocess_exec(
            *tx_cmd, stdin=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=env
        )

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
                self.state = "armed" if self.cfg.wait_for_answer else "live"
                self.gate_state = self.state
            self._emit("voice_status", state=self.state, model=self.cfg.model, web_search=self.cfg.web_search_enabled)

            if not self.cfg.wait_for_answer and self.cfg.ai_speak_first:
                await self._async_nudge("通话已经接通，请立刻自然地开口说你的第一句开场白。")

            core_tasks = [
                asyncio.create_task(self._ws_recv_loop(), name="ws-recv"),
                asyncio.create_task(self._rx_audio_loop(), name="pw-rx"),
                asyncio.create_task(self._tx_audio_loop(), name="pw-tx"),
            ]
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

    async def _bt_router_loop(self) -> None:
        while not self._stop_req.is_set():
            res = await asyncio.to_thread(ensure_hfp_routing)
            active = res.get("hfp_call_active")
            if active != self.hfp_active or res.get("actions"):
                self.hfp_active = active
                self._emit("bt_route", **res)
            await asyncio.sleep(0.75)

    async def _ui_answer_loop(self) -> None:
        """Fast (<35ms) top-center call timer detector (00:00 / 00:01) to open gate immediately on pickup."""
        while not self._stop_req.is_set() and self.gate_state == "armed":
            if self.hfp_active or self.cfg.audio_mode != "bluetooth":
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
            if self.gate_state == "live":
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
        assert self._rx_proc is not None and self._rx_proc.stdout is not None
        while not self._stop_req.is_set():
            chunk = await self._rx_proc.stdout.read(FRAME_BYTES)
            if not chunk:
                if self._stop_req.is_set():
                    return
                raise RuntimeError("pw-cat RX: unexpected EOF")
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
        assert self._tx_proc is not None and self._tx_proc.stdin is not None
        assert self._tx_queue is not None
        while not self._stop_req.is_set():
            pcm = await self._tx_queue.get()
            if not pcm:
                continue
            self.ai_rms = pcm16_rms(pcm)
            try:
                self._tx_proc.stdin.write(pcm)
                await self._tx_proc.stdin.drain()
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
        if self._tx_queue is None or not pcm:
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
            if self._ending_call:
                return
            summary = str(args.get("summary", "")).strip()
            with self._lock:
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
        if self._ws is None:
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
        await self._cleanup_procs()

    async def _cleanup_procs(self) -> None:
        for proc in (self._rx_proc, self._tx_proc):
            if proc is not None and proc.returncode is None:
                try:
                    proc.terminate()
                    await asyncio.wait_for(proc.wait(), timeout=1.5)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
        self._rx_proc = None
        self._tx_proc = None
