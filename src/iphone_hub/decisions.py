from __future__ import annotations

import base64
import math
import time
from dataclasses import dataclass, field
from typing import Any

from openai import OpenAI

from .brain import ParsedAction, context_text, parse_do_line
from .config import Config, GEMINI_URL, JEV_URL, is_openrouter, jev_model_for
from .provider_http import JsonClient
from .uitree import UITree

JEV_SYSTEM_PROMPT = """You are a fast mobile GUI action decider (Jev) operating an iPhone/iPad via ESP32-S3 BLE HID.
Given the user's goal, current plan, recent actions, parsed UI elements, and the current screenshot:
- Answer `goal_reached`: true ONLY when the entire goal is visibly satisfied on the current screen.
- Answer `next_action`: pick a single immediate element tap (`tap #ID`), `back`, `home`, or `scroll_down` ONLY when that single action is clearly the exact next step.
- Pick `escalate` whenever you need to type text, open an app by name (`open APP`), chain multiple steps, press special keys (Enter/Esc), or when the target icon/button is ambiguous or not listed.
- Never repeat an action that recent history already says left the screen unchanged."""


_GOAL = "Is the entire user goal already visibly satisfied on the current screenshot?"
_NEXT = "Pick the single best next action, or `escalate` if typing, opening an app, pressing keys, or complex reasoning is needed."


@dataclass
class DecisionResult:
    ms: float
    goal_prob: float
    choice: str
    confidence: float
    top_probs: list[tuple[str, float]] = field(default_factory=list)
    input_tokens: int = 0
    cached_tokens: int = 0


def _choices(tree: UITree) -> list[dict[str, str]]:
    choices: list[dict[str, str]] = []
    for elem in tree.elements[:70]:
        label_part = f'"{elem.label[:40]}"' if elem.label else "(unlabeled)"
        choices.append(
            {
                "value": f"tap #{elem.id}",
                "description": f"#{elem.id} {elem.role} {label_part} at ({elem.cx}, {elem.cy})",
            }
        )
    choices.extend(
        [
            {"value": "back", "description": "Swipe back / navigate back"},
            {"value": "home", "description": "Return to Home Screen"},
            {"value": "scroll_down", "description": "Scroll down the current list"},
            {
                "value": "escalate",
                "description": "Type text, open an app by name, press Enter/keys, multi-step batch, or ambiguous icon",
            },
        ]
    )
    return choices


def _score(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not 0 <= value <= 1 or not math.isfinite(value):
        raise ValueError("Expected a finite probability in [0, 1]")
    return float(value)


class _DecisionActions:
    confidence_threshold: float
    done_threshold: float

    def to_action(self, result: DecisionResult, *, allow_done: bool = True) -> ParsedAction | None:
        if allow_done and result.goal_prob >= self.done_threshold:
            return ParsedAction("done", f"done (jev goal_prob={result.goal_prob})", {"answer": "Goal visibly satisfied on screen."})
        if result.choice == "escalate" or result.confidence < self.confidence_threshold:
            return None
        if result.choice == "scroll_down":
            return ParsedAction("swipe", "swipe 500 720 500 320", {"x1": 500, "y1": 720, "x2": 500, "y2": 320})
        return parse_do_line(result.choice)


class LunaDecisionJev(_DecisionActions):
    """Sub-second bounded GUI action decider backed by OpenAI Decisions API (POST /v1/decisions, gpt-6-luna)."""

    def __init__(
        self,
        api_key: str,
        base_url: str = "",
        model: str = "gpt-6-luna",
        confidence_threshold: float = 0.72,
        done_threshold: float = 0.90,
        timeout_s: float = 15.0,
    ) -> None:
        self.client = OpenAI(
            api_key=api_key,
            base_url=base_url or "https://api.openai.com/v1",
            timeout=timeout_s,
        )
        self.model = model
        self.confidence_threshold = confidence_threshold
        self.done_threshold = done_threshold

    def decide_fast(
        self,
        goal: str,
        plan: str | None,
        history: list[str],
        tree: UITree,
        jpeg_bytes: bytes,
    ) -> DecisionResult:
        b64 = base64.b64encode(jpeg_bytes).decode("ascii")
        choices = _choices(tree)
        text = context_text(goal, plan, history[-6:], tree.listing(max_elements=70))

        t0 = time.perf_counter()
        res = self.client.decisions.create(
            model=self.model,
            prompt_cache_key="iphone-hub-jev-v1",
            input=[
                {"role": "developer", "type": "message", "content": JEV_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "type": "message",
                    "content": [
                        {"type": "input_text", "text": text},
                        {
                            "type": "input_image",
                            "image_url": f"data:image/jpeg;base64,{b64}",
                            "detail": "high",
                        },
                    ],
                },
            ],
            questions=[
                {
                    "type": "predicate",
                    "name": "goal_reached",
                    "instructions": _GOAL,
                },
                {
                    "type": "choice",
                    "name": "next_action",
                    "instructions": _NEXT,
                    "choices": choices,
                },
            ],
        )
        ms = round((time.perf_counter() - t0) * 1000.0, 1)

        goal_prob = 0.0
        choice = "escalate"
        confidence = 0.0
        top_probs: list[tuple[str, float]] = []

        for ans in res.answers:
            if ans.name == "goal_reached":
                goal_prob = _score(getattr(ans, "probability", None))
            elif ans.name == "next_action":
                choice = str(getattr(ans, "choice", "escalate") or "escalate")
                confidence = _score(getattr(ans, "confidence", None))
                probs = getattr(ans, "probabilities", None) or []
                ranked = sorted(
                    ((str(p.value), _score(p.probability)) for p in probs),
                    key=lambda kv: kv[1],
                    reverse=True,
                )
                top_probs = ranked[:4]

        usage = getattr(res, "usage", None)
        in_tok = int(getattr(usage, "input_tokens", 0) or 0)
        details = getattr(usage, "input_tokens_details", None)
        cached_tok = int(getattr(details, "cached_tokens", 0) or 0)

        return DecisionResult(
            ms=ms,
            goal_prob=round(goal_prob, 3),
            choice=choice,
            confidence=round(confidence, 3),
            top_probs=[(k, round(v, 3)) for k, v in top_probs],
            input_tokens=in_tok,
            cached_tokens=cached_tok,
        )


class _RestDecisions(_DecisionActions):
    def __init__(self, api_key: str, base_url: str = "", model: str = "",
                 confidence_threshold: float = 0.72, done_threshold: float = 0.90,
                 timeout_s: float = 15.0):
        self.model = model or self.default_model
        self.confidence_threshold = confidence_threshold
        self.done_threshold = done_threshold
        self.client = JsonClient(base_url or self.default_url, self.headers(api_key), timeout_s)

    def decide_fast(self, goal: str, plan: str | None, history: list[str], tree: UITree,
                    jpeg_bytes: bytes) -> DecisionResult:
        choices = {c["value"]: c["description"] for c in _choices(tree)}
        image = base64.b64encode(jpeg_bytes).decode()
        payload = self.payload(goal, plan, history[-6:], tree, choices, image)
        payload["model"] = self.model
        start = time.perf_counter()
        try:
            body = self.client.post(payload, self.suffix)
        finally:
            self.client.close()
        answers = body["answers"]
        goal_answer = answers["goal_reached"]
        action = answers["next_action"]
        choice = action.get(self.primary) or action.get(self.alternate) or "escalate"
        if choice not in choices:
            choice = "escalate"
        probs = (action.get("probabilities") or {}).items()
        ranked = sorted(((k, _score(v)) for k, v in probs), key=lambda p: p[1], reverse=True)
        usage = body.get("usage") or {}
        return DecisionResult(
            ms=round((time.perf_counter() - start) * 1000, 1),
            goal_prob=round(_score(goal_answer.get("noul", goal_answer.get("probability"))), 3),
            choice=choice,
            confidence=round(_score(action.get("confidence")), 3),
            top_probs=[(k, round(v, 3)) for k, v in ranked[:4]],
            input_tokens=int(usage.get("input_tokens", body.get("input_tokens")) or 0),
        )


class GeminiDecisionJev(_RestDecisions):
    default_model = Config.gemini_decisions_model
    default_url = GEMINI_URL
    suffix = "/v1beta/decisions"
    primary, alternate = "choice", "selected"

    def headers(self, key):
        return {"x-goog-api-key": key}

    def payload(self, goal, plan, history, tree, choices, image):
        text = context_text(goal, plan, history, tree.listing(max_elements=70))
        return {
            "input": [{"type": "text", "text": JEV_SYSTEM_PROMPT + "\n\n" + text},
                      {"type": "image", "data": image, "mime_type": "image/jpeg"}],
            "questions": {
                "goal_reached": {"type": "noul", "instructions": _GOAL},
                "next_action": {"type": "choice", "instructions": _NEXT, "criteria": choices},
            },
        }


class JevOfficialDecisionClient(_RestDecisions):
    default_model = "jev-latest"
    default_url = JEV_URL
    suffix = ""
    primary, alternate = "selected", "choice"

    def __init__(self, api_key, base_url="", model="", *args, **kwargs):
        url = base_url or self.default_url
        self.router = is_openrouter(url)
        super().__init__(api_key, url, jev_model_for(url, model), *args, **kwargs)
        if self.router and self.client.path.rstrip("/").endswith("/v1"):
            self.suffix = "/decisions"

    def headers(self, key):
        headers = {"Authorization": f"Bearer {key}"}
        if not self.router:
            headers["TypeSafe-Danger-Zone-Images"] = "true"
        return headers

    def payload(self, goal, plan, history, tree, choices, image):
        state = {"system": JEV_SYSTEM_PROMPT, "goal": goal, "plan": plan, "history": history,
                 "ui_elements": choices}
        payload = {
            "state": state,
            "questions": {
                "goal_reached": {"type": "noul", "instructions": _GOAL},
                "next_action": {"type": "choice", "instructions": _NEXT, "criteria": choices},
            },
        }
        if self.router:
            state["screenshot_data_url"] = "data:image/jpeg;base64," + image
        else:
            state["screenshot"] = "screen_img"
            payload["assets"] = {"screen_img": {"data_base64": image, "mime_type": "image/jpeg"}}
        return payload


def decisions_provider(cfg: Config) -> str:
    if not cfg.decisions_enabled:
        return "none"
    if cfg.decisions_provider != "auto":
        return cfg.decisions_provider
    if cfg.vision_backend == "gemini_ocr" and cfg.gemini_api_key:
        return "gemini"
    if cfg.vision_backend == "openai_ocr" and cfg.openai_api_key:
        return "openai"
    return "jev" if cfg.jev_api_key else "none"


def make_decisions_client(cfg: Config, *, luna=None) -> Any | None:
    provider = decisions_provider(cfg)
    if provider == "none":
        return None
    if provider == "openai":
        client, key, url, model = luna or LunaDecisionJev, cfg.openai_api_key, cfg.openai_base_url, cfg.decisions_model
    elif provider == "gemini":
        client, key, url, model = GeminiDecisionJev, cfg.gemini_api_key, cfg.gemini_base_url, cfg.gemini_decisions_model
    elif provider == "jev":
        client, key, url, model = JevOfficialDecisionClient, cfg.jev_api_key, cfg.jev_base_url, cfg.jev_model
    else:
        raise ValueError("Invalid DECISIONS_PROVIDER")
    if not key:
        return None
    return client(api_key=key, base_url=url, model=model,
                  confidence_threshold=cfg.decisions_threshold, done_threshold=cfg.decisions_done_threshold)
