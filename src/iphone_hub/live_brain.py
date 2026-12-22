"""Validate action proposals from task-scoped Live and grid clients."""

from __future__ import annotations

import base64
import json
import time
from http.client import HTTPException

import cv2
import numpy as np
from openai import OpenAI
from websockets.exceptions import ConnectionClosed, InvalidHandshake

from .brain import BrainReply, ParsedAction, VISION_SYSTEM_PROMPT
from .config import Config, resolve_openai_grid
from .manual_control import valid_text
from .provider_http import GeminiContent, endpoint, validate_model
from .screen import draw_coord_grid, encode_jpeg
from .text_live import Gemini

KINDS = ("tap", "swipe", "type", "key", "home", "back", "wait_keyboard", "wait_change", "done", "fail")
POINTS = ("x", "y", "x1", "y1", "x2", "y2")
FIELDS = {
    **{k: {"type": "INTEGER"} for k in POINTS},
    "text": {"type": "STRING", "description": "Text, key combo, final answer or failure reason"},
    "label": {"type": "STRING", "description": "Visible target or intended effect"},
}
STEP = {"type": "OBJECT", "properties": {
    "action": {"type": "STRING", "enum": list(KINDS)}, **FIELDS}, "required": ["action"]}
TOOL = {"name": "propose", "description": "One action or a conditional input sequence",
        "parameters": {"type": "OBJECT", "properties": {
            "action": {"type": "STRING", "enum": [*KINDS, "sequence"]}, **FIELDS,
            "steps": {"type": "ARRAY", "items": STEP}}, "required": ["action"]}}


def _step(d: object) -> ParsedAction:
    if not isinstance(d, dict) or d.get("action") not in KINDS:
        raise ValueError("Invalid action")
    kind = d["action"]
    coords = POINTS[:2] if kind == "tap" else POINTS[2:] if kind == "swipe" else ()
    args: dict[str, object] = {}
    for k in coords:
        v = d.get(k)
        if type(v) is not int or not 0 <= v <= 1000:
            raise ValueError("Bad coordinate")
        args[k] = v
    if kind == "swipe" and (args["x1"], args["y1"]) == (args["x2"], args["y2"]):
        raise ValueError("Swipe has no movement")
    label = d.get("label", "")
    if not isinstance(label, str) or (kind == "tap" and not label.strip()):
        raise ValueError("Missing target label")
    text = d.get("text", "")
    if not isinstance(text, str) or len(text) > 512 or any(ord(c) < 32 for c in text):
        raise ValueError("Invalid text")
    if kind == "type" and not valid_text(text):
        raise ValueError("Invalid text for HID type (1-128 UTF-16 units, single line)")
    if kind == "key" and text not in ("enter", "cmd+space"):
        raise ValueError("Invalid key")
    field = {"type": "text", "key": "combo", "done": "answer", "fail": "reason"}.get(kind)
    if field:
        args[field] = text
    if kind == "type" and d.get("empty_focused_search") is True:
        args["empty_focused_search"] = True
    if kind.startswith("wait_"):
        args["seconds"] = 1.5
    raw = " ".join([kind, *map(str, args.values()), label]).strip()
    return ParsedAction(kind, raw, {**args, "label": label})


def actions(proposal: object) -> list[ParsedAction]:
    if not isinstance(proposal, dict):
        raise ValueError("No proposal")
    if proposal.get("action") != "sequence":
        if proposal.get("steps", []) != []:
            raise ValueError("Unexpected extra steps")
        return [_step(proposal)]
    steps = proposal.get("steps")
    if not isinstance(steps, list) or not 2 <= len(steps) <= 4:
        raise ValueError("Invalid sequence length")
    batch = [_step(d) for d in steps]
    kinds = [a.kind for a in batch]
    if kinds not in (["tap", "wait_change"], ["tap", "wait_keyboard", "type"],
                     ["tap", "wait_keyboard", "type", "key"]):
        raise ValueError("Unsafe sequence")
    if kinds[-1] == "key" and batch[-1].args["combo"] != "enter":
        raise ValueError("Invalid final key")
    return batch


def instruction(goal: str, history: list[str]) -> str:
    return json.dumps({"goal": goal, "recent_results": history[-5:]}, ensure_ascii=False)


class _GridBrain:
    grid_ms = 0.0

    def grid(self, jpeg_bytes: bytes) -> bytes:
        img = cv2.imdecode(np.frombuffer(jpeg_bytes, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError("Bad input image")
        t = time.perf_counter()
        grid = draw_coord_grid(img)
        self.grid_ms = (time.perf_counter()-t)*1000
        return encode_jpeg(grid)


class GeminiFlashGridBrain(GeminiContent, _GridBrain):
    def __init__(self, cfg: Config) -> None:
        super().__init__(cfg, timeout=12)
        validate_model(cfg.flash_grid_model)
        self.model = cfg.flash_grid_model

    def decide(self, *, goal: str, history: list[str], jpeg_bytes: bytes, **kwargs: object) -> BrainReply:
        start = time.perf_counter()
        grid_jpeg = self.grid(jpeg_bytes)
        parts, prompt, completion = self.generate(
            self.model, VISION_SYSTEM_PROMPT, instruction(goal, history), grid_jpeg, TOOL
        )
        calls = [p["functionCall"] for p in parts if "functionCall" in p]
        if len(calls) != 1 or calls[0]["name"] != "propose":
            raise ValueError("Expected one proposal")
        return BrainReply(self.model, "", "", None, actions(calls[0]["args"]), (time.perf_counter()-start)*1000,
                          prompt, completion, sent_jpeg=grid_jpeg)


def _json_schema(value):
    """Gemini uses uppercase schema types. OpenAI expects lowercase JSON Schema."""
    if isinstance(value, dict):
        return {k: v.lower() if k == "type" and isinstance(v, str) else _json_schema(v)
                for k, v in value.items()}
    return value


class OpenAIGridBrain(_GridBrain):
    def __init__(self, cfg: Config):
        base_url, api_key = resolve_openai_grid(cfg)
        endpoint(base_url)
        if not api_key:
            raise RuntimeError("OPENAI_GRID_API_KEY or OPENAI_API_KEY is required for OpenAI Grid")
        self.model = cfg.openai_grid_model or cfg.fast_model
        self.client = OpenAI(api_key=api_key, base_url=base_url, timeout=30)

    def close(self):
        self.client.close()

    def decide(self, *, goal: str, history: list[str], jpeg_bytes: bytes, **kwargs: object) -> BrainReply:
        start = time.perf_counter()
        grid_jpeg = self.grid(jpeg_bytes)
        image = "data:image/jpeg;base64," + base64.b64encode(grid_jpeg).decode()
        response = self.client.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": VISION_SYSTEM_PROMPT},
                {"role": "user", "content": [
                    {"type": "text", "text": instruction(goal, history)},
                    {"type": "image_url", "image_url": {"url": image}},
                ]},
            ],
            tools=[{"type": "function", "function": _json_schema(TOOL)}],
            tool_choice={"type": "function", "function": {"name": "propose"}},
        )
        calls = response.choices[0].message.tool_calls or []
        if len(calls) != 1 or calls[0].function.name != "propose":
            raise ValueError("Expected one proposal")
        batch = actions(json.loads(calls[0].function.arguments))
        usage = response.usage
        return BrainReply(self.model, "", "", None, batch, (time.perf_counter()-start)*1000,
                          usage.prompt_tokens if usage else 0, usage.completion_tokens if usage else 0,
                          sent_jpeg=grid_jpeg)


class LiveRetry(Exception):
    """A failed observation, never an instruction to replay an input."""

    def __init__(self, phase: str, exc: Exception, start: float) -> None:
        super().__init__(f"{phase}: {type(exc).__name__}")
        reason = type(exc).__name__
        if isinstance(exc, ValueError) and phase == "validate":
            reason = str(exc)  # validator emits fixed strings only
        self.details = dict(phase=phase, reason=reason,
                            code=getattr(getattr(exc, "rcvd", None), "code", None),
                            elapsed_ms=round((time.perf_counter()-start)*1000, 1))


class GeminiLiveBrain:
    degraded = False
    grid_ms = 0.
    live_only = True

    def __init__(self, cfg: Config, *, via_mcp: bool = False) -> None:
        self.cfg = cfg
        if not cfg.gemini_api_key:
            raise RuntimeError("GEMINI_API_KEY is required for Gemini vision")
        self.client: Gemini | None = None
        self.drain_ms = self._pre_drain_ms = 0.0
        self.proposal_ms: float | None = None
        self.early = False
        self.tool = TOOL
        self.prompt = VISION_SYSTEM_PROMPT + """
Swipe endpoints must differ; use a short upward finger motion to see lower content.
Use steps only for sequence. Never repeat text already entered or a submitted action.
If an app is missing on the home screen, swipe down in the middle for Spotlight and search.
During transitions wait_change. Check success on the current image, refresh stale lists
if needed. Give visible evidence in done.text. No spoken commentary."""
        if via_mcp:
            allowed = ["tap", "swipe", "home", "type", "wait_change", "done", "fail"]
            self.tool = {"name": "propose", "description": "One phone action",
                         "parameters": {"type": "OBJECT", "properties": {
                             "action": {"type": "STRING", "enum": allowed}, **FIELDS,
                             "empty_focused_search": {"type": "BOOLEAN", "description":
                                 "True only for type into a visibly empty search field with caret or keyboard."}},
                             "required": ["action"]}}
            self.prompt += """
Device restriction overrides earlier options. Only tap, swipe, home, type, wait_change,
done and fail are available. Use visible navigation buttons. Never send steps.
Always tap the search field first (label: Search field), even if it appears focused. A placeholder alone does not mean focus. For type, label
the field and set empty_focused_search=true only if visibly focused and empty.
An input ACK is not proof of text appearing. If the query is visible, select the result."""

    def close(self) -> None:
        client, self.client = self.client, None
        if client:
            client.ws.close()

    def drain_pending(self) -> float:
        self.drain_ms = self._pre_drain_ms = 0.0
        if self.client is not None:
            start = time.perf_counter()
            try:
                self.drain_ms = self._pre_drain_ms = self.client.drain()
            except (OSError, ConnectionClosed, InvalidHandshake, RuntimeError, HTTPException) as exc:
                error = LiveRetry(getattr(self.client, "phase", "drain"), exc, start)
                self.close()
                raise error from exc
        return self.drain_ms

    def decide(self, *, goal: str, history: list[str], jpeg_bytes: bytes, **kwargs: object) -> BrainReply:
        start = time.perf_counter()
        self.drain_ms, self._pre_drain_ms = self._pre_drain_ms, 0.0
        self.early = False
        self.proposal_ms = None
        phase = "setup"
        try:
            if self.client is None:
                self.client = Gemini(self.cfg.live_model, key=self.cfg.gemini_api_key,
                                     prompt=self.prompt, tool=self.tool,
                                     resolution=self.cfg.live_media_resolution)
            phase = "turn"
            prompt = instruction(goal, history)
            if "search_tapped" in kwargs:
                state = ("Search field tapped. Verify focus before typing." if kwargs["search_tapped"]
                         else "No search field tap yet. For search, tap the field before typing.")
                prompt += "\n" + state + " Return one propose call immediately, without narration."
            proposal = self.client.turn(prompt, jpeg_bytes)
            self.drain_ms += self.client.last_drain_ms
            phase = "validate"
            batch = actions(proposal)
            if proposal["action"] not in self.tool["parameters"]["properties"]["action"]["enum"]:
                raise ValueError("Unsupported device action")
            if batch[0].kind == "done" and not batch[0].args["answer"].strip():
                raise ValueError("Missing completion evidence")
        except (OSError, ConnectionClosed, InvalidHandshake, RuntimeError, HTTPException, ValueError) as exc:
            if phase == "turn":
                if isinstance(exc, ValueError):
                    raise  # explicit cancellation or conflicting calls
                phase = getattr(self.client, "phase", "turn")
            error = LiveRetry(phase, exc, start)
            if phase.startswith("receive"):
                error.details.update(self.client.receive_stats)
            self.close()
            raise error from exc
        self.proposal_ms = self.client.proposal_ms
        self.early = self.client.pending_end is not None
        return BrainReply(self.cfg.live_model, "", "", None, batch, (time.perf_counter()-start)*1000)


def make_vision_brain(cfg: Config, *, via_mcp: bool = False) -> GeminiLiveBrain | GeminiFlashGridBrain | OpenAIGridBrain:
    if cfg.vision_backend == "live":
        if cfg.live_grid_recovery:
            from .live_recovery import RecoveringLive
            return RecoveringLive(cfg, via_mcp=via_mcp)
        return GeminiLiveBrain(cfg, via_mcp=via_mcp)
    if cfg.vision_backend == "flash_grid":
        return GeminiFlashGridBrain(cfg)
    if cfg.vision_backend == "openai_grid":
        return OpenAIGridBrain(cfg)
    raise ValueError("Invalid vision-only backend")
