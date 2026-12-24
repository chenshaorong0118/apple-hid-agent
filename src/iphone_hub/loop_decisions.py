"""Model proposals, decision telemetry and per-run repetition guards."""

from __future__ import annotations

import time

import cv2
import numpy as np

from .screen import ScreenUnavailable


class LoopDecisions:
    def _decide_model(self, goal, history, frame, live, submitted, search_tapped):
        frame_age_ms = None
        try:
            context = history
            if submitted:
                context = [*history, "Submission acknowledged. Verify only. Use done with evidence, wait_change or fail. Never submit again."]
            if live:
                frame_age_ms = max(0.0, (time.time() - frame.captured_at) * 1000.0)
            reply = self.brain.decide(
                goal=goal, history=context, jpeg_bytes=frame.jpeg,
                **({"search_tapped": search_tapped} if live else {}),
            )
        except ValueError as exc:
            if not live:
                raise
            raise ScreenUnavailable("Live proposal cancelled or conflicting") from exc
        return reply, frame_age_ms

    def _record_model_metrics(self, reply, live, frame_age_ms):
        if live:
            self.logger.record_stage("live_drain_ms", getattr(self.brain, "drain_ms", 0.0))
            self.logger.record_stage("live_frame_age_ms", frame_age_ms)
        proposal_ms = getattr(self.brain, "proposal_ms", None)
        if isinstance(proposal_ms, (int, float)):
            self.logger.record_stage("live_proposal_ms", proposal_ms)
        self.logger.record_stage("vision_ms", reply.total_ms, model=reply.model)
        self.logger.record_stage("grid_ms", getattr(self.brain, "grid_ms", 0.))
        self.logger.record_stage("llm_call", reply.total_ms, model=reply.model, actions=len(reply.actions))
        self.logger.record_tokens(reply.prompt_tokens, reply.completion_tokens)

    def _record_decision(self, reply, step_idx):
        self.logger.log("decision", step=step_idx, model=reply.model, think=reply.think, do=[a.raw for a in reply.actions])
        self._emit(
            "decision",
            step=step_idx,
            model=reply.model,
            ms=reply.total_ms,
            think=reply.think,
            actions=[a.raw for a in reply.actions],
        )


def _same_sig(a: tuple | None, b: tuple | None) -> bool:
    if a is None or b is None or a[0] != b[0]:
        return False
    if a[0] == "tap":
        return abs(a[1] - b[1]) <= 35 and abs(a[2] - b[2]) <= 35
    if a[0] == "swipe":
        return all(abs(a[i] - b[i]) <= 50 for i in range(1, 5))
    return a == b


class RepetitionGuard:
    """Track candidate signatures and live page fingerprints for one run."""

    def __init__(self):
        self.blocked_last_round = False
        self.recent_sigs = []
        self.recent_pages = []

    def blocks(self, agent, first_sig, last_sig, last_changed, live, frame, reply, step_idx, history):
        if not last_changed and _same_sig(first_sig, last_sig) and not self.blocked_last_round:
            self.blocked_last_round = True
            agent.logger.counters["blocked_repeats"] = agent.logger.counters.get("blocked_repeats", 0) + 1
            msg = (
                f"Step {step_idx}: Not done (RepeatGuard): the same `{reply.actions[0].raw}` "
                "just left the screen unchanged. Inspect the current screenshot and choose a different action."
            )
            history.append(msg)
            agent.logger.log("repeat_guard", step=step_idx, action=reply.actions[0].raw)
            agent._emit("guard", kind="repeat_guard", step=step_idx, action=reply.actions[0].raw)
            return True

        # Repeated coordinates on distinct wizard pages aren't a cycle.
        if live:
            gray = cv2.cvtColor(frame.bgr, cv2.COLOR_BGR2GRAY)
            page = cv2.resize(gray[gray.shape[0]//20:], (160, 280), interpolation=cv2.INTER_AREA)

        # LoopGuard (A -> B -> A -> B)
        if (
            first_sig is not None
            and not self.blocked_last_round
            and len(self.recent_sigs) >= 3
            and (not live or np.mean(cv2.absdiff(page, self.recent_pages[-2]) > 32) < .0006)
            and _same_sig(self.recent_sigs[-3], self.recent_sigs[-1])
            and _same_sig(self.recent_sigs[-2], first_sig)
            and not _same_sig(self.recent_sigs[-2], self.recent_sigs[-1])
        ):
            self.blocked_last_round = True
            agent.logger.counters["blocked_loops"] = agent.logger.counters.get("blocked_loops", 0) + 1
            msg = (
                f"Step {step_idx}: Not done (LoopGuard): `{reply.actions[0].raw}` would ping-pong A -> B -> A -> B "
                "without progress. Do NOT tap those two spots again; inspect the screenshot and pick a completely different element or route."
            )
            history.append(msg)
            agent.logger.log("loop_guard", step=step_idx, action=reply.actions[0].raw)
            agent._emit("guard", kind="loop_guard", step=step_idx, action=reply.actions[0].raw)
            return True

        self.blocked_last_round = False
        if first_sig is not None:
            if live:
                self.recent_pages = [*self.recent_pages[-2:], page]
            self.recent_sigs.append(first_sig)
            if len(self.recent_sigs) > 6:
                self.recent_sigs.pop(0)
        return False
