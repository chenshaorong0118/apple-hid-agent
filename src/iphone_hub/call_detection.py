from __future__ import annotations

import re

import cv2
import numpy as np

from .uitree import UITreeBuilder

_PHONE_DIGITS_RE = re.compile(r"^[+\d][\d\s\-*#]{2,}$")
_HANGUP_LABELS = ("挂断", "结束通话", "hang up", "end call", "end")
_CALL_TIMER_RE = re.compile(r"\b(\d{2}:\d{2})\b")


def detect_call_timer_on_screen(bgr: np.ndarray, tree_builder: UITreeBuilder) -> str | None:
    """
    Fast (<35ms) detector for a live iOS/WeChat/FaceTime call timer (e.g. '00:00', '00:01')
    in the top-center strip (y: 5%..15%, x: 30%..70%, excluding the left status-bar clock).
    """
    if bgr is None or bgr.size == 0:
        return None
    h, w = bgr.shape[:2]
    crop = bgr[int(h * 0.05) : int(h * 0.15), int(w * 0.30) : int(w * 0.70)]
    if crop.size == 0:
        return None
    # Also confirm there is a red hang-up button on screen so we never false-trigger outside a call
    if find_red_hangup_button(bgr) is None:
        return None
    tree = tree_builder.build(crop)
    for elem in tree.elements:
        if elem.label:
            m = _CALL_TIMER_RE.search(elem.label)
            if m:
                return f"ui_timer:{m.group(1)}"
    return None


def find_red_hangup_button(bgr: np.ndarray) -> tuple[int, int] | None:
    """
    Locate the prominent crimson circular Hang Up button in the bottom third (y >= 65%)
    of an iOS Phone / WeChat / FaceTime / WhatsApp call screen.
    Returns normalized (x1000, y1000) centroid or None.
    """
    if bgr is None or bgr.size == 0:
        return None
    h, w = bgr.shape[:2]
    y0 = int(h * 0.65)
    roi = bgr[y0:, :]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    # Red wraps around H=0 and H=180 in OpenCV HSV
    m1 = cv2.inRange(hsv, np.array([0, 115, 115]), np.array([12, 255, 255]))
    m2 = cv2.inRange(hsv, np.array([168, 115, 115]), np.array([180, 255, 255]))
    mask = cv2.bitwise_or(m1, m2)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    min_area = max(180.0, (w * h) * 0.0025)
    best_score = 0.0
    best_spot: tuple[int, int] | None = None
    for c in contours:
        area = cv2.contourArea(c)
        if area < min_area:
            continue
        x, y, bw, bh = cv2.boundingRect(c)
        ratio = bw / float(max(1, bh))
        if not (0.60 <= ratio <= 1.65):
            continue
        # Prefer centered, large circular red buttons
        cx = x + bw / 2.0
        cy = y0 + y + bh / 2.0
        center_bonus = 1.0 - 0.35 * abs((cx / w) - 0.5)
        score = area * center_bonus
        if score > best_score:
            best_score = score
            best_spot = (int(round(cx / w * 1000.0)), int(round(cy / h * 1000.0)))
    return best_spot


def build_dial_goal(target: str, channel: str = "phone") -> str:
    target = target.strip()
    ch = channel.strip().lower()
    if ch == "phone":
        if _PHONE_DIGITS_RE.match(target):
            return (
                f"打开电话（Phone）App，切换到拨号键盘（Keypad），准确输入号码 {target} 并点击绿色呼叫按钮。"
                "看到屏幕进入正在呼叫或通话界面后立刻 done。"
            )
        return (
            f"打开电话（Phone）App，搜索或找到联系人“{target}”，点击发起普通语音电话呼叫。"
            "看到屏幕进入正在呼叫或通话界面后立刻 done。"
        )
    if ch == "wechat":
        return (
            f"打开微信（WeChat/Weixin），找到联系人“{target}”并进入聊天窗口，点击右下角加号后点击语音通话发起语音呼叫。"
            "看到屏幕进入正在呼叫或通话界面后立刻 done。"
        )
    if ch == "facetime":
        return (
            f"打开 FaceTime，找到或输入“{target}”，点击语音通话发起呼叫。"
            "看到屏幕进入正在呼叫或通话界面后立刻 done。"
        )
    return target
