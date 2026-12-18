"""Model proposals, decision telemetry and per-run repetition guards."""

from __future__ import annotations

import time

import cv2
import numpy as np


class LoopDecisions:
    def _save_before(self, frame, tree, step_idx):
        from . import loop

        if not self.cfg.save_debug_frames:
            return
        som_jpeg = loop.encode_jpeg(loop.annotate_som(frame.bgr, tree), quality=82)
        self.logger.save_step_artifact(step_idx, "before.jpg", frame.jpeg)
        self.logger.save_step_artifact(step_idx, "som.jpg", som_jpeg)
        self.logger.save_step_artifact(step_idx, "tree.txt", tree.listing())

    def _decide_fast(self, goal, plan, history, tree, frame, step_idx):
        from . import loop

        reply = None
        use_planner = False
        self.logger.counters["jev_attempts"] += 1
        try:
            dres = self.jev.decide_fast(
                goal=goal,
                plan=plan,
                history=history,
                tree=tree,
                jpeg_bytes=frame.jpeg,
            )
            jev_act = self.jev.to_action(dres, allow_done=(self.logger.counters["actions"] > 0))
            accepted = jev_act is not None
            self.logger.record_stage(
                "jev_decision",
                dres.ms,
                choice=dres.choice,
                confidence=dres.confidence,
                goal_prob=dres.goal_prob,
                accepted=accepted,
                top=dres.top_probs,
            )
            self.logger.record_tokens(dres.input_tokens, 0)
            self._emit(
                "jev",
                step=step_idx,
                ms=dres.ms,
                choice=dres.choice,
                confidence=dres.confidence,
                goal_prob=dres.goal_prob,
                accepted=accepted,
            )
            if accepted and jev_act is not None:
                self.logger.counters["jev_hits"] = self.logger.counters.get("jev_hits", 0) + 1
                reply = loop.BrainReply(
                    model=f"{self.jev.model}:decisions",
                    raw_text=f"DO: {jev_act.raw}",
                    think=f"Jev Decisions ({dres.ms}ms, conf={dres.confidence}, goal_prob={dres.goal_prob}): {jev_act.raw}",
                    plan=None,
                    actions=[jev_act],
                    total_ms=dres.ms,
                    prompt_tokens=dres.input_tokens,
                    completion_tokens=0,
                )
            else:
                self.logger.counters["jev_escalations"] = self.logger.counters.get("jev_escalations", 0) + 1
                use_planner = True
        except Exception as exc:
            use_planner = True
            self.logger.counters["jev_errors"] += 1
            self.logger.log("jev_error", step=step_idx, error=str(exc))
        if use_planner:
            self.logger.counters["planner_fallbacks"] += 1
        return reply, use_planner

    def _decide_model(self, goal, plan, history, tree, frame, use_planner, live, submitted, search_tapped):
        from . import loop

        frame_age_ms = None
        try:
            context = history
            if submitted:
                context = [*history, "Submission acknowledged. Verify only. Use done with evidence, wait_change or fail. Never submit again."]
            if live:
                frame_age_ms = max(0.0, (time.time() - frame.captured_at) * 1000.0)
            reply = self.brain.decide(
                goal=goal, plan=plan, history=context, tree_listing=tree.listing(),
                jpeg_bytes=frame.jpeg, use_planner=use_planner,
                **({"search_tapped": search_tapped} if live else {}),
            )
        except loop.LiveRetry:
            raise
        except ValueError as exc:
            if not live:
                raise
            raise loop.ScreenUnavailable("Live proposal cancelled or conflicting") from exc
        return reply, frame_age_ms

    def _record_model_metrics(self, reply, live, frame_age_ms):
        if live:
            self.logger.record_stage("live_drain_ms", getattr(self.brain, "drain_ms", 0.0))
            self.logger.record_stage("live_frame_age_ms", frame_age_ms)
        if not self.cfg.use_ocr:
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
        from . import loop

        if not last_changed and loop._same_sig(first_sig, last_sig) and not self.blocked_last_round:
            agent.cache.gap()
            self.blocked_last_round = True
            agent.logger.counters["blocked_repeats"] = agent.logger.counters.get("blocked_repeats", 0) + 1
            msg = (
                f"Step {step_idx}: Not done (RepeatGuard): the same `{reply.actions[0].raw}` "
                "just left the screen unchanged. Choose a DIFFERENT element (#ID/coords), scroll/find, back, or open APP."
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
            and loop._same_sig(self.recent_sigs[-3], self.recent_sigs[-1])
            and loop._same_sig(self.recent_sigs[-2], first_sig)
            and not loop._same_sig(self.recent_sigs[-2], self.recent_sigs[-1])
        ):
            agent.cache.gap()
            self.blocked_last_round = True
            agent.logger.counters["blocked_loops"] = agent.logger.counters.get("blocked_loops", 0) + 1
            msg = (
                f"Step {step_idx}: Not done (LoopGuard): `{reply.actions[0].raw}` would ping-pong A -> B -> A -> B "
                "without progress. Do NOT tap those two spots again; inspect the screenshot and Screen elements list and pick a completely different element or route."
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
