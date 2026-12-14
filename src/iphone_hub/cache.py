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


def _call_words(words: str) -> re.Pattern[str]:
    # For the veto only, tolerate punctuation and OCR splitting a word into
    # several rows. Keep Latin word boundaries: "End" is risky, "Weekend" isn't.
    alternatives = "|".join(" *".join(word) for word in words.split())
    return re.compile(r"(?<![a-z])(?:" + alternatives + r")(?![a-z])")


_CALL_WORDS = _call_words(
    "call calls calling callback callwaiting callinprogress activecall ongoingcall incall "
    "incoming incomingcall outgoing outgoingcall ringing ringback dial dialing dialling redial "
    "answer accept decline reject pickup hangup endcall voicecall videocall audiocall "
    "phonecall facetime facetimeaudio facetimevideo voicechat videochat"
)
_CALL_HAN = re.compile(
    r"[来來去回][电電]|[拨撥][打号號出回]|[重回][拨撥]|[打接挂掛拨撥][电電][话話]|呼叫|"
    r"通[话話]|接[听聽通起]|拒[接听聽绝絕]|[挂掛][断斷掉]|"
    r"(?:[语語]音|[视視][频頻讯訊])(?:聊天|[电電][话話]|邀[请請])"
)
_END_BUTTON = re.compile(r"(?<!\S)(?:e *n *d|[结結] *束)(?!\S)")
_END_LABEL = r"(?:e[\W_]*n[\W_]*d|[结結][\W_]*束)"
_ELAPSED = r"[0-9]{1,2}(?:[:∶][0-5][0-9]){1,2}"
_END_WITH_TIMER = re.compile(
    rf"[\W_]*(?:{_END_LABEL}[\W_]*{_ELAPSED}|{_ELAPSED}[\W_]*{_END_LABEL})[\W_]*"
)
_CALL_CONTROLS = (
    (_call_words("mute unmute"), ("静音", "靜音")),
    (_call_words("speaker speakerphone handsfree"), ("免提", "扬声器", "揚聲器")),
    (_call_words("keypad dialpad"), ("键盘", "鍵盤")),
    (_call_words("hold unhold"), ("保留通話", "保持通话")),
)
_SEND = _call_words("send")


def has_call_risk(labels: Iterable[str] | str, *, target: bool = False) -> bool:
    """Conservative OCR veto, not a claim about the phone's actual call state."""
    lines = [normalized_label(label) for label in ((labels,) if isinstance(labels, str) else labels)]
    text = " ".join(lines)
    words = re.sub(r"[\W_]+", " ", text).strip()
    compact = words.replace(" ", "")
    if _CALL_WORDS.search(words) or _CALL_HAN.search(compact) or any(c in text for c in "☎☏📞📲"):
        return True

    # Standalone, possibly split "End" is ambiguous. Keep OCR row boundaries
    # so ordinary calendar labels "End date" and "結束日期" do not trip this.
    if _END_BUTTON.search(" ".join(re.sub(r"[\W_]+", "", line) for line in lines)):
        return True

    # OCR can merge a button and its duration ("End 00:12"). Match one
    # complete row, keeping colons and excluding extra words and time ranges.
    if any(_END_WITH_TIMER.fullmatch(re.sub(r"[ \u200b]", "", line)) for line in lines):
        return True

    # An unrelated Phone title or clock alone is not a call. Multiple controls,
    # or a timer with one control, are ambiguous enough to stop the entire tail.
    controls = sum(
        bool(pattern.search(words) or any(token in compact for token in names))
        for pattern, names in _CALL_CONTROLS
    )
    if controls >= 2 or (controls and re.search(r"\d{1,2}\s*:\s*\d{2}", text)):
        return True
    return target and bool(controls or compact in {"电话", "電話", "phone", "接", "挂", "掛"})


def cache_veto(labels: tuple[str, ...] | str, *, target: bool = False) -> bool:
    """Share the same target and full-frame rules at learning and replay."""
    if has_payment_words(labels) or has_call_risk(labels, target=target):
        return True
    if target and isinstance(labels, str):
        words = re.sub(r"[\W_]+", " ", normalized_label(labels))
        return bool(_SEND.search(words) or re.search(r"发送|發送|傳送", words.replace(" ", "")))
    return False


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
            not key or len(key) > 128 or cache_veto(key, target=True)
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
