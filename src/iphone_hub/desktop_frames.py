"""Shared decoding and freshness checks for desktop phone video."""

import time
import cv2
from .screen import (
    VideoProbe,
    Frame,
    ScreenUnavailable,
    encode_jpeg,
    resize_to_width,
    wait_settled_jpeg,
)


class DesktopFrames(VideoProbe):
    def latest_jpeg(self):
        try:
            return self.live_jpeg().raw
        except ScreenUnavailable:
            return None

    @staticmethod
    def _decode(f, width):
        import numpy as np

        bgr = cv2.imdecode(np.frombuffer(f.raw, np.uint8), cv2.IMREAD_COLOR)
        scaled = resize_to_width(bgr, width)
        return Frame(
            scaled,
            f.raw if scaled is bgr else encode_jpeg(scaled),
            f.mtime_ns / 1e9,
            0.0,
        )

    def grab(self, target_width=540):
        return self._decode(self.live_jpeg(), target_width)

    def wait_settled(self, timeout_s=1.2, stable_ms=220):
        f = self.live_jpeg()
        shot = wait_settled_jpeg(
            self.live_jpeg,
            after_ns=f.mtime_ns,
            generation=f.generation,
            dimensions=(f.width, f.height),
            deadline=time.perf_counter() + timeout_s,
            stable_ms=stable_ms,
        )
        return self._decode(shot, 540)
