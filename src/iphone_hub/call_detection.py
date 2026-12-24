from __future__ import annotations

import cv2
import numpy as np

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
