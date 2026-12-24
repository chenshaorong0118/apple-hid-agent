"""Frame preparation and verified OCR tap replay for AgentLoop."""

from __future__ import annotations

import time
from dataclasses import dataclass

import cv2
import numpy as np

from .cache import TapStep
from .screen import Frame, LiveJPEG
from .uitree import UITree


@dataclass(frozen=True)
class _ObservedTap:
    source: LiveJPEG
    target: TapStep


class LoopCache:
    def _start_prep(self, frame: Frame) -> None:
        if self._pool is None:
            return
        self._prep = (frame, self._pool.submit(self.tree_builder.build, frame.bgr))

    def _record_tree(self, tree: UITree) -> None:
        if tree.cached:
            self.logger.counters["uitree_cache_hits"] = self.logger.counters.get("uitree_cache_hits", 0) + 1
        self.logger.record_stage("uitree_ocr", tree.ocr_ms, elements=len(tree.elements), cached=tree.cached)
        self.logger.record_stage("uitree_cv", tree.cv_ms, cached=tree.cached)
        self.logger.record_stage("uitree_total", tree.total_ms, cached=tree.cached)

    def _get_frame_and_tree(self, *, fresh: bool = False) -> tuple[Frame, UITree]:
        from . import loop

        if self._prep is not None:
            frame, fut = self._prep
            self._prep = None
            if not fresh:
                tree = fut.result()
                self._record_tree(tree)
                return frame, tree
        frame = self.screen.grab(target_width=self.cfg.screen_width)
        self.logger.record_stage("frame_capture", frame.capture_ms)
        if not self.cfg.use_ocr:
            return frame, loop.UITree(frame.bgr.shape[1], frame.bgr.shape[0])
        tree = self.tree_builder.build(frame.bgr, use_cache=False) if fresh else self.tree_builder.build(frame.bgr)
        self._record_tree(tree)
        return frame, tree

    def _live(self, deadline: float | None = None) -> LiveJPEG:
        from . import loop

        try:
            read = getattr(self.screen, "live_jpeg_before", None)
            sample = read(deadline) if deadline is not None and read else self.screen.live_jpeg()
            if (self._is_stopped() or not isinstance(sample.generation, str) or not sample.generation
                    or sample.generation != self._generation
                    or getattr(self.screen, "observed_generation", sample.generation) != sample.generation
                    or not 0 <= time.time_ns() - sample.mtime_ns <= loop.MAX_FRAME_AGE_S * 1e9):
                raise loop.ScreenUnavailable("Untrusted action frame")
            return sample
        except Exception as exc:
            raise loop.ScreenUnavailable("No live action frame") from exc

    @staticmethod
    def _pixels(sample: LiveJPEG) -> np.ndarray:
        from . import loop

        try:
            bgr = cv2.imdecode(np.frombuffer(sample.raw, np.uint8), cv2.IMREAD_COLOR)
        except (cv2.error, ValueError, TypeError) as exc:
            raise loop.ScreenUnavailable("Invalid action frame") from exc
        if bgr is None or bgr.shape[:2] != (sample.height, sample.width) or bgr.max() < 8:
            raise loop.ScreenUnavailable("Invalid action frame")
        return bgr

    def _action_frame(self, sample: LiveJPEG) -> Frame:
        from . import loop

        bgr = loop.resize_to_width(self._pixels(sample), self.cfg.screen_width)
        return loop.Frame(bgr, loop.encode_jpeg(bgr), sample.mtime_ns / 1_000_000_000, 0, source=sample)

    def _observe_tap(
        self, hint: TapStep, sample: LiveJPEG, pixels: np.ndarray, *, previous: LiveJPEG | None = None,
    ) -> _ObservedTap | None:
        """A cached name is only a search hint. Never authorize a hit from the UITree LRU."""
        from . import loop

        if loop._ineligible_target(hint.label):
            return None
        if previous is not None and (sample.raw != previous.raw or sample.mtime_ns < previous.mtime_ns):
            return None  # Redirected after settling: the planner must inspect the new page.
        deadline = time.monotonic() + 1.5
        try:
            scan = self.tree_builder.fresh_action_scan(pixels, deadline=deadline)
            if scan is None or time.monotonic() >= deadline or not scan.labels or loop.cache_veto(scan.labels):
                return None
            if previous is not None:
                spot = scan.find_target(hint.label, hint.x, hint.y)
                if spot is None:
                    return None
                target = loop.TapStep(hint.label, *spot)
                if not hint.matches(target):
                    return None
            else:
                label = scan.label_at(hint.x, hint.y)
                if not label or (hint.label and loop.normalized_label(hint.label) != loop.normalized_label(label)):
                    return None
                target = loop.TapStep(label, hint.x, hint.y)
        except Exception:
            return None  # OCR unavailable, ambiguous, or busy: no cache authority.
        if (loop._ineligible_target(target.label)
                or not all(type(v) is int and 0 <= v <= 1000 for v in (target.x, target.y))):
            return None
        return loop._ObservedTap(sample, target)

    def _dispatch_observed(self, observed: _ObservedTap) -> tuple[bool, int] | None:
        from . import loop

        try:
            status = self._input.status_info()
            orient = status.get("orient")
            if (status.get("ok") is not True or status.get("ble_connected") is not True
                    or type(orient) is not int or not 0 <= orient <= 3
                    or (orient in (1, 2)) != (observed.source.width > observed.source.height)):
                raise loop.ScreenUnavailable("HID orientation or connection unavailable")
        except Exception as exc:
            raise loop.ScreenUnavailable("HID probe failed") from exc
        self._check_input()
        current = self._live()
        before = observed.source
        # Even a tiny new price *outside* the target may be invisible to a global MAD
        # or a target crop. Require the exact whole JPEG scanned, not merely similar pixels.
        if (current.mtime_ns < before.mtime_ns or current.raw != before.raw
                or (current.width, current.height) != (before.width, before.height)):
            return None
        sent_ns = time.time_ns()
        if (self._is_stopped() or getattr(self.screen, "observed_generation", before.generation) != before.generation
                or not 0 <= sent_ns - before.mtime_ns <= loop.MAX_FRAME_AGE_S * 1e9):
            raise loop.ScreenUnavailable("Tap observation retired")
        return self._write("tap", (observed.target.x, observed.target.y), before), sent_ns

    def _settled_action(self, before: LiveJPEG, sent_ns: int) -> LiveJPEG:
        from . import loop

        deadline = time.perf_counter() + self.cfg.settle_timeout_s
        return loop.wait_settled_jpeg(
            lambda: self._live(deadline), after_ns=sent_ns, generation=before.generation,
            dimensions=(before.width, before.height), deadline=deadline,
        )

    def _cache_reply(self, observed):
        from . import loop

        frame = self._action_frame(observed.source)
        tree = loop.UITree(observed.source.width, observed.source.height)
        x, y = observed.target.x, observed.target.y
        act = loop.ParsedAction("tap", f"tap {x} {y}", {"x": x, "y": y})
        reply = loop.BrainReply("local-action-cache", "", "", None, [act], 0)
        return frame, tree, reply

    def _observe_model_tap(self, action, tree, frame):
        """Return the observation and whether ordinary dispatch is still safe."""
        from . import loop

        observed = None
        spot, label, err = self._resolve_target(action, tree)
        if spot and not err and not loop.is_high_risk(action, label):
            check = self._live()
            # A model tap must retain the producer sample it actually saw. A
            # check may veto the candidate but cannot supply a later ticket.
            source = frame.source if frame.source is not None and frame.source.frame_id else check
            if (source.raw != check.raw or source.generation != check.generation
                    or source.mtime_ns > check.mtime_ns):
                return None, False
            pixels = self._pixels(source)
            # Do not learn a new label at an old model coordinate, even
            # for tiny replacements below the usual global MAD threshold.
            same = np.array_equal(loop.resize_to_width(pixels, self.cfg.screen_width), frame.bgr)
            if same:
                observed = self._observe_tap(loop.TapStep(label, *spot), source, pixels)
            # If the scan failed, also fence ordinary model fall-through.
            if not same or (observed is None and self._live().raw != source.raw):
                return None, False
        return observed, True
