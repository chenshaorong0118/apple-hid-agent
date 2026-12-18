import base64
import json
import threading
import time
from unittest.mock import Mock
import numpy as np
import pytest
from iphone_hub.brain import BrainReply, parse_do_line
from iphone_hub.config import Config
from iphone_hub.hid import HIDResult, MockHID
from iphone_hub.loop import AgentLoop, LoopConfig
from iphone_hub.live_brain import GeminiFlashGridBrain, actions
from iphone_hub.screen import MockScreen
from iphone_hub.telemetry import RunLogger


@pytest.mark.parametrize("popup", ["none", "before", "keyboard", "before_enter", "timeout"])
def test_batch_and_interruption(tmp_path, popup):
    screen = MockScreen()
    screen._full = np.full((320, 160, 3), 45, np.uint8)

    class Device(MockHID):
        def tap(self, *args):
            screen._full[200:] = 48 if popup == "timeout" else 210
            if popup == "keyboard":
                screen._full[:180] = 200
            return super().tap(*args)

        def type_text(self, text):
            if popup == "before_enter":
                screen._full[:] = 150
            return super().type_text(text)

    hid = Device()
    brain = Mock(grid_ms=0)
    steps = [{"action": "tap", "x": 110, "y": 121, "label": "搜索栏"},
             {"action": "wait_keyboard"}, {"action": "type", "text": "你好"},
             {"action": "key", "text": "enter"}]

    def decide(**kw):
        if popup == "before":
            time.sleep(.05)
            screen._full[:] = 190
        plan = {"action": "done"} if hid.history else {"action": "sequence", "steps": steps}
        proposal = actions(plan)
        if not hid.history and popup == "timeout":
            proposal[1].args["seconds"] = .1
        if hid.history and popup != "none":
            assert kw["jpeg_bytes"] == screen.grab().jpeg
            assert "Do NOT replay" in kw["history"][-1]
            assert "already executed" in kw["history"][-1]
        return BrainReply("test", "", "", None, proposal, 1)

    brain.decide.side_effect = decide
    logger = RunLogger(tmp_path, persist_sensitive=True)
    loop = AgentLoop(screen, hid, brain, None, logger,
                     LoopConfig(use_ocr=False, fast_settle=True))
    result = loop.run("搜索")
    assert loop._pool is None
    assert len(hid.history) == {"before": 0, "keyboard": 1, "timeout": 1, "before_enter": 2, "none": 3}[popup]
    assert result["status"] == ("interrupted" if popup == "before" else "done")
    assert brain.decide.call_count == (1 if popup == "before" else 2)
    events = [e for e in read_events(logger) if e["kind"] == "batch_interrupted"]
    if popup in {"keyboard", "timeout", "before_enter"}:
        assert hid.history[0].startswith("tap ") and sum(h.startswith("tap ") for h in hid.history) == 1
        assert not any(h.startswith("key ") for h in hid.history)
        if popup == "before_enter":
            assert hid.history[1].startswith("w:")
        event, = events
        assert event["step"] == 1 and event["completed"] == len(hid.history)
        assert event["pending_kind"] == ("key" if popup == "before_enter" else "wait_keyboard")
        assert event["reason"]
    else:
        assert not events
    if popup == "none":
        assert result["counters"]["batch_saved_calls"] == 2
        assert "visual_completion_ms" in result["latencies"]
    brain.close.assert_called_once()


def test_wait_syntax():
    assert parse_do_line("wait_keyboard").args["seconds"] == 1.5
    assert parse_do_line("wait_change 0.25").args["seconds"] == .25


def test_high_risk_even_if_auto_confirm(tmp_path):
    hid = MockHID()
    brain = Mock(grid_ms=0)
    plan = actions({"action": "tap", "label": "确认支付", "x": 300, "y": 400})
    brain.decide.return_value = BrainReply("mock", "", "", None, plan, 1)
    confirm = Mock(return_value=False)
    loop = AgentLoop(MockScreen(), hid, brain, None, RunLogger(tmp_path),
                     LoopConfig(use_ocr=False, safety_confirm=False), confirm_fn=confirm)
    assert loop.run("检查订单")["status"] == "interrupted"
    confirm.assert_called_once()
    assert not hid.history


def test_unicode_with_existing_focus_does_not_require_keyboard(tmp_path):
    hid = MockHID()
    brain = Mock(grid_ms=0)
    brain.decide.side_effect = [BrainReply("mock", "", "", None, actions(plan), 1) for plan in (
        {"action": "type", "text": "你好"}, {"action": "done"})]
    loop = AgentLoop(MockScreen(), hid, brain, None, RunLogger(tmp_path),
                     LoopConfig(use_ocr=False, fast_settle=True))
    summary = loop.run("在已有焦点的输入框键入你好")
    assert summary["status"] == "done" and len(hid.history) == 1
    stages = summary["latencies"]
    assert stages["first_action_ms"]["p50_ms"] <= stages["first_action_ack_ms"]["p50_ms"]
    assert stages["first_observation_ms"]["p50_ms"] <= stages["visual_completion_ms"]["p50_ms"]


def test_expired_proposal_reobserves_without_sending(tmp_path):
    class Screen(MockScreen):
        stale = False

        def status(self):
            state = super().status()
            if self.stale:
                state.update(frame_state="stale", frame_age_ms=4000, has_frame=False)
            return state

        def wait_live_again(self, *, cancelled):
            assert self.stale and not cancelled()
            self.stale = False
            return "0"

    hid, screen = MockHID(), Screen()
    brain = Mock(grid_ms=0, early=True)
    def decide(**kwargs):
        if not kwargs["history"]:
            screen.stale = True
            plan = {"action":"tap", "x":300, "y":400, "label":"Settings"}
        else:
            assert not screen.stale and brain.close.called
            plan = {"action":"done", "text":"verified"}
        return BrainReply("test", "", "", None, actions(plan), 1)

    brain.decide.side_effect = decide
    result = AgentLoop(screen, hid, brain, None, RunLogger(tmp_path),
                       LoopConfig(use_ocr=False, fast_settle=True)).run("inspect")
    assert result["status"] == "done" and not hid.history
    assert result["latencies"]["static_wait_ms"]["count"] == 1


def read_events(logger):
    return [json.loads(line) for line in logger.events_path.read_text(encoding="utf8").splitlines()]


@pytest.mark.parametrize("failure", ["unknown", "ambiguous", "stop", "size", "disconnect", "safety"])
def test_mid_batch_hard_failures(tmp_path, failure):
    screen = MockScreen()
    screen._full = np.full((320, 160, 3), 45, np.uint8)
    stop = threading.Event()

    class Device(MockHID):
        def tap(self, *args):
            screen._full[200:] = 210
            if failure == "stop":
                stop.set()
            elif failure == "size":
                screen._full = screen._full[:280]
            elif failure == "disconnect":
                screen._full[:] = 0
            return super().tap(*args)

        def type_text(self, text):
            super().type_text(text)
            return HIDResult(failure == "ambiguous", "type", "no ACK", 1, outcome_unknown=True)

    hid = Device()
    batch = actions({"action": "sequence", "steps": [
        {"action": "tap", "x": 200, "y": 300, "label": "field"},
        {"action": "wait_keyboard"}, {"action": "type", "text": "abc"},
        {"action": "key", "text": "enter"}]})
    if failure == "safety":
        batch[2] = actions({"action": "tap", "x": 50, "y": 80, "label": "\u786e\u8ba4\u652f\u4ed8"})[0]
    brain = Mock(grid_ms=0)
    brain.decide.return_value = BrainReply("test", "", "", None, batch, 1)
    logger = RunLogger(tmp_path)
    confirm = Mock(return_value=False)
    result = AgentLoop(screen, hid, brain, None, logger, LoopConfig(use_ocr=False, fast_settle=True),
                       stop_event=stop, confirm_fn=confirm).run("inspect")
    assert result["status"] == ("cancelled" if failure == "stop" else "interrupted")
    if failure == "safety":
        confirm.assert_called_once()
    assert hid.history == ["tap 200 300 45"] + (["w:abc"] if failure in {"unknown", "ambiguous"} else [])
    brain.decide.assert_called_once()
    assert not any(e["kind"] == "batch_interrupted" for e in read_events(logger))


@pytest.mark.parametrize("debug", [False, True])
def test_frame_alignment(tmp_path, monkeypatch, debug):
    monkeypatch.delenv("SAVE_DEBUG_FRAMES", raising=False)
    if debug:
        monkeypatch.setenv("SAVE_DEBUG_FRAMES", "1")
    cfg = Config.load(tmp_path / "missing.env")
    assert cfg.save_debug_frames is debug and not LoopConfig().save_debug_frames
    cfg.gemini_api_key = "offline"
    brain = GeminiFlashGridBrain(cfg)
    brain.http = Mock()
    response = brain.http.getresponse.return_value
    response.status = 200
    response.read.side_effect = [
        json.dumps({"candidates": [{"content": {"parts": [
            {"functionCall": {"name": "propose", "args": plan}}]}}]}).encode()
        for plan in [{"action": "home"}, {"action": "done"}]]
    screen = MockScreen()
    screen._full = np.full((320, 160, 3), 45, np.uint8)
    first = screen.grab().jpeg
    original = screen.live_jpeg

    def sample():
        frame = original()
        screen._full[:] = 100
        return frame

    screen.live_jpeg = sample
    logger = RunLogger(tmp_path, goal="inspect", persist_sensitive=debug)
    result = AgentLoop(screen, MockHID(), brain, None, logger,
                       LoopConfig(use_ocr=False, fast_settle=True, save_debug_frames=debug)).run("inspect")
    assert result["status"] == "done"
    files = {p.name: p.read_bytes() for p in logger.steps_dir.glob("*.jpg")}
    events = read_events(logger)
    assert any(e.get("stage") == "settle_ms" and (not debug or e["mode"] == "quiet") for e in events)
    alignment = [e for e in events if e["kind"] == "frame_alignment"]
    if not debug:
        assert not files and not alignment and not logger.steps_dir.exists()
        assert result["goal"] == "inspect"
        assert all("inspect" not in p.read_text() for p in logger.root.iterdir())
        return
    payload = json.loads(brain.http.request.call_args_list[0].args[2])
    sent = base64.b64decode(payload["contents"][0]["parts"][0]["inlineData"]["data"])
    assert sent != first
    assert files == {"step_001_sent.jpg": sent, "step_001_first_after.jpg": first,
                     "step_001_settled.jpg": screen.grab().jpeg}
    event, = alignment
    assert event["step"] == 1 and event["mad"] == 55
    assert event["sent_ts"] <= event["first_after_ts"] <= event["settled_ts"]
