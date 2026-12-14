"""Exercise the real AgentLoop; only the synthetic screen, OCR, model and HID are fake."""
import time
from unittest.mock import Mock

import pytest

from iphone_hub import loop
from iphone_hub.cache import TapStep
from iphone_hub.screen import wait_settled_jpeg
from test_action_cache import _Task, _line


@pytest.fixture(autouse=True)
def short_quiet_window(monkeypatch):
    # Only these additional cases use zero delay. The supplied independent suite
    # in test_review_call_targets.py uses the production 320 ms quiet window.
    def settle(*args, **kwargs):
        return wait_settled_jpeg(*args, **kwargs, stable_ms=0)

    monkeypatch.setattr(loop, "wait_settled_jpeg", settle)


def _expected(task, count):
    return [f"tap {x} {y} 45" for _, x, y in task.pages[:count]]


@pytest.mark.parametrize("label", [
    "拒 接", "掛 斷", "掛掉", "撥出", "语音聊天", "視訊通話", "FaceTime",
    "掛電話", "接电话", "回撥", "回电", "接起", "Ring Back", "结束", "結束",
    "fAcE-Time / AuDiO", "A.n S-Wer", "ＤｅＣＬＩＮＥ", "End!",
])
def test_call_variants_are_never_training_evidence(tmp_path, label):
    task = _Task(tmp_path)
    for i in (1, 4, 7):
        task.pages[i] = (label, 600, 400)
    task.loop.cache.add = Mock(wraps=task.loop.cache.add)
    result = task.run()
    assert result["status"] == "done" and result["counters"]["cache_hits"] == 0
    # The model keeps its requested taps, even with safety_confirm=False.
    assert task.hid.history == _expected(task, 7)
    assert not any(c.args[1:] == (600, 400) for c in task.loop.cache.add.call_args_list)


class _Context(_Task):
    """Overlay call text outside the target and in the ordinary tree's ignored status strip."""

    def __init__(self, folder, labels, at):
        super().__init__(folder)
        self.labels = labels
        self.show_at = at

    def tap(self, x, y):
        result = super().tap(x, y)
        if self.index == self.show_at:
            self.screen._full[6:14, 56:64] = 250
            self.screen.stamp = time.time_ns()
        return result

    def rows(self, pixels):
        rows, _ = super().rows(pixels)
        if pixels[10, 60, 0] > 230:
            rows.extend(_line(word, 300 + i * 100, 25) for i, word in enumerate(self.labels))
        return rows, None


# One OCR box can cover both a control and its timer, in either order.
_END_AND_TIMER = [
    ("End 00:12",), ("00:12 结束",), ("00:12 結束",),
    ("End00:12",), ("00:12 — eNd!",), ("Ｅｎｄ：００：１２",),
    ("（結 束） 00：12",), ("结束 · 01:02:03",), ("01:02:03 — End",),
]


@pytest.mark.parametrize("labels", [
    ("来电",), ("來電",), ("通話中",), ("Incoming Call",), ("Decline",),
    ("Face", "Time", "Audio"), ("语", "音", "聊", "天"), ("接", "聽"),
    ("A", "n", "swer"), ("結", "束", "通", "話"), ("Mute", "Speaker", "Keypad"),
    *_END_AND_TIMER,
])
def test_call_context_arriving_after_first_cached_tap_hands_back_fresh_frame(tmp_path, labels):
    # "详情" is accepted, then a call banner appears. The next target "返回"
    # is still visible and at the expected center, so label-only checks would fail.
    task = _Context(tmp_path, labels, at=8)
    result = task.run()
    assert result["status"] == "done" and result["counters"]["cache_hits"] == 1
    assert task.hid.history == _expected(task, 8)
    planner = task.brain.decide.call_args.kwargs
    assert planner["use_planner"] and planner["jpeg_bytes"] == task.screen.grab().jpeg
    assert "返回" in planner["tree_listing"] and all(f'"{w}"' in planner["tree_listing"] for w in labels)
    assert task.builder.build.call_args.kwargs["use_cache"] is False
    # Confirm the negative control: legacy tree reuse would have hidden the banner.
    old = task.builder.build(task.screen._full)
    assert old.cached and all(f'"{w}"' not in old.listing() for w in labels)


@pytest.mark.parametrize("labels", [("Face", "Time"), *_END_AND_TIMER])
def test_call_context_during_learning_breaks_an_otherwise_identical_chain(tmp_path, labels):
    # Only the second training pass has a banner; the third pass is visually safe.
    task = _Context(tmp_path, labels, at=4)
    result = task.run()
    assert result["status"] == "done" and result["counters"]["cache_hits"] == 0
    assert task.hid.history == _expected(task, 7)


@pytest.mark.parametrize("at", [4, 8], ids=["learning", "replay"])
@pytest.mark.parametrize("label", [
    "End date 12:30", "结束日期 12:30", "結束日期 12:30", "Weekend 00:12",
    "00:12", "End 08:00–10:00", "2026-12-14 12:30",
])
def test_clock_or_calendar_row_does_not_stop_normal_replay(tmp_path, label, at):
    task = _Context(tmp_path, (label,), at=at)
    result = task.run()
    assert result["status"] == "done" and result["counters"]["cache_hits"] == 2
    assert task.hid.history == _expected(task, 9)


def test_transient_call_before_first_candidate_discards_entire_tail(tmp_path):
    task = _Context(tmp_path, ("接", "听"), at=7)
    task.script.append(["wait 0"])
    settle = task.screen.wait_settled

    def cleared(**kwargs):
        # The model waited once. Clearing the call banner is not permission to
        # resume either of the old pending taps, even though both labels still fit.
        task.screen._full[:] = 110
        task.screen.stamp = time.time_ns()
        return settle(**kwargs)

    task.screen.wait_settled = cleared
    result = task.run()
    assert result["status"] == "done" and result["counters"]["cache_hits"] == 0
    assert task.hid.history == _expected(task, 7)
    handoff, after = task.brain.decide.call_args_list[-2:]
    assert handoff.kwargs["use_planner"] and '"接"' in handoff.kwargs["tree_listing"]
    assert '"接"' not in after.kwargs["tree_listing"]
    assert task.builder.fresh_action_scan.call_count == 8


def test_replay_rejects_even_an_injected_unsafe_hint(tmp_path):
    # Test admission separately from learning; both OCR and the hint agree.
    task = _Task(tmp_path)
    task.pages[7] = ("Decline", 600, 400)
    tail = (TapStep("decline", 600, 400), TapStep("返回", 350, 750))
    task.loop.cache.steps = lambda _: tail if task.index == 7 else ()
    result = task.run()
    assert result["counters"]["cache_hits"] == 0 and task.hid.history == _expected(task, 7)
    assert "Decline" in task.brain.decide.call_args.kwargs["tree_listing"]


@pytest.mark.parametrize("label", ["Weekend", "Calendar", "End date", "结束日期", "結束日期"])
def test_ordinary_labels_still_allow_both_cached_taps(tmp_path, label):
    # A Phone navigation heading alone is not a call in progress.
    task = _Context(tmp_path, ("Phone",), at=7)
    for i in (1, 4, 7):
        task.pages[i] = (label, 600, 400)
    assert task.run()["counters"]["cache_hits"] == 2
    assert task.hid.history == _expected(task, 9)


@pytest.mark.parametrize("enabled", [False, True])
def test_default_off_or_unavailable_fresh_ocr_preserves_model_only_actions(tmp_path, enabled):
    task = _Task(tmp_path, enabled=enabled)
    task.builder.fresh_action_scan.return_value = None
    assert task.run()["counters"]["cache_hits"] == 0
    assert task.hid.history == _expected(task, 7)
    if not enabled:
        task.builder.fresh_action_scan.assert_not_called()
