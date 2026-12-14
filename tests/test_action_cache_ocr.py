"""Offline, synthetic frames only: OCR evidence for opt-in cached taps."""

import threading
import time
from unittest.mock import Mock

import numpy as np
import pytest

from iphone_hub.cache import has_payment_words
from iphone_hub.screen import ScreenUnavailable
from iphone_hub.uitree import UITreeBuilder


def line(label="Next", x=250, y=250, score=0.99):
    return [[(x - 15, y - 8), (x + 15, y - 8), (x + 15, y + 8), (x - 15, y + 8)], label, score]


def scan(builder, image=None):
    if image is None:
        image = np.full((500, 500, 3), 180, np.uint8)
    return builder.fresh_action_scan(image, deadline=time.monotonic() + 2)


@pytest.mark.parametrize("y", [10, 400], ids=["masked-status-bar", "tiny-body-change"])
def test_full_frame_bypasses_coarse_lru_and_includes_raw_weak_currency(y):
    old = np.full((500, 500, 3), 180, np.uint8)
    current = old.copy()
    current[y - 8:y + 8, 15:45] = 0

    # The ordinary UI tree would hide this marker even on a cache miss.
    def recognize(image):
        rows = [line()]
        if image[y, 30, 0] == 0:
            rows.append(line("￥", 30, y, score=0.03))
        return [r for r in rows if r[2] >= engine.text_score], None

    engine = Mock(side_effect=recognize, text_score=0.5)
    builder = UITreeBuilder()
    builder._ocr = engine
    first = builder.build(old)
    stale = builder.build(current)
    assert stale.cached and stale.elements is first.elements
    assert [e.label for e in stale.elements] == ["Next"]
    assert engine.call_count == 1
    observed = scan(builder, current)
    assert engine.call_count == 2 and engine.text_score == 0.5
    assert observed.labels == ("Next", "￥") and has_payment_words(observed.labels)
    assert observed.find_target("Next", 500, 500) is None
    assert observed.label_at(500, 500) is None
    assert (builder.cache_hits, builder.cache_misses) == (1, 1)
    assert builder.build(current).elements is first.elements


def test_exact_local_match_only_returns_fresh_center():
    builder = UITreeBuilder()
    builder._ocr = Mock(return_value=([line("Ｎext   +1"), line("Next +1", 400)], None))
    result = scan(builder)
    assert result.find_target("next +1", 536, 548) == (500, 500)
    assert result.find_target("next +1", 537, 548) is None  # outside radius
    assert result.find_target("next", 500, 500) is None  # no substring
    assert result.find_target("next 1", 500, 500) is None  # keep punctuation
    assert result.find_target("next +1 (2)", 500, 500) is None  # no bracket fallback
    assert result.label_at(501, 504) == "Ｎext   +1"
    assert result.label_at(535, 500) is None  # nearby, but not hit


@pytest.mark.parametrize("rows", [
    [line(score=0.79)],
    [line(), line("next", x=275, score=0.55)],
    [line(), line("other", x=253)],
    [line(), line("?", y=400, score=0.1)],
    [line(), line("$", y=450)],
    [line(), line("Delete", y=450)],
    [line(), line("支", y=400), line("付", y=440)],
])
def test_uncertain_overlapping_or_risky_never_learn_or_replay(rows):
    builder = UITreeBuilder()
    builder._ocr = Mock(return_value=(rows, None))
    observed = scan(builder)
    assert observed.find_target("Next", 500, 500) is None
    assert observed.label_at(500, 500) is None


@pytest.mark.parametrize("rows", [
    None, [], [line(), line("")], [line(), line(None)], [line(), line(score=float("nan"))],
    [line(), line(score=True)],
    [line(), line(x=999)], [line(), [[(0, 0)] * 4, "bad", 0.99]], [line(), ["truncated"]],
])
def test_no_partial_data_after_bad_ocr(rows):
    builder = UITreeBuilder()
    builder._ocr = Mock(return_value=(rows, None))
    assert scan(builder) is None


def test_failure_restores_score_and_expired_scans_do_not_start():
    builder = UITreeBuilder()
    engine = builder._ocr = Mock(side_effect=RuntimeError("offline"), text_score=0.6)
    for deadline in (0, float("nan"), float("inf")):
        assert builder.fresh_action_scan(np.zeros((2, 2, 3)), deadline=deadline) is None
    engine.assert_not_called()
    assert scan(builder) is None
    assert engine.text_score == 0.6 and engine.call_count == 1


def test_timeout_quarantines_worker_and_never_reuses_late_result():
    release = threading.Event()

    def blocked(_):
        release.wait(5)
        return [line("Late")], None

    builder = UITreeBuilder()
    engine = builder._ocr = Mock(side_effect=blocked, text_score=0.5)
    image = np.full((500, 500, 3), 180, np.uint8)
    try:
        assert builder.fresh_action_scan(image, deadline=time.monotonic() + 0.2) is None
        assert builder._scan_worker.is_alive()
        assert scan(builder, image) is None
        with pytest.raises(ScreenUnavailable):
            builder.build(image)
        assert engine.call_count == 1
    finally:
        release.set()
        builder._scan_worker.join(2)
    assert engine.text_score == 0.5
    engine.side_effect = None
    engine.return_value = ([line("New")], None)
    assert scan(builder, image).labels == ("New",)


def test_busy_ordinary_ocr_is_not_run_concurrently():
    builder = UITreeBuilder()
    engine = builder._ocr = Mock()
    with builder._ocr_lock:
        assert scan(builder) is None
    engine.assert_not_called()


def test_worker_unavailable_releases_gate(monkeypatch):
    builder = UITreeBuilder()
    engine = builder._ocr = Mock()
    monkeypatch.setattr(threading.Thread, "start", Mock(side_effect=RuntimeError("no thread")))
    assert scan(builder) is None
    engine.assert_not_called()
    assert not builder._ocr_lock.locked()
