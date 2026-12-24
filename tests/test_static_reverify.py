"""Unit and loop regressions for post-static fresh-frame pixel re-verification."""

from __future__ import annotations

import json
import time
from concurrent.futures import Future
from unittest.mock import Mock

import cv2
import numpy as np
import pytest

from iphone_hub.brain import BrainReply, ParsedAction
from iphone_hub.hid import MockHID
from iphone_hub.loop import AgentLoop, LoopConfig
from iphone_hub.screen import (
    Frame,
    LiveJPEG,
    MockScreen,
    ScreenUnavailable,
    encode_jpeg,
    verify_static_frame,
)
from iphone_hub.telemetry import RunLogger
from iphone_hub.uitree import UIElement, UITree


def _base_screen(height: int = 800, width: int = 400) -> np.ndarray:
    img = np.full((height, width, 3), 235, dtype=np.uint8)
    cv2.rectangle(img, (20, 8), (110, 34), (40, 40, 40), -1)  # Status bar clock area (< 6%)
    cv2.rectangle(img, (60, 360), (340, 440), (200, 210, 225), -1)  # Target button at (500, 500)
    cv2.putText(img, "Notes", (150, 412), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (25, 25, 25), 2)
    return img


def _events(logger: RunLogger) -> list[dict]:
    return [json.loads(line) for line in logger.events_path.read_text(encoding="utf-8").splitlines()]


class _FakeTreeBuilder:
    def __init__(self, label: str = "Notes", cx: int = 500, cy: int = 500) -> None:
        self.label = label
        self.cx = cx
        self.cy = cy
        self.calls: list[bool] = []

    def build(self, bgr: np.ndarray, *, use_cache: bool = True) -> UITree:
        self.calls.append(use_cache)
        h, w = bgr.shape[:2]
        elem = UIElement(1, "button", self.label, (60, 360, 340, 440), self.cx, self.cy)
        return UITree(w, h, [elem])


class _StaticResumeScreen(MockScreen):
    def __init__(self, initial: np.ndarray, resumed: np.ndarray, *, after_tap: np.ndarray | None = None) -> None:
        super().__init__()
        self._current = initial.copy()
        self._resumed = resumed.copy()
        self._after_tap = after_tap.copy() if after_tap is not None else None
        self.stale = False
        self.connected = True
        self.gen = "100"
        self.wait_calls = 0

    def status(self) -> dict:
        if not self.connected:
            return {
                "airplay_connected": False,
                "has_frame": False,
                "frame_state": "disconnected",
                "frame_generation": self.gen,
                "frame_age_ms": None,
            }
        if self.stale:
            return {
                "airplay_connected": True,
                "has_frame": False,
                "frame_state": "stale",
                "frame_generation": self.gen,
                "frame_age_ms": 5200,
            }
        h, w = self._current.shape[:2]
        return {
            "airplay_connected": True,
            "has_frame": True,
            "frame_state": "live",
            "frame_generation": self.gen,
            "frame_age_ms": 20,
            "width": w,
            "height": h,
        }

    def wait_live_again(self, *, cancelled=lambda: False) -> str:
        self.wait_calls += 1
        assert not cancelled()
        if not self.connected:
            raise ScreenUnavailable("AirPlay disconnected")
        self.stale = False
        self._current = self._resumed.copy()
        self.gen = str(int(self.gen) + 1)
        return self.gen

    def grab(self, target_width: int = 540, **kwargs) -> Frame:
        if self.stale or not self.connected:
            raise ScreenUnavailable("No live AirPlay frame")
        sample = self.live_jpeg()
        return Frame(self._current.copy(), sample.raw, sample.mtime_ns / 1e9, 2.0, sample)

    def wait_settled(self, **kwargs) -> Frame:
        if self._after_tap is not None:
            self._current = self._after_tap.copy()
        return self.grab()

    def live_jpeg(self) -> LiveJPEG:
        h, w = self._current.shape[:2]
        return LiveJPEG(encode_jpeg(self._current), time.time_ns(), self.gen, w, h)


def test_verify_static_frame_allows_status_bar_clock_change_only():
    a = _base_screen()
    b = a.copy()
    # Mutate only top status bar (< 6% height = 48 px)
    cv2.rectangle(b, (15, 4), (140, 40), (220, 220, 220), -1)
    cv2.putText(b, "10:42", (20, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (10, 10, 10), 2)

    ok, metrics = verify_static_frame(a, b, target_norm=(500, 500))
    assert ok is True
    assert metrics["reason"] == "ok"
    assert metrics["body_mad"] == 0.0
    assert metrics["max_block_mad"] == 0.0
    assert metrics["roi_mad"] == 0.0


def test_verify_static_frame_rejects_full_page_change():
    a = _base_screen()
    b = np.full_like(a, 120)
    ok, metrics = verify_static_frame(a, b, target_norm=(500, 500))
    assert ok is False
    assert metrics["reason"] == "body_changed"


def test_verify_static_frame_rejects_small_localized_block_change():
    a = _base_screen()
    b = a.copy()
    # Small price badge in one 8x4 cell (~24x18 px): global body MAD < 1.0, block MAD >= 4.0.
    cv2.rectangle(b, (315, 655), (338, 672), (15, 15, 15), -1)
    ok, metrics = verify_static_frame(a, b, target_norm=(500, 500))
    assert ok is False
    assert metrics["reason"] == "block_changed"
    assert float(metrics["body_mad"]) < 1.0
    assert float(metrics["max_block_mad"]) >= 4.0


def test_verify_static_frame_rejects_target_text_change_below_block_threshold():
    a = _base_screen()
    b = a.copy()
    # Subtle localized mutation right inside the target ROI (body MAD < 1.0, block MAD < 4.0, ROI MAD >= 1.5).
    cv2.rectangle(b, (186, 392), (214, 408), (150, 150, 150), -1)
    ok, metrics = verify_static_frame(a, b, target_norm=(500, 500))
    assert ok is False
    assert metrics["reason"] == "target_changed"
    assert float(metrics["roi_mad"]) >= 1.5


def test_verify_static_frame_rejects_black_shape_and_bad_target():
    a = _base_screen()
    assert verify_static_frame(a, np.zeros_like(a), target_norm=(500, 500))[0] is False
    assert verify_static_frame(a, np.full((400, 800, 3), 200, dtype=np.uint8))[0] is False
    ok, metrics = verify_static_frame(a, a.copy(), target_norm=(1200, 500))
    assert ok is False and metrics["reason"] == "invalid_target"


def test_ocr_static_reverify_executes_safe_tap_without_replanning(tmp_path):
    initial = _base_screen()
    resumed = initial.copy()
    cv2.rectangle(resumed, (15, 4), (140, 40), (245, 245, 245), -1)  # Status bar only
    after_tap = np.full_like(initial, 175)

    screen = _StaticResumeScreen(initial, resumed, after_tap=after_tap)
    hid = MockHID()
    builder = _FakeTreeBuilder(label="Notes", cx=500, cy=500)
    brain = Mock()

    calls = 0

    def decide(**kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            screen.stale = True  # Expired while OCR + planner ran
            return BrainReply("test", "", "", None, [ParsedAction("tap_id", "tap #1", {"id": 1})], 10.0)
        return BrainReply("test", "", "", None, [ParsedAction("done", 'done "ok"', {"answer": "ok"})], 10.0)

    brain.decide.side_effect = decide
    logger = RunLogger(tmp_path)
    result = AgentLoop(
        screen,
        hid,
        brain,
        builder,
        logger,
        LoopConfig(use_ocr=True, auto_orient=False, action_cache_enabled=True),
    ).run("open notes")

    assert result["status"] == "done"
    assert calls == 2  # No extra replanning call after static resume
    assert screen.wait_calls == 1
    assert any(cmd.startswith("tap 500 500") for cmd in hid.history)
    assert result["latencies"]["static_wait_ms"]["count"] == 1
    assert result["latencies"]["reverify_ms"]["count"] == 1
    ev = _events(logger)
    reverified = [e for e in ev if e["kind"] == "static_reverified"]
    assert len(reverified) == 1 and reverified[0]["ok"] is True
    # Privacy default: no label text leaked in events.jsonl
    assert "Notes" not in logger.events_path.read_text(encoding="utf-8")


@pytest.mark.parametrize("change", ["clock", "target", "disconnect", "generation"])
def test_daemon_static_resume_reissues_only_the_reverified_action(tmp_path, monkeypatch, change):
    from iphone_hub.config import Config
    from iphone_hub.controller import HubController

    initial = _base_screen()
    resumed = initial.copy()
    cv2.rectangle(resumed, (15, 4), (140, 40), (245, 245, 245), -1)
    if change == "target":
        cv2.rectangle(resumed, (155, 384), (248, 420), (10, 10, 10), -1)
    screen = _StaticResumeScreen(initial, resumed, after_tap=np.full_like(initial, 175))
    hid = MockHID()
    hub = HubController(Config(runs_dir=tmp_path), screen=screen, hid=hid, mock=True)
    brain = Mock(early=False)
    builder = _FakeTreeBuilder()
    monkeypatch.setattr(hub, "_get_tree_builder", lambda: builder)
    monkeypatch.setattr("iphone_hub.controller.make_backends", lambda *args, **kwargs: (brain, None, True))

    def decide(**kwargs):
        if brain.decide.call_count == 1:
            if change == "generation":
                screen.gen = "101"
            elif change == "disconnect":
                screen.connected = False
            else:
                screen.stale = True
            return BrainReply("offline", "", "", None, [ParsedAction("tap_id", "tap #1", {"id": 1})], 1)
        return BrainReply("offline", "", "", None, [ParsedAction("done", "done", {"answer": "ok"})], 1)

    brain.decide.side_effect = decide
    try:
        assert hub.start_run("offline", max_steps=3, use_jev=False)["ok"]
        hub._job_thread.join(5)
        assert not hub._job_thread.is_alive() and not hub.writers.active
        assert hid.history == (["tap 500 500 45"] if change == "clock" else [])
        result = hub._job_state["summary"]
        if change in ("clock", "target"):
            assert result["status"] == "done" and screen.wait_calls == 1
            assert result["latencies"]["reverify_ms"]["count"] == 1
        else:
            assert result["status"] in ("cancelled", "interrupted")
    finally:
        hub.close()


def test_ocr_static_reverify_rejects_local_page_change_and_replans(tmp_path):
    initial = _base_screen()
    changed = initial.copy()
    cv2.rectangle(changed, (315, 655), (338, 672), (10, 10, 10), -1)  # New corner badge/price

    screen = _StaticResumeScreen(initial, changed)
    hid = MockHID()
    builder = _FakeTreeBuilder(label="Notes", cx=500, cy=500)
    brain = Mock()

    calls = 0

    def decide(**kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            screen.stale = True
            return BrainReply("test", "", "", None, [ParsedAction("tap_id", "tap #1", {"id": 1})], 10.0)
        return BrainReply("test", "", "", None, [ParsedAction("done", 'done "replanned"', {"answer": "replanned"})], 10.0)

    brain.decide.side_effect = decide
    logger = RunLogger(tmp_path)
    result = AgentLoop(
        screen, hid, brain, builder, logger, LoopConfig(use_ocr=True, auto_orient=False),
    ).run("open notes")

    assert result["status"] == "done"
    assert calls == 2
    assert hid.history == []
    assert builder.calls[-1] is False  # Replan forced use_cache=False on fresh frame
    assert any(e["kind"] == "static_reverify_rejected" for e in _events(logger))


@pytest.mark.parametrize(
    "label,actions",
    [
        ("立即支付", [ParsedAction("tap_id", "tap #1", {"id": 1})]),
        ("Notes", [ParsedAction("type", 'type "hi"', {"text": "hi"})]),
        ("Notes", [ParsedAction("done", 'done "finished"', {"answer": "finished"})]),
        ("Notes", [ParsedAction("open", 'open "Notes"', {"app": "Notes"})]),
        (
            "Notes",
            [
                ParsedAction("tap_id", "tap #1", {"id": 1}),
                ParsedAction("tap_id", "tap #1", {"id": 1}),
            ],
        ),
    ],
)
def test_ocr_static_reverify_never_auto_authorizes_high_risk_or_multi_actions(tmp_path, label, actions):
    initial = _base_screen()
    screen = _StaticResumeScreen(initial, initial.copy())
    hid = MockHID()
    builder = _FakeTreeBuilder(label=label, cx=500, cy=500)
    brain = Mock()

    calls = 0

    def decide(**kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            screen.stale = True
            return BrainReply("test", "", "", None, actions, 10.0)
        return BrainReply("test", "", "", None, [ParsedAction("done", 'done "rechecked"', {"answer": "rechecked"})], 10.0)

    brain.decide.side_effect = decide
    logger = RunLogger(tmp_path)
    result = AgentLoop(
        screen, hid, brain, builder, logger, LoopConfig(use_ocr=True, auto_orient=False),
    ).run("guarded")

    assert result["status"] == "done"
    assert calls == 2  # Forced replan instead of executing stale proposal
    assert hid.history == []
    assert "reverify_ms" not in result["latencies"]
    assert not any(e["kind"] == "static_reverified" for e in _events(logger))


def test_ocr_static_stops_safely_on_disconnect_during_wait(tmp_path):
    initial = _base_screen()
    screen = _StaticResumeScreen(initial, initial.copy())
    hid = MockHID()
    builder = _FakeTreeBuilder()
    brain = Mock()

    def decide(**kwargs):
        screen.stale = True
        return BrainReply("test", "", "", None, [ParsedAction("tap_id", "tap #1", {"id": 1})], 10.0)

    def disconnect(*, cancelled=lambda: False):
        screen.connected = False
        raise ScreenUnavailable("AirPlay disconnected")

    screen.wait_live_again = disconnect
    brain.decide.side_effect = decide
    result = AgentLoop(
        screen, hid, brain, builder, RunLogger(tmp_path), LoopConfig(use_ocr=True, auto_orient=False),
    ).run("open notes")

    assert result["status"] == "interrupted"
    assert hid.history == []


def test_ocr_resumes_when_screen_starts_stale(tmp_path):
    initial = _base_screen()
    screen = _StaticResumeScreen(initial, initial.copy())
    screen.stale = True
    hid = MockHID()
    builder = _FakeTreeBuilder()
    brain = Mock()
    brain.decide.return_value = BrainReply("test", "", "", None, [ParsedAction("done", 'done "ok"', {"answer": "ok"})], 5.0)

    result = AgentLoop(
        screen, hid, brain, builder, RunLogger(tmp_path), LoopConfig(use_ocr=True, auto_orient=False),
    ).run("inspect")

    assert result["status"] == "done"
    assert screen.wait_calls == 1
    assert hid.history == []


def test_get_frame_and_tree_fresh_discards_pending_prep(tmp_path):
    old_img = _base_screen()
    new_img = np.full_like(old_img, 180)
    screen = _StaticResumeScreen(new_img, new_img)
    hid = MockHID()
    builder = _FakeTreeBuilder()
    loop = AgentLoop(screen, hid, Mock(), builder, RunLogger(tmp_path), LoopConfig(use_ocr=True, auto_orient=False))

    old_frame = Frame(old_img, encode_jpeg(old_img), 0.1, 1.0)
    stale_future: Future = Future()
    stale_future.set_result(UITree(400, 800, []))
    loop._prep = (old_frame, stale_future)

    got_frame, _ = loop._get_frame_and_tree(fresh=True)
    assert loop._prep is None
    assert np.array_equal(got_frame.bgr, new_img)
    assert builder.calls == [False]
