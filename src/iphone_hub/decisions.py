from __future__ import annotations

import base64
import time
from dataclasses import dataclass, field

from openai import OpenAI

from .brain import ParsedAction, parse_do_line
from .uitree import UITree

JEV_SYSTEM_PROMPT = """You are a fast mobile GUI action decider (Jev) operating an iPhone/iPad via ESP32-S3 BLE HID.
Given the user's goal, current plan, recent actions, parsed UI elements, and the current screenshot:
- Answer `goal_reached`: true ONLY when the entire goal is visibly satisfied on the current screen.
- Answer `next_action`: pick a single immediate element tap (`tap #ID`), `back`, `home`, or `scroll_down` ONLY when that single action is clearly the exact next step.
- Pick `escalate` whenever you need to type text, open an app by name (`open APP`), chain multiple steps, press special keys (Enter/Esc), or when the target icon/button is ambiguous or not listed.
- Never repeat an action that recent history already says left the screen unchanged."""


@dataclass
class DecisionResult:
    ms: float
    goal_prob: float
    choice: str
    confidence: float
    top_probs: list[tuple[str, float]] = field(default_factory=list)
    input_tokens: int = 0
    cached_tokens: int = 0


class LunaDecisionJev:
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

        text_parts = [f"Goal: {goal}"]
        if plan:
            text_parts.append(f"Current PLAN:\n{plan}")
        if history:
            text_parts.append("Recent actions:\n" + "\n".join(history[-6:]))
        text_parts.append(tree.listing(max_elements=70))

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
                        {"type": "input_text", "text": "\n\n".join(text_parts)},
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
                    "instructions": "Is the entire user goal already visibly satisfied on the current screenshot?",
                },
                {
                    "type": "choice",
                    "name": "next_action",
                    "instructions": "Pick the single best next action, or `escalate` if typing, opening an app, pressing keys, or complex reasoning is needed.",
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
                goal_prob = float(getattr(ans, "probability", 0.0) or 0.0)
            elif ans.name == "next_action":
                choice = str(getattr(ans, "choice", "escalate") or "escalate")
                confidence = float(getattr(ans, "confidence", 0.0) or 0.0)
                probs = getattr(ans, "probabilities", None) or []
                ranked = sorted(
                    ((str(p.value), float(p.probability)) for p in probs),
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

    def to_action(self, result: DecisionResult, *, allow_done: bool = True) -> ParsedAction | None:
        if allow_done and result.goal_prob >= self.done_threshold:
            return ParsedAction("done", f"done (jev goal_prob={result.goal_prob})", {"answer": "Goal visibly satisfied on screen."})
        if result.choice == "escalate" or result.confidence < self.confidence_threshold:
            return None
        if result.choice == "scroll_down":
            return ParsedAction("swipe", "swipe 500 720 500 320", {"x1": 500, "y1": 720, "x2": 500, "y2": 320})
        return parse_do_line(result.choice)
