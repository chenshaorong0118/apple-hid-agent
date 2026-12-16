import time
import numpy as np
import pytest

from iphone_hub.screen import (VideoProbe, LiveJPEG, ScreenUnavailable, FrameTimeout,
                               draw_coord_grid, encode_jpeg, region_mad)


class Video(VideoProbe):
    def __init__(self, images):
        self.images = iter(images)
        self.count = 0

    def live_jpeg(self):
        self.count += 1
        image = next(self.images, None)
        if image is not None:
            self.frame = LiveJPEG(encode_jpeg(image), time.time_ns(), "1", *image.shape[1::-1])
        return self.frame


def test_animation_then_two_quiet_frames():
    video = Video([np.full((240, 120, 3), v, np.uint8) for v in [20, 50, 80, 80, 80]])
    result = video.wait_fast()
    assert video.count == 5 and result.bgr.mean() == 80


def test_region_vfr_and_timeout():
    old = np.full((240, 120, 3), 32, np.uint8)
    new = old.copy()
    new[150:] = 170
    v = Video([old, new])
    roi = (0, .62, 1, .98)
    result = v.wait_region_settled(roi, old)
    assert result.bgr[-1].mean() > 160 and v.count > 5
    with pytest.raises(FrameTimeout):
        Video([old]).wait_region_settled(roi, old, timeout_s=.08)
    with pytest.raises(FrameTimeout):
        Video([old]).wait_fast(after_ns=time.time_ns()+10**9, timeout_s=.08)


def test_clock_and_grid():
    x = np.zeros((200, 100), np.uint8)
    y = x.copy()
    y[:10] = 255
    assert region_mad(x, y) == 0
    bgr = np.zeros((400, 200, 3), np.uint8)
    assert draw_coord_grid(bgr).any() and not bgr.any()


def test_stale():
    v = Video([])
    v.frame = LiveJPEG(b"", time.time_ns()-4_000_000_000, "1", 10, 10)
    with pytest.raises(ScreenUnavailable):
        v.wait_fast()
