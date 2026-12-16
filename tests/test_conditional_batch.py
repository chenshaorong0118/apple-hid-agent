import time
from unittest.mock import Mock
import numpy as np
import pytest
from iphone_hub.brain import BrainReply, parse_do_line
from iphone_hub.hid import MockHID
from iphone_hub.loop import AgentLoop, LoopConfig
from iphone_hub.live_brain import actions
from iphone_hub.screen import MockScreen
from iphone_hub.telemetry import RunLogger


@pytest.mark.parametrize("popup", ["none", "before", "keyboard", "before_enter"])
def test_batch_and_interruption(tmp_path, popup):
    screen = MockScreen()
    screen._full = np.full((320, 160, 3), 45, np.uint8)

    class Device(MockHID):
        def tap(self, *args):
            screen._full[200:] = 210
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
        return BrainReply("test", "", "", None, actions(plan), 1)

    brain.decide.side_effect = decide
    loop = AgentLoop(screen, hid, brain, None, RunLogger(tmp_path),
                     LoopConfig(use_ocr=False, fast_settle=True))
    result = loop.run("搜索")
    assert loop._pool is None
    assert len(hid.history) == {"before": 0, "keyboard": 1, "before_enter": 2, "none": 3}[popup]
    assert result["status"] == ("done" if popup == "none" else "interrupted")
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
