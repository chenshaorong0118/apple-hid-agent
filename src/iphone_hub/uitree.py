from __future__ import annotations

import re
import threading
import time
import unicodedata
from dataclasses import dataclass, field

import cv2
import numpy as np


@dataclass
class UIElement:
    id: int
    role: str           # "text" | "icon" | "button"
    label: str
    box: tuple[int, int, int, int]  # pixel box (x1, y1, x2, y2)
    cx: int             # 0..1000 normalized center x
    cy: int             # 0..1000 normalized center y


@dataclass
class UITree:
    width: int
    height: int
    elements: list[UIElement] = field(default_factory=list)
    ocr_ms: float = 0.0
    cv_ms: float = 0.0
    total_ms: float = 0.0
    cached: bool = False

    def listing(self, max_elements: int = 90) -> str:
        lines = [
            f'#{e.id} {e.role} "{e.label[:40]}" at {e.cx} {e.cy}'
            for e in self.elements[:max_elements]
        ]
        return (
            "Screen elements (id, role, label, center x y in 0-1000):\n"
            + "\n".join(lines)
            + '\nTo tap one of these you may write: tap #ID or tap "WORDS"'
        )

    def by_id(self, elem_id: int) -> UIElement | None:
        if 1 <= elem_id <= len(self.elements):
            return self.elements[elem_id - 1]
        return None

    def find_text_elements(self, target: str) -> tuple[str, list[tuple[UIElement, tuple[int, int]]]]:
        """Locate matching text UIElements with their resolved (cx, cy) tap spots."""
        want = _norm(target)
        if not want:
            return "none", []
        text_elems = [e for e in self.elements if e.label]
        exact = [e for e in text_elems if _norm(e.label) == want]
        hits = exact if exact else [e for e in text_elems if want in _norm(e.label)]
        if not hits and any(ch in target for ch in "(（[【"):
            cut = re.split(r"[\(（\[【]", target, maxsplit=1)[0].strip()
            if len(cut) >= 2:
                return self.find_text_elements(cut)
        if not hits:
            return "none", []
        pairs = [(e, _spot_for_text(want, e, text_elems, self.width, self.height)) for e in hits]
        if len(pairs) == 1:
            return "at", pairs
        return "several", pairs[:5]

    def find_text(self, target: str) -> tuple[str, list[tuple[int, int]]]:
        """Locate text label on screen (0..1000 coords), mirroring TapText.swift."""
        status, pairs = self.find_text_elements(target)
        return status, [spot for _, spot in pairs]


def _norm(s: str) -> str:
    folded = unicodedata.normalize("NFKC", s).lower()
    return "".join(ch for ch in folded if ch.isalnum())


def _in_tab_bar(elem: UIElement, all_elems: list[UIElement], height: int) -> bool:
    x1, y1, x2, y2 = elem.box
    mid = (y1 + y2) / 2.0
    h = max(1.0, float(y2 - y1))
    if mid < 0.88 * height or len(_norm(elem.label)) > 4:
        return False
    beside = 0
    for other in all_elems:
        if other.id == elem.id or len(_norm(other.label)) > 6:
            continue
        oy1, oy2 = other.box[1], other.box[3]
        omid = (oy1 + oy2) / 2.0
        if abs(omid - mid) <= h:
            beside += 1
    return beside >= 2


def _spot_for_text(
    want: str,
    elem: UIElement,
    all_elems: list[UIElement],
    width: int,
    height: int,
) -> tuple[int, int]:
    x1, y1, x2, y2 = elem.box
    norm_label = _norm(elem.label)
    cx = (x1 + x2) / 2.0
    if want in norm_label and len(norm_label) > len(want):
        idx = norm_label.index(want)
        cx = x1 + (x2 - x1) * (idx + len(want) / 2.0) / len(norm_label)
    cy = (y1 + y2) / 2.0
    # Shift slightly upward onto icon center when tapping a bottom tab bar label
    if _in_tab_bar(elem, all_elems, height):
        cy = max(cy - 1.5 * (y2 - y1), 0.88 * height)
    return int(round(cx / max(1, width) * 1000)), int(round(cy / max(1, height) * 1000))


def _box_iou_over_self(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
    area_a = max(1, (a[2] - a[0]) * (a[3] - a[1]))
    return inter / area_a


def _frame_signature(bgr: np.ndarray, status_bar_ratio: float = 0.05) -> np.ndarray:
    """Downscaled grayscale signature ignoring the top status bar (clock/battery)."""
    h = bgr.shape[0]
    top = int(h * status_bar_ratio) if status_bar_ratio > 0 else 0
    body = bgr[top:, :] if 0 < top < h else bgr
    gray = cv2.cvtColor(body, cv2.COLOR_BGR2GRAY)
    return cv2.resize(gray, (64, 140), interpolation=cv2.INTER_AREA).astype(np.float32)


class UITreeBuilder:
    """Fast CPU-only pseudo-UI tree builder: RapidOCR + OpenCV icon/button contour detection."""

    def __init__(
        self,
        cache_size: int = 8,
        cache_mad_threshold: float = 1.0,
        status_bar_ratio: float = 0.05,
    ) -> None:
        self._ocr = None
        self._cache_size = max(0, int(cache_size))
        self._cache_mad_threshold = float(cache_mad_threshold)
        self._status_bar_ratio = float(status_bar_ratio)
        self._lru: list[tuple[tuple[int, int], np.ndarray, UITree]] = []
        self._lock = threading.Lock()
        self.cache_hits = 0
        self.cache_misses = 0

    def _ensure_ocr(self):
        if self._ocr is None:
            from rapidocr_onnxruntime import RapidOCR

            self._ocr = RapidOCR(use_cls=False, intra_op_num_threads=4, inter_op_num_threads=1)
        return self._ocr

    def build(self, bgr: np.ndarray, *, use_cache: bool = True) -> UITree:
        t_start = time.perf_counter()
        h, w = bgr.shape[:2]

        sig: np.ndarray | None = None
        if use_cache and self._cache_size > 0:
            sig = _frame_signature(bgr, self._status_bar_ratio)
            with self._lock:
                for idx in range(len(self._lru) - 1, -1, -1):
                    dims, cached_sig, cached_tree = self._lru[idx]
                    if dims != (w, h):
                        continue
                    mad = float(np.mean(np.abs(sig - cached_sig)))
                    if mad < self._cache_mad_threshold:
                        entry = self._lru.pop(idx)
                        self._lru.append(entry)
                        self.cache_hits += 1
                        total_ms = round((time.perf_counter() - t_start) * 1000.0, 1)
                        return UITree(
                            width=w,
                            height=h,
                            elements=cached_tree.elements,
                            ocr_ms=0.0,
                            cv_ms=0.0,
                            total_ms=total_ms,
                            cached=True,
                        )
                self.cache_misses += 1

        # 1. RapidOCR text lines
        t_ocr0 = time.perf_counter()
        ocr = self._ensure_ocr()
        ocr_res, _ = ocr(bgr)
        ocr_ms = (time.perf_counter() - t_ocr0) * 1000.0

        text_boxes: list[tuple[int, int, int, int]] = []
        raw_items: list[tuple[str, str, tuple[int, int, int, int]]] = []
        if ocr_res:
            for item in ocr_res:
                pts, text, conf = item[0], str(item[1]).strip(), float(item[2])
                if not text or conf < 0.45:
                    continue
                xs = [int(p[0]) for p in pts]
                ys = [int(p[1]) for p in pts]
                box = (max(0, min(xs)), max(0, min(ys)), min(w, max(xs)), min(h, max(ys)))
                if box[2] <= box[0] or box[3] <= box[1]:
                    continue
                text_boxes.append(box)
                raw_items.append(("text", text, box))

        # 2. Lightweight OpenCV contour detector for non-text icons/buttons
        t_cv0 = time.perf_counter()
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        edges = cv2.Canny(gray, 50, 150)
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
        dilated = cv2.dilate(edges, kernel, iterations=1)
        contours, _ = cv2.findContours(dilated, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        min_side = max(14, int(w * 0.03))
        max_icon_w = int(w * 0.25)
        max_icon_h = int(h * 0.12)
        icon_boxes: list[tuple[int, int, int, int]] = []
        for cnt in contours:
            x, y, bw, bh = cv2.boundingRect(cnt)
            if bw < min_side or bh < min_side or bw > max_icon_w or bh > max_icon_h:
                continue
            ratio = bw / float(bh)
            if ratio < 0.4 or ratio > 2.8:
                continue
            box = (x, y, x + bw, y + bh)
            if any(_box_iou_over_self(box, tb) > 0.45 for tb in text_boxes):
                continue
            if any(_box_iou_over_self(box, ib) > 0.6 for ib in icon_boxes):
                continue
            icon_boxes.append(box)
            raw_items.append(("icon", "", box))
        cv_ms = (time.perf_counter() - t_cv0) * 1000.0

        # Sort top-to-bottom (row-quantized by 16px), then left-to-right
        raw_items.sort(key=lambda r: (r[2][1] // 16, r[2][0]))
        elements: list[UIElement] = []
        for idx, (role, label, box) in enumerate(raw_items, start=1):
            cx = int(round(((box[0] + box[2]) / 2.0) / max(1, w) * 1000))
            cy = int(round(((box[1] + box[3]) / 2.0) / max(1, h) * 1000))
            elements.append(UIElement(id=idx, role=role, label=label, box=box, cx=cx, cy=cy))

        total_ms = (time.perf_counter() - t_start) * 1000.0
        tree = UITree(
            width=w,
            height=h,
            elements=elements,
            ocr_ms=round(ocr_ms, 1),
            cv_ms=round(cv_ms, 1),
            total_ms=round(total_ms, 1),
            cached=False,
        )
        if sig is not None and self._cache_size > 0:
            with self._lock:
                self._lru.append(((w, h), sig, tree))
                if len(self._lru) > self._cache_size:
                    self._lru.pop(0)
        return tree


def annotate_som(bgr: np.ndarray, tree: UITree, max_elements: int = 90) -> np.ndarray:
    """Overlay compact Set-of-Mark #ID tags so the vision model can ground icons without guessing coords."""
    vis = bgr.copy()
    h, w = vis.shape[:2]
    font = cv2.FONT_HERSHEY_SIMPLEX
    scale = 0.36 if w <= 600 else 0.44
    thickness = 1

    for elem in tree.elements[:max_elements]:
        x1, y1, x2, y2 = elem.box
        is_icon = elem.role == "icon" or not elem.label
        # Cyan box on unlabeled icons (the hardest targets), subtle outline on text
        if is_icon:
            cv2.rectangle(vis, (x1, y1), (x2, y2), (255, 220, 0), 1)
            bg_color = (180, 90, 0)  # deep teal-blue badge
        else:
            bg_color = (0, 85, 210)  # orange-amber badge

        tag = f"#{elem.id}"
        (tw, th), _ = cv2.getTextSize(tag, font, scale, thickness)
        # Place badge just above top-left corner (or inside top-left if near top edge) to avoid covering icon center
        tx = max(0, min(w - tw - 4, x1))
        ty = y1 - th - 4 if y1 >= th + 6 else min(h - th - 4, y1)
        cv2.rectangle(vis, (tx, ty), (tx + tw + 4, ty + th + 4), bg_color, -1)
        cv2.putText(vis, tag, (tx + 2, ty + th + 2), font, scale, (255, 255, 255), thickness, cv2.LINE_AA)
    return vis
