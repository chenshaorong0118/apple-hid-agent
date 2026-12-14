from __future__ import annotations

import re
import unicodedata
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass


MAX_TARGET_DISTANCE = 60  # Euclidean radius, in normalized 0..1000 screen coordinates
_MAX_TAIL = 4
_PAY_KEYWORDS = (
    "支付", "付款", "购买", "購買", "转账", "轉帳", "转帐", "轉賬", "下单", "下單",
    "结算", "結算", "收银", "收銀", "充值", "儲值", "扣款", "价格", "價格", "金额", "金額",
    "人民币", "人民幣", "美元", "新台币", "新台幣", "删除", "刪除", "注销", "註銷",
    "pay", "buy", "purchase", "checkout", "transfer", "price", "placeorder", "delete",
)
_CURRENCY = r"(?:usd|cny|rmb|hkd|twd|ntd|eur|jpy|gbp)"
_PRICE = re.compile(rf"\d(?:元|块|塊)|{_CURRENCY}\d|\d{_CURRENCY}")


def normalized_label(text: str) -> str:
    """Exact OCR key. Keep punctuation: 'Item 1' and 'Item +1' are not the same."""
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def has_payment_words(labels: Iterable[str] | str) -> bool:
    """A whole-screen veto, independent of confirmation for model-selected taps."""
    # Join adjacent OCR fragments to catch split words such as "支" + "付".
    # Check currency symbols *before* discarding punctuation or spaces.
    text = normalized_label(labels if isinstance(labels, str) else "".join(labels))
    if any(unicodedata.category(ch) == "Sc" for ch in text):
        return True
    compact = "".join(ch for ch in text if ch.isalnum())
    return any(word in compact for word in _PAY_KEYWORDS) or bool(_PRICE.search(compact))


@dataclass(frozen=True)
class TapStep:
    """An OCR search hint. Its coordinates must never be used directly for HID."""
    label: str
    x: int
    y: int

    def matches(self, other: TapStep) -> bool:
        return self.label == other.label and (
            (self.x - other.x) ** 2 + (self.y - other.y) ** 2 <= MAX_TARGET_DISTANCE ** 2
        )


class ActionCache:
    """Per-run evidence from consecutive confirmed, screen-changing model taps only."""

    def __init__(self, max_tail: int = _MAX_TAIL) -> None:
        if type(max_tail) is not int or not 1 <= max_tail <= _MAX_TAIL:
            raise ValueError("max_tail must be 1..4")
        # A + tail + A + tail + A. Evict whole observations, never trim a tail to fit.
        self._taps: deque[TapStep] = deque(maxlen=3 + 2 * max_tail)

    def add(self, label: str, x: int, y: int) -> None:
        key = normalized_label(label) if isinstance(label, str) else ""
        if (
            not key or len(key) > 128 or has_payment_words(key)
            or any(type(v) is not int or not 0 <= v <= 1000 for v in (x, y))
        ):
            self.gap()
            return
        self._taps.append(TapStep(key, x, y))

    def gap(self) -> None:
        """Discard evidence on any intervening action, uncertainty or handoff."""
        self._taps.clear()

    def steps(self, anchor: str) -> tuple[TapStep, ...]:
        """Require two *complete*, identical tails between the last three anchors."""
        key = normalized_label(anchor)
        taps = tuple(self._taps)
        starts = [i for i, tap in enumerate(taps) if tap.label == key]
        if len(starts) < 3 or starts[-1] != len(taps) - 1:
            return ()
        a, b, c = starts[-3:]
        # Do not skip an intervening namesake or allow cumulative anchor drift.
        if not (taps[a].matches(taps[b]) and taps[b].matches(taps[c]) and taps[a].matches(taps[c])):
            return ()
        first, second = taps[a + 1:b], taps[b + 1:c]
        if not first or len(first) != len(second):
            return ()
        if not all(old.matches(new) for old, new in zip(first, second)):
            return ()
        return second  # Per-occurrence positions, including repeated labels in one tail.

    @property
    def trail(self) -> list[str]:
        return [tap.label for tap in self._taps]

    def tail(self, anchor: str) -> list[str]:
        return [tap.label for tap in self.steps(anchor)]

    has_payment_words = staticmethod(has_payment_words)
