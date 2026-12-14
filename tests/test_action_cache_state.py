"""Step B: only consecutive, spatially stable, model-confirmed taps count."""
import pytest

from iphone_hub.cache import ActionCache, TapStep, has_payment_words, normalized_label


def _record(cache, *labels):
    for label in labels:
        cache.add(label, 500, 500)


@pytest.mark.parametrize("length", [1, 2, 3, 4])
def test_only_third_anchor_offers_exact_completed_tail(length):
    cache = ActionCache()
    tail = ["详情", "下一页", "收藏", "返回"][:length]
    _record(cache, "更多", *tail, "更多")
    assert not cache.steps("更多")
    _record(cache, *tail)
    assert not cache.steps("更多")
    _record(cache, "更多")
    assert cache.tail("更多") == tail
    assert not cache.steps("详情")
    cache.gap()  # consumed by the caller before automatic taps begin
    _record(cache, "更多")
    assert not cache.steps("更多")


@pytest.mark.parametrize(("first", "second"), [
    ([], []),
    (["b"], ["b", "c"]),
    (["b", "c"], ["b"]),
    (["b", "c"], ["b", "d"]),
    (["b", "c", "d"], ["b", "d", "c"]),
    (["b"], ["b!"]),
    (list("bcdef"), list("bcdef")),
    (list("bcdef"), list("bcdeg")),
])
def test_never_use_common_prefix_or_truncate(first, second):
    cache = ActionCache()
    _record(cache, "a", *first, "a", *second, "a")
    assert not cache.steps("a")


def test_precise_per_occurrence_positions_and_normalized_text():
    cache = ActionCache()
    for offset in (0, 12):
        cache.add("Ｍｅｎｕ", 350, 300)
        cache.add("View  Item", 300 + offset, 50)
        cache.add("View\tItem", 320, 900 + offset)
    cache.add("menu", 349, 299)
    assert cache.steps("MENU") == (TapStep("view item", 312, 50), TapStep("view item", 320, 912))
    assert normalized_label(" Ｃ＋＋ ") != normalized_label("C")


def test_reject_drifting_anchors_and_distant_targets_even_if_named_identically():
    cache = ActionCache()
    for x in (400, 450):
        cache.add("menu", x, 750)
        cache.add("more", 55, 320)
    cache.add("menu", 500, 750)  # 50 between neighbors but 100 end-to-end
    assert not cache.steps("menu")
    cache.gap()
    _record(cache, "menu", "more", "menu")
    cache.add("more", 545, 545)  # diagonal exceeds Euclidean radius 60
    _record(cache, "menu")
    assert not cache.steps("menu")


@pytest.mark.parametrize("invalid", [
    ("  ", 100, 200), ("x" * 129, 100, 200), ("删除", 100, 200),
    ("click", -1, 200), ("click", 400, 1001), ("click", False, 30),
])
def test_gap_or_bad_tap_cannot_be_skipped(invalid):
    cache = ActionCache()
    _record(cache, "menu", "next")
    cache.add(*invalid)
    assert not cache.trail
    _record(cache, "menu", "next")
    cache.gap()
    _record(cache, "menu", "next", "menu")
    assert not cache.steps("menu")


def test_bounded_and_independent_even_after_long_run():
    cache = ActionCache()
    _record(cache, *(str(i) for i in range(500)))
    _record(cache, *"abcdeabcdea")
    assert len(cache.trail) == 11
    assert cache.tail("a") == list("bcde")
    assert not ActionCache().steps("a")
    with pytest.raises(ValueError):
        ActionCache(max_tail=5)


@pytest.mark.parametrize("risk", [
    "￥19", "¥", "$10", "＄", "€", "£5", "19.8元", "USD 100", "Price",
    "支 付", "付\u200b款", "購買", "转账", "轉帳", "確認下單", "充值", "注销",
    "Ｂｕｙ", "P.a.y", "Check out", "Purchase", "transfer", "delete", "刪除",
])
def test_whole_screen_veto_even_if_ocr_split_or_width_changed(risk):
    assert has_payment_words(risk)
    assert has_payment_words(iter(["下一页", *risk, "返回"]))


def test_veto_does_not_treat_every_number_or_order_label_as_payment():
    assert not has_payment_words(["首页", "订单", "消息", "2026-12-14", "12:59", "第3页"])
