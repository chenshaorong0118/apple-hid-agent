"""P2 — run real AgentLoop, guards, OCR matching and producer-frame fences offline."""
from __future__ import annotations

import threading
import time
from unittest.mock import Mock

import numpy as np
import pytest

from iphone_hub import loop as loop_module
from iphone_hub.brain import BrainReply, parse_do_line
from iphone_hub.hid import MockHID
from iphone_hub.loop import AgentLoop, LoopConfig
from iphone_hub.screen import LiveJPEG, MockScreen, encode_jpeg, wait_settled_jpeg
from iphone_hub.telemetry import RunLogger
from iphone_hub.uitree import UITreeBuilder


def _line(label, x, y, score=0.99):
    # Raw mock OCR quadrilateral for a 200 x 400 producer.
    x, y = x / 5, y / 2.5
    return [[x-4, y-5], [x+4, y-5], [x+4, y+5], [x-4, y+5]], label, score


class _Screen(MockScreen):
    def __init__(self):
        self._full = np.full((400, 200, 3), 50, np.uint8)
        self.stamp = time.time_ns()
        self.observed_generation = "0"

    def live_jpeg(self):
        h, w = self._full.shape[:2]
        return LiveJPEG(encode_jpeg(self._full), self.stamp, self.observed_generation, w, h)


class _Task:
    """Two complete cycles, then one model anchor. The model never requests a third tail."""

    def __init__(self, tmp_path, *, length=2, enabled=True, budget=18, fixed=False):
        self.screen, self.hid, self.brain = _Screen(), MockHID(), Mock()
        self.builder, self.stop = UITreeBuilder(), threading.Event()
        self.index, self.length = 0, length
        self.anchor_count = 2 * (length + 1) + 1
        self.pages = []
        for cycle in range(3):
            # Deliberate 45/1000 motion on a one-step tail: bounded OCR still finds
            # it, but an actual fixed-coordinate ABAB must NOT bypass LoopGuard.
            dx = 45 if length == 1 and cycle == 1 and not fixed else 0
            self.pages.extend([("菜单", 200, 300), ("详情", 600+dx, 400), ("返回", 350, 750)][:length+1])
        self.pages.append(("结束", 500, 500))
        self.script = [[f"tap {x} {y}"] for _, x, y in self.pages[:self.anchor_count]]
        self.fault = ""
        self.at = self.anchor_count
        self.brain.decide.side_effect = self.decide
        self.builder._ocr = self.rows
        self.builder.fresh_action_scan = Mock(wraps=self.builder.fresh_action_scan)
        self.builder.build = Mock(wraps=self.builder.build)
        self.hid.tap = self.tap
        self.loop = AgentLoop(
            self.screen, self.hid, self.brain, self.builder, RunLogger(tmp_path, run_id="cache", goal="test"),
            LoopConfig(max_steps=budget, safety_confirm=False, action_cache_enabled=enabled),
            stop_event=self.stop, on_event=self.on_event,
        )

    def decide(self, **kwargs):
        lines = self.script.pop(0) if self.script else ["done finished"]
        return BrainReply("test", "", "", "plan", [parse_do_line(line) for line in lines], 0)

    def rows(self, pixels):
        name, x, y = self.pages[self.index]
        lines = [_line(name, x, y)]
        if self.index == self.at:
            if self.fault == "duplicate":
                lines.append(_line(name, x+50, y))
            elif self.fault == "weak":
                lines = [_line(name, x, y, 0.72)]
            elif self.fault == "confusable":
                lines = [_line(name + "页", x, y)]
            elif self.fault == "far":
                lines = [_line(name, x+100, y)]
            elif self.fault == "risk":
                lines.append(_line("删除", 100, 900))
            elif self.fault == "timeout" and threading.current_thread().name == "action-ocr":
                raise TimeoutError
            elif self.fault == "stop":
                self.stop.set()
        if pixels[10, 10, 0] >= 230:
            lines.append(_line("¥9", 50, 25))  # Outside target ROI and inside masked status bar.
        return lines, None

    def tap(self, x, y, hold_ms=45):
        hit_fault = self.index == self.at
        result = MockHID.tap(self.hid, x, y, hold_ms)
        if hit_fault and self.fault == "rejected":
            result.ok = False
            return result
        self.index += 1
        if not (hit_fault and self.fault in {"noop", "clock"}):
            self.screen._full[:] = 50 + 60 * (self.index % (self.length + 1))
        elif self.fault == "clock":
            self.screen._full[:16, :] = 245
        if self.index == self.at and self.fault == "price":
            self.screen._full[6:14, 6:14] = 250
        if hit_fault and self.fault == "unknown":
            result.outcome_unknown = True  # even an apparent OK cannot authorize replay
        if hit_fault and self.fault == "raise":
            raise TimeoutError
        if hit_fault and self.fault == "missing":
            self.loop.cfg.settle_timeout_s = 0.015
        else:
            self.screen.stamp = time.time_ns()  # one new producer stamp, then static VFR
        return result

    def on_event(self, event):
        if self.index != self.at:
            return
        if self.fault == "redirect" and event.get("event") == "settled":
            self.screen._full[:] = 175
            self.screen.stamp = time.time_ns()
        if event.get("event") != "decision":
            return
        if event.get("model") == "local-action-cache":
            if self.fault == "late-price":
                self.screen._full[6:14, 6:14] = 250
                self.screen.stamp = time.time_ns()
            elif self.fault == "stale":
                self.screen.stamp -= 4_000_000_000
            elif self.fault == "generation":
                self.screen.observed_generation = "1"
            elif self.fault == "orientation":
                self.hid.orient = 1
            elif self.fault == "offline":
                self.hid.ble_connected = False
            elif self.fault == "probe":
                self.screen.status = Mock(side_effect=TimeoutError("probe"))
            elif self.fault == "black":
                self.screen._full[:] = 0

    def run(self, fault="", offset=0):
        self.fault = fault
        self.at += offset
        result = self.loop.run("test")
        assert not self.loop.cache.trail
        return result


@pytest.fixture(autouse=True)
def _fast_settle(monkeypatch):
    # Only collapse the quiet period; the real deadline, JPEG and producer
    # timestamp checks still run. A dedicated case keeps the actual 320 ms.
    def fast(*args, **kwargs):
        return wait_settled_jpeg(*args, **kwargs, stable_ms=0)
    monkeypatch.setattr(loop_module, "wait_settled_jpeg", fast)


@pytest.mark.parametrize("length", [1, 2])
def test_two_complete_cycles_then_one_step_per_round(tmp_path, monkeypatch, length):
    task = _Task(tmp_path, length=length)
    if length == 1:
        monkeypatch.setattr(loop_module, "wait_settled_jpeg", wait_settled_jpeg)
    result = task.run()
    assert result["status"] == "done"
    assert result["counters"]["cache_hits"] == length
    assert result["counters"]["actions"] == len(task.hid.history) == task.anchor_count + length
    assert task.brain.decide.call_count == task.anchor_count + 1
    assert task.hid.history == [f"tap {x} {y} 45" for _, x, y in task.pages[:-1]]
    assert task.builder.fresh_action_scan.call_count == len(task.hid.history)


def test_default_off_does_no_extra_ocr_or_actions(tmp_path):
    assert LoopConfig().action_cache_enabled is False
    task = _Task(tmp_path, enabled=False)
    assert task.run()["counters"]["cache_hits"] == 0
    assert len(task.hid.history) == task.anchor_count
    task.builder.fresh_action_scan.assert_not_called()


@pytest.mark.parametrize("fault", ["weak", "duplicate", "confusable", "far", "risk", "timeout", "late-price", "redirect"])
@pytest.mark.parametrize("offset", [0, 1])
def test_handoff_whole_screen_then_fresh_planner(tmp_path, fault, offset):
    task = _Task(tmp_path)
    result = task.run(fault, offset)
    assert result["status"] == "done"
    assert result["counters"]["cache_hits"] == offset
    assert len(task.hid.history) == task.anchor_count + offset
    assert task.brain.decide.call_args.kwargs["use_planner"]
    assert task.builder.build.call_args.kwargs["use_cache"] is False
    if fault == "late-price":
        assert "¥9" in task.brain.decide.call_args.kwargs["tree_listing"]


def test_stale_benign_tree_cannot_hide_price_outside_target(tmp_path):
    task = _Task(tmp_path)
    assert task.run("price")["counters"]["cache_hits"] == 0
    assert len(task.hid.history) == task.anchor_count
    assert "¥9" in task.brain.decide.call_args.kwargs["tree_listing"]
    # Positive control for the regression: ordinary LRU would still authorize
    # a plausible-looking name and would not see that new price at all.
    stale = task.builder.build(task.screen._full)
    assert stale.cached and "详情" in stale.listing() and "¥9" not in stale.listing()


@pytest.mark.parametrize("fault", ["stop", "stale", "generation", "orientation", "offline", "black", "probe"])
def test_stop_or_unsafe_live_screen_never_dispatches(tmp_path, fault):
    task = _Task(tmp_path)
    result = task.run(fault)
    assert result["status"] == ("cancelled" if fault == "stop" else "interrupted")
    assert len(task.hid.history) == task.anchor_count
    assert result["counters"]["cache_hits"] == 0


@pytest.mark.parametrize("fault", ["rejected", "unknown", "raise", "noop", "clock", "missing"])
def test_no_second_tap_or_false_hit_without_ack_and_visible_change(tmp_path, fault):
    task = _Task(tmp_path)
    result = task.run(fault)
    assert len(task.hid.history) == task.anchor_count + 1
    assert result["counters"]["cache_hits"] == 0
    if fault in {"unknown", "raise", "missing"}:
        assert result["status"] == "interrupted"
        if fault == "missing":
            assert result["outcome"] == "sent" and result["observation"] == "timeout"
        else:
            assert result["outcome_unknown"] and result["outcome"] == "outcome_unknown"
    else:
        assert task.brain.decide.call_args.kwargs["use_planner"]


@pytest.mark.parametrize("fault", ["rejected", "unknown", "noop", "mixed", "weak"])
def test_non_evidence_cannot_train_a_replay(tmp_path, fault):
    task = _Task(tmp_path)
    if fault == "mixed":
        task.script[1].insert(0, "wait 0")
    result = task.run(fault, 1-task.anchor_count)
    assert result["counters"]["cache_hits"] == 0
    assert len(task.hid.history) <= task.anchor_count


def test_loop_guard_has_precedence_over_both_learning_and_replay(tmp_path):
    fixed = _Task(tmp_path / "learn", length=1, fixed=True)
    assert fixed.run()["counters"]["blocked_loops"] >= 1
    assert len(fixed.hid.history) < fixed.anchor_count
    # During training the label moved 45/1000, at takeover it stays at
    # its last position. A cached tap would complete a fixed ABAB.
    task = _Task(tmp_path / "replay", length=1)
    task.pages[task.anchor_count] = task.pages[3]
    result = task.run()
    assert result["counters"]["blocked_loops"] == 1
    assert result["counters"]["cache_hits"] == 0
    assert len(task.hid.history) == task.anchor_count


def test_budget_also_counts_local_steps(tmp_path):
    task = _Task(tmp_path, budget=8)
    result = task.run()
    assert result["status"] == "max_steps"
    assert result["counters"]["cache_hits"] == 1
    assert result["counters"]["actions"] == len(task.hid.history) == 8


def test_repeat_guard_after_noop_in_cache(tmp_path):
    task = _Task(tmp_path)
    task.script.append(["tap 600 400"])
    result = task.run("noop")
    assert result["counters"]["blocked_repeats"] == 1
    assert len(task.hid.history) == task.anchor_count + 1


@pytest.mark.parametrize("change", ["price", "benign-replacement"])
def test_tiny_change_after_model_decision_cannot_relabel_an_old_coordinate(tmp_path, change):
    task = _Task(tmp_path)
    task.script = [["tap 200 300"]]

    def replace(event):
        if event.get("event") == "decision":
            if change == "price":
                task.screen._full[6:14, 6:14] = 250
            else:
                # Same coordinate, different benign OCR label. Global MAD barely moves.
                task.screen._full[116:124, 36:44] = 180
                task.pages[0] = ("详情", 200, 300)

    task.loop.on_event = replace
    result = task.run()
    assert result["status"] == "done"
    assert not task.hid.history
    task.builder.fresh_action_scan.assert_not_called()
    assert task.brain.decide.call_args.kwargs["use_planner"]
    expected = "¥9" if change == "price" else "详情"
    assert expected in task.brain.decide.call_args.kwargs["tree_listing"]


@pytest.mark.parametrize("name", ["Call", "Dial", "Hang up", "End Call", "拨打", "通話", "掛斷", "Send", "发送", "發送"])
def test_ordinary_model_may_tap_but_call_and_send_targets_never_train(tmp_path, name):
    task = _Task(tmp_path)
    for i in (1, 4, 7):
        task.pages[i] = (name, 600, 400)
    task.loop.cache.add = Mock(wraps=task.loop.cache.add)
    result = task.run()
    assert result["counters"]["cache_hits"] == 0
    assert len(task.hid.history) == task.anchor_count
    assert all(call.args[0] != name for call in task.loop.cache.add.call_args_list)


@pytest.mark.parametrize("fault", ["", "late-price", "unknown"])
def test_cache_uses_real_gate_without_substituting_probe_frames(tmp_path, fault):
    from dataclasses import replace

    from iphone_hub.config import Config
    from iphone_hub.controller import HubController
    from iphone_hub.manual_control import ControlDenied
    from iphone_hub.task_device import TaskDevice

    task = _Task(tmp_path)
    hub = HubController(Config(runs_dir=tmp_path), screen=task.screen, hid=task.hid, mock=True)
    raw_grab = task.screen.grab

    def grab(target_width=540):
        # This synthetic VFR source keeps a single producer stamp until each tap.
        return replace(raw_grab(target_width), source=task.screen.live_jpeg())

    task.screen.grab = grab
    with hub._job_lock:
        owner = hub.writers.claim_locked("run")
    device = TaskDevice(hub, owner)
    task.loop = AgentLoop(device, device, task.brain, task.builder, task.loop.logger, task.loop.cfg,
                          stop_event=task.stop, on_event=task.on_event)
    try:
        result = task.run(fault)
        if fault == "unknown":
            assert result["outcome_unknown"] and len(task.hid.history) == task.anchor_count + 1
            assert not hub.writers.active and hub.manual.status()["needs_observation"]
            with pytest.raises(ControlDenied):
                hub.manual.frame()
            task.screen.stamp = time.time_ns()
            hub.manual.frame()
            assert not hub.manual.status()["needs_observation"]
        else:
            hits = 0 if fault else task.length
            assert result["status"] == "done" and result["counters"]["cache_hits"] == hits
            assert len(task.hid.history) == task.anchor_count + hits
    finally:
        hub.close()
