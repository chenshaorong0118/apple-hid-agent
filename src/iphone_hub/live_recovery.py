"""Opt-in task-local Live warmup and single-step Flash Grid recovery.

A failed observation never dispatches a gesture; fallback runs only on the
next fresh frame and forbids typing, submission, or multi-step batches.
"""

from __future__ import annotations

from http.client import HTTPException
import time

from websockets.exceptions import ConnectionClosed, InvalidHandshake

from .brain import BrainReply
from .config import Config, GEMINI_URL
from .live_brain import GeminiFlashGridBrain, GeminiLiveBrain, LiveRetry
from .text_live import Gemini


class RecoveringLive(GeminiLiveBrain):
    def __init__(self, cfg: Config, *, via_mcp: bool = False) -> None:
        super().__init__(cfg, via_mcp=via_mcp)
        self.grid_due = False
        self.warm_ms = 0.0

    def _arm(self, error: LiveRetry, cause: Exception | None = None) -> None:
        # Only the next fresh observation may use the grid. Do not send frames
        # to custom REST servers or turn cancellations into fresh proposals.
        if (self.cfg.gemini_base_url or GEMINI_URL).rstrip("/") != GEMINI_URL:
            return
        if error.details.get("proposal_seen") or error.details["phase"] == "validate":
            return
        if isinstance(cause or error.__cause__, (OSError, ConnectionClosed, HTTPException, InvalidHandshake)):
            self.grid_due = True

    def warmup(self) -> None:
        """Handshake before acquiring an action ticket. No audio or image sent."""
        if self.client is not None or self.grid_due:
            return
        start = time.monotonic()
        try:
            self.client = Gemini(
                self.cfg.live_model,
                key=self.cfg.gemini_api_key,
                prompt=self.prompt,
                tool=self.tool,
                resolution=self.cfg.live_media_resolution,
            )
        except (OSError, ConnectionClosed, HTTPException, InvalidHandshake, RuntimeError) as exc:
            error = LiveRetry("setup", exc, start)
            self._arm(error, exc)
            raise error from exc
        finally:
            self.warm_ms = 1000.0 * (time.monotonic() - start)

    def drain_pending(self) -> float:
        self.warmup()
        try:
            return super().drain_pending()
        except LiveRetry as exc:
            self._arm(exc)
            raise

    def decide(self, **kwargs: object) -> BrainReply:
        self.degraded = False
        self.grid_ms = 0.0
        if not self.grid_due:
            try:
                return super().decide(**kwargs)
            except LiveRetry as exc:
                self._arm(exc)
                raise
        self.grid_due = False
        self.degraded = True
        self.proposal_ms = None
        self.early = False
        started = time.perf_counter()
        grid = GeminiFlashGridBrain(self.cfg)
        try:
            reply = grid.decide(**kwargs)
            self.grid_ms = grid.grid_ms
            if len(reply.actions) != 1 or reply.actions[0].kind not in ("tap", "done", "fail", "wait_change"):
                raise ValueError("Fallback cannot type, submit or batch")
            return reply
        except (OSError, HTTPException, RuntimeError) as exc:
            raise LiveRetry("grid", exc, started) from exc
        finally:
            grid.close()

    def close(self) -> None:
        self.grid_due = self.degraded = False
        super().close()
