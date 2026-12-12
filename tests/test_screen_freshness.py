"""Receiver file timing tests; no UxPlay, screen, or Bluetooth device is required."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from iphone_hub import screen


class Clock:
    epoch = 1_800_000_000_000_000_000

    def __init__(self):
        self.elapsed = 0.0
        self.writes = []

    def perf_counter(self):
        return self.elapsed

    def time_ns(self):
        return self.epoch + round(self.elapsed * 1_000_000_000)

    def sleep(self, seconds):
        until = self.elapsed + seconds
        while self.writes and self.writes[0][0] <= until:
            self.elapsed, write = self.writes.pop(0)
            write()
        self.elapsed = until


class TestUxPlayFreshness(unittest.TestCase):
    def setUp(self):
        self.shm = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.clock = Clock()
        self.receiver = screen.UxPlayScreen.__new__(screen.UxPlayScreen)
        self.receiver.shm_dir = self.shm
        self.receiver.frame_glob = "frame_*.jpg"
        self.receiver.airplay_name = "Test"
        self.receiver._proc = None
        self.enterContext(patch.object(screen, "time", self.clock))
        self.enterContext(patch.object(self.receiver, "_airplay_connected", return_value=True))
        self.enterContext(patch.object(self.receiver, "_external_running", return_value=True))
        self.enterContext(patch.object(screen.cv2, "imdecode", return_value=np.zeros((2, 2, 3)), create=True))
        self.enterContext(patch.object(screen, "encode_jpeg", return_value=b"decoded"))

    def write_frame(self, name="frame_000001.jpg", *, mtime_ns=None):
        path = self.shm / name
        path.write_bytes(b"\xff\xd8" + b"\x00" * 520 + b"\xff\xd9")
        ns = self.clock.time_ns() if mtime_ns is None else mtime_ns
        os.utime(path, ns=(ns, ns))

    def test_grab_enforces_age_and_uses_file_time(self):
        original_mtime = self.clock.time_ns() - 300_000_000
        self.write_frame(mtime_ns=original_mtime)

        with self.assertRaisesRegex(TimeoutError, "No fresh AirPlay frame"):
            self.receiver.grab(wait_timeout_s=0.15, max_frame_age_s=0.2)

        frame = self.receiver.grab(max_frame_age_s=0.5)
        self.assertEqual(frame.captured_at, original_mtime / 1_000_000_000)
        self.assertNotEqual(frame.captured_at, self.clock.time_ns() / 1_000_000_000)

    def test_preview_and_status_do_not_present_a_stale_frame(self):
        self.write_frame(mtime_ns=self.clock.time_ns() - 9_000_000_000)
        self.assertIsNone(self.receiver.latest_jpeg())
        self.assertFalse(self.receiver.status()["has_frame"])

    def test_wait_does_not_settle_on_one_post_action_jpeg(self):
        self.clock.writes = [(0.12, self.write_frame)]
        with self.assertRaisesRegex(TimeoutError, "stopped updating"):
            self.receiver.wait_settled(timeout_s=0.7, stable_ms=200, initial_delay_s=0)
        self.assertAlmostEqual(self.clock.elapsed, 0.7)

    def test_wait_uses_distinct_newer_frames_for_a_stable_window(self):
        self.write_frame()  # Frame that predates the wait is not evidence.
        self.clock.writes = [
            (0.1, self.write_frame),
            (0.25, self.write_frame),
            (0.45, self.write_frame),
        ]
        with patch.object(screen, "frames_changed", return_value=(False, 0)):
            frame = self.receiver.wait_settled(timeout_s=1.1, stable_ms=300, initial_delay_s=0)
        self.assertEqual(frame.captured_at, (Clock.epoch + 450_000_000) / 1_000_000_000)
        self.assertLess(self.clock.elapsed, 1.1)

    def test_initial_delay_consumes_the_same_deadline(self):
        with self.assertRaisesRegex(TimeoutError, "No new AirPlay frame"):
            self.receiver.wait_settled(timeout_s=0.08, initial_delay_s=0.35)
        self.assertAlmostEqual(self.clock.elapsed, 0.08)
        self.receiver._airplay_connected.assert_not_called()

    def test_connection_probe_uses_remaining_budget(self):
        def probe(timeout_s):
            self.assertLessEqual(timeout_s, 0.1)
            self.clock.sleep(timeout_s)
            return True

        self.receiver._airplay_connected.side_effect = probe
        with self.assertRaises(TimeoutError):
            self.receiver.grab(wait_timeout_s=0.1)
        self.assertAlmostEqual(self.clock.elapsed, 0.1)
