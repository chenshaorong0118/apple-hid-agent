"""Task-scoped Gemini Live BidiGenerateContent WebSocket client.

Despite the legacy text_live name, each turn pairs text with a JPEG and
returns a proposal without dispatching input.
"""

from __future__ import annotations

import base64
import json
import time
from typing import Any

from websockets.sync.client import connect


class Gemini:
    def __init__(self, model: str, *, key: str, prompt: str, tool: dict[str, Any], resolution: str) -> None:
        self.pending_end: float | None = None
        self.last_drain_ms = 0.0
        self.receive_stats: dict[str, Any] = {}
        self.ws = connect("wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent",
                          additional_headers={"x-goog-api-key":key}, open_timeout=8, close_timeout=1)
        try:
            self.send(setup={"model":"models/"+model,
                "generationConfig":{"responseModalities":["AUDIO"], "mediaResolution":resolution},
                "systemInstruction":{"parts":[{"text":prompt}]},
                "tools":[{"functionDeclarations":[tool]}]})
            if "setupComplete" not in json.loads(self.ws.recv(timeout=8)):
                raise RuntimeError("setup")
        except Exception:
            self.ws.close()
            raise

    def send(self, **message: object) -> None:
        self.ws.send(json.dumps(message, ensure_ascii=False))

    def _finish_previous(self) -> None:
        # Never let an old turnComplete, cancellation or second tool call leak
        # into the next image. The previous action may already be on the wire.
        deadline = min(self.pending_end, time.monotonic() + 1.5)
        while self.pending_end is not None:
            remaining = deadline-time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Previous Live turn did not finish")
            event = json.loads(self.ws.recv(timeout=remaining))
            data = event.get("serverContent", {})
            if (event.get("toolCallCancellation") or data.get("interrupted") or
                    event.get("toolCall")):
                raise ValueError("Previous Live proposal invalidated; stop without replay")
            if "error" in event or "goAway" in event:
                self.phase += "_go_away" if "goAway" in event else "_server_error"
                raise RuntimeError("connection")
            if data.get("turnComplete"):
                self.pending_end = None

    def drain(self) -> float:
        self.last_drain_ms = 0.0
        if self.pending_end is not None:
            self.phase = "drain"
            start = time.perf_counter()
            try:
                self._finish_previous()
            finally:
                self.last_drain_ms = (time.perf_counter() - start) * 1000.0
        return self.last_drain_ms

    def turn(self, text: str, jpg: bytes) -> dict[str, Any] | None:
        self.last_drain_ms = 0.0
        if self.pending_end is not None:
            self.drain()
        self.phase = "send"
        self.send(clientContent={"turns":[{"role":"user","parts":[
            {"inlineData":{"mimeType":"image/jpeg","data":base64.b64encode(jpg).decode()}},
            {"text":text}]}],"turnComplete":True})
        self.proposal_ms: float | None = None
        started = time.monotonic()
        self.phase = "receive"
        # One absolute proposal deadline. Audio and metadata cannot extend it.
        budget = 4
        end = started + budget
        self.receive_stats = dict(events_seen=0, first_event_ms=None,
                                  content_events=0, proposal_seen=False, budget_ms=budget*1000)
        proposal = None
        while time.monotonic() < end:
            event = json.loads(self.ws.recv(timeout=max(.01,end-time.monotonic())))
            stats = self.receive_stats
            stats["events_seen"] += 1
            if stats["first_event_ms"] is None:
                stats["first_event_ms"] = round((time.monotonic()-started)*1000, 1)
            stats["content_events"] += int("serverContent" in event)
            if "error" in event or "goAway" in event:
                self.phase += "_go_away" if "goAway" in event else "_server_error"
                raise RuntimeError("connection")
            for call in event.get("toolCall",{}).get("functionCalls",[]):
                if call["name"] != "propose" or proposal is not None:
                    raise ValueError("multiple steps")
                proposal = call["args"]
                stats["proposal_seen"] = True
                self.proposal_ms = (time.monotonic()-started)*1000
            data = event.get("serverContent",{})
            if data.get("interrupted") or event.get("toolCallCancellation"):
                raise ValueError("interrupted")
            if data.get("turnComplete"):
                return proposal
            # Speech without a proposal is not an action. Give a late tool call
            # a short grace period, without resetting the deadline per chunk.
            parts = data.get("modelTurn", {}).get("parts", [])
            if (proposal is None and "audio_grace_ms" not in stats and
                    any(p.get("inlineData", {}).get("mimeType", "").startswith("audio/")
                        for p in parts)):
                stats["audio_grace_ms"] = 1500
                end = min(end, time.monotonic() + 1.5)
                stats["budget_ms"] = round((end-started)*1000)
            # Only return a whole tool call after checking the entire event.
            # Keep multi-step plans synchronous.
            if (isinstance(proposal, dict)
                    and proposal.get("action") in {"tap", "swipe", "home", "back", "done", "fail", "wait_change"}):
                self.pending_end = time.monotonic() + 12
                return proposal
        raise TimeoutError
