from __future__ import annotations

from dataclasses import dataclass, field


PAY_KEYWORDS = ("¥", "￥", "$", "€", "支付", "付款", "购买", "转账", "pay", "buy", "purchase", "checkout")


@dataclass
class ActionCache:
    """Learn repeated tap suffixes after an anchor label (2 repeats -> 3rd runs via OCR without LLM)."""

    max_tail: int = 4
    trail: list[str] = field(default_factory=list)
    spots: dict[str, tuple[int, int]] = field(default_factory=dict)

    def add(self, label: str, x: int, y: int) -> None:
        if not label:
            self.gap()
            return
        self.trail.append(label)
        self.spots[label] = (x, y)

    def gap(self) -> None:
        if not self.trail or self.trail[-1] != "":
            self.trail.append("")

    def tail(self, anchor: str) -> list[str]:
        if not anchor:
            return []
        starts = [i for i, item in enumerate(self.trail) if item == anchor]
        if len(starts) < 3 or starts[-1] != len(self.trail) - 1:
            return []
        tails: list[list[str]] = []
        for idx in starts[-3:-1]:
            seq: list[str] = []
            j = idx + 1
            while j < len(self.trail) and len(seq) < self.max_tail:
                tok = self.trail[j]
                if tok == "" or tok == anchor:
                    break
                seq.append(tok)
                j += 1
            tails.append(seq)
        common: list[str] = []
        for a, b in zip(tails[0], tails[1]):
            if a == b:
                common.append(a)
            else:
                break
        return common

    @staticmethod
    def has_payment_words(labels: list[str]) -> bool:
        for text in labels:
            low = text.lower()
            if any(k in low for k in PAY_KEYWORDS):
                return True
        return False
