"""Dependency-free limits and wire validation shared by the hub and its clients."""

import struct
import unicodedata

MAX_FRAME_AGE_S = 3.0
MAX_TEXT_UNITS = 128
HOLD_MIN_MS, HOLD_MAX_MS = 10, 1000
GESTURE_MIN_MS, GESTURE_MAX_MS = 50, 2000


def valid_text(text: object) -> bool:
    # type_text maps line breaks to Enter. Reject controls *before* constructing any HID command.
    return (isinstance(text, str) and 0 < len(text) <= MAX_TEXT_UNITS
            and not any(unicodedata.category(c) in {"Cc", "Cs", "Zl", "Zp"} for c in text)
            and len(text.encode("utf-16-le")) <= 2 * MAX_TEXT_UNITS
            and len(("w:" + text).encode("utf-8")) <= 1024)


def jpeg_dimensions(raw: bytes) -> tuple[int, int] | None:
    """Fast O(headers) SOF parser to read (width, height) from JPEG bytes without full decode."""
    if len(raw) < 4 or raw[0] != 0xFF or raw[1] != 0xD8:
        return None
    i = 2
    n = len(raw)
    while i + 4 <= n:
        if raw[i] != 0xFF:
            i += 1
            continue
        while i < n and raw[i] == 0xFF:
            i += 1
        if i >= n:
            break
        marker = raw[i]
        i += 1
        if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
            continue
        if i + 2 > n:
            break
        seg_len = struct.unpack(">H", raw[i : i + 2])[0]
        if seg_len < 2 or i + seg_len > n:
            break
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            if i + 7 <= n:
                h, w = struct.unpack(">HH", raw[i + 3 : i + 7])
                return (w, h)
            return None
        i += seg_len
    return None
