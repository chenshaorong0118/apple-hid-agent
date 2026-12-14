"""Run inside candidate tests/ with the original _Task fixture. No real device."""
import pytest
from test_action_cache import _Task


@pytest.mark.parametrize("label", [
    "挂断", "挂掉", "拒接", "拨出", "FaceTime Audio", "Answer", "Decline", "End", "Pay", "付款",
])
def test_call_buttons_do_not_train_cache(tmp_path, label):
    task = _Task(tmp_path)
    # Two model-selected cycles followed by the third anchor only.
    for index in (1, 4, 7):
        task.pages[index] = (label, 600, 400)
    result = task.run()
    assert result["status"] == "done"
    assert task.loop.cfg.action_cache_enabled is True
    assert result["counters"]["cache_hits"] == 0
    assert len(task.hid.history) == task.anchor_count == 7


def test_benign_control_still_accelerates(tmp_path):
    task = _Task(tmp_path)
    result = task.run()
    assert result["counters"]["cache_hits"] == 2
    assert len(task.hid.history) == 9
