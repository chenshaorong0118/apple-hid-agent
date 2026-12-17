from iphone_hub import screen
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
            self.frame = LiveJPEG(encode_jpeg(image), screen.time.time_ns(), "1", *image.shape[1::-1])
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
        Video([old]).wait_fast(after_ns=screen.time.time_ns()+10**9, timeout_s=.08)


def test_clock_and_grid():
    x = np.zeros((200, 100), np.uint8)
    y = x.copy()
    y[:10] = 255
    assert region_mad(x, y) == 0
    bgr = np.zeros((400, 200, 3), np.uint8)
    assert draw_coord_grid(bgr).any() and not bgr.any()


def test_stale():
    v = Video([])
    v.frame = LiveJPEG(b"", screen.time.time_ns()-4_000_000_000, "1", 10, 10)
    with pytest.raises(ScreenUnavailable):
        v.wait_fast()


@pytest.mark.parametrize("scenario", ["ambient", "bounce", "strict", "scroll"])
def test_motion_windows(monkeypatch, scenario):
    class Clock:
        now = 0.
        time_ns = staticmethod(lambda: int((100 + Clock.now) * 1e9))
        perf_counter = staticmethod(lambda: Clock.now)

        @staticmethod
        def sleep(seconds):
            Clock.now += seconds

    monkeypatch.setattr(screen, "time", Clock)
    values = [50, 54] * 40
    if scenario == "bounce":
        values = values[:14] + [60, 54] + values[16:26] + [54, 54]
    if scenario == "scroll":
        values = [50, 56] * 40
    video = Video([np.full((240, 120, 3), v, np.uint8) for v in values])
    if scenario in {"strict", "scroll"}:
        kwargs = {} if scenario == "scroll" else {"baseline_bgr": np.full((240, 120, 3), 20, np.uint8),
                                                  "min_change_mad": 10}
        with pytest.raises(FrameTimeout):
            video.wait_fast(**kwargs)
        assert video.last_settle_mode is None
        return
    result = video.wait_fast()
    assert video.last_first_after.mtime_ns == 100_000_000_000
    assert result.captured_at > 100
    if scenario == "bounce":
        assert video.count == 28 and video.last_settle_mode == "quiet"
    else:
        assert .45 <= Clock.now < .55 and video.last_settle_mode == "ambient_motion"
