"""Receiver file timing tests; no UxPlay, screen, or Bluetooth device is required."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

import numpy as np

from iphone_hub import screen


def test_close_reaps_only_owned_process():
    receiver = screen.UxPlayScreen.__new__(screen.UxPlayScreen)
    proc = Mock()
    proc.poll.return_value = None
    proc.wait.side_effect = [subprocess.TimeoutExpired("uxplay", 3), -9]
    receiver._proc, receiver._owns_proc = proc, False
    receiver.close()
    assert not proc.mock_calls
    receiver._proc, receiver._owns_proc = proc, True
    receiver.close()
    receiver.close()
    assert proc.mock_calls == [call.poll(), call.terminate(), call.wait(timeout=3),
                               call.kill(), call.wait(timeout=2.0)]


def test_frame_directory_selection(tmp_path, monkeypatch):
    legacy = tmp_path / "iphone-hub"
    legacy.mkdir()
    uid = legacy.stat().st_uid
    private = tmp_path / f"iphone-hub-{uid}"
    monkeypatch.setattr(os, "getuid", lambda: uid, raising=False)
    monkeypatch.delenv("IPHONE_HUB_SHM_DIR", raising=False)
    monkeypatch.setattr(screen, "_SHM_ROOT", tmp_path)
    jpeg = screen.encode_jpeg(np.full((80, 48, 3), 150, dtype=np.uint8))
    frame = legacy / "frame_000001.jpg"
    frame.write_bytes(jpeg)
    assert screen.UxPlayScreen(auto_start=False).shm_dir == legacy
    os.utime(frame, (1, 1))
    assert screen.UxPlayScreen(auto_start=False).shm_dir == private
    assert frame.read_bytes() == jpeg and not private.exists()
    monkeypatch.setenv("IPHONE_HUB_SHM_DIR", str(tmp_path))
    assert screen.UxPlayScreen(auto_start=False).shm_dir == tmp_path


class Clock:
    epoch = 1_800_000_000_000_000_000

    def __init__(self):
        self.elapsed = 0.0
        self.writes = []

    def perf_counter(self):
        return self.elapsed

    def time(self):
        return self.time_ns() / 1e9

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
        self.probe = self.enterContext(patch.object(self.receiver, "_airplay_connected", return_value=True))
        self.enterContext(patch.object(self.receiver, "_external_running", return_value=True))
        self.jpeg = screen.encode_jpeg(np.full((80, 48, 3), 150, dtype=np.uint8))

    def write_frame(self, name="frame_000001.jpg", *, mtime_ns=None, jpeg=None):
        path = self.shm / name
        path.write_bytes(self.jpeg if jpeg is None else jpeg)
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

    def test_wait_accepts_one_vfr_sample_after_a_quiet_window(self):
        self.clock.writes = [(1.1, self.write_frame)]
        frame = self.receiver.wait_settled()
        self.assertEqual(frame.captured_at, (Clock.epoch + 1_100_000_000) / 1_000_000_000)
        self.assertGreaterEqual(self.clock.elapsed, 1.1 + 0.32)
        self.assertLess(self.clock.elapsed, 1.8)

    def test_wait_accepts_fresh_static_page_without_refreshing_its_timestamp(self):
        mt = Clock.epoch - 1_000_000_000
        self.write_frame(mtime_ns=mt)
        self.clock.writes = [(1.0, self.write_frame)]  # Two-second producer cadence.
        frame = self.receiver.wait_settled()
        self.assertEqual(frame.captured_at, mt / 1_000_000_000)
        self.assertGreaterEqual(self.clock.elapsed, 0.35 + 0.32)
        self.assertLess(self.clock.elapsed, 1.0)

    def test_wait_fails_if_retained_frame_expires_during_stability_window(self):
        self.write_frame(mtime_ns=Clock.epoch - 2_750_000_000)
        with self.assertRaisesRegex(screen.FrameTimeout, "stale"):
            self.receiver.wait_settled(initial_delay_s=0)

    def test_wait_never_returns_a_frame_that_expired_during_comparison(self):
        self.write_frame(mtime_ns=Clock.epoch - 2_890_000_000)

        def slow_compare(*args):
            self.clock.sleep(0.02)
            return False, 0

        with patch.object(screen, "frames_changed", side_effect=slow_compare):
            with self.assertRaises(screen.FrameTimeout):
                self.receiver.wait_settled(initial_delay_s=0, stable_ms=100)

    def test_wait_uses_most_recent_of_distinct_identical_frames(self):
        self.write_frame()
        self.clock.writes = [
            (0.1, self.write_frame),
            (0.25, self.write_frame),
            (0.45, self.write_frame),
        ]
        frame = self.receiver.wait_settled(timeout_s=1.1, stable_ms=500, initial_delay_s=0)
        self.assertEqual(frame.captured_at, (Clock.epoch + 450_000_000) / 1_000_000_000)
        self.assertAlmostEqual(self.clock.elapsed, 0.5)

    def test_wait_restarts_quiet_window_when_pixels_change(self):
        self.write_frame()
        self.jpeg = screen.encode_jpeg(np.full((80, 48, 3), 30, dtype=np.uint8))
        self.clock.writes = [(0.25, self.write_frame)]
        frame = self.receiver.wait_settled(initial_delay_s=0)
        self.assertGreaterEqual(self.clock.elapsed, 0.25 + 0.32)
        self.assertLess(self.clock.elapsed, 1.8)
        self.assertEqual(frame.captured_at, (Clock.epoch + 250_000_000) / 1_000_000_000)
        self.assertEqual(frame.bgr.max(), 30)

    def test_wait_rejects_black_disconnect_or_failed_probe_at_acceptance(self):
        black = screen.encode_jpeg(np.zeros((80, 48, 3), dtype=np.uint8))
        for failure, change in (
            ("black", lambda: self.write_frame(jpeg=black)),
            ("disconnected", lambda: setattr(self.probe, "return_value", False)),
            ("probe_unknown", lambda: setattr(self.probe, "return_value", None)),
        ):
            with self.subTest(failure=failure):
                self.probe.return_value = True
                self.clock.sleep(0.01)
                self.write_frame()
                self.clock.writes = [(self.clock.elapsed + 0.31, change)]
                with self.assertRaisesRegex(screen.FrameTimeout, failure):
                    self.receiver.wait_settled(initial_delay_s=0)

    def test_wait_rejects_live_new_generation_even_if_pixels_are_identical(self):
        self.write_frame()

        def interrupt():
            self.probe.return_value = False
            self.assertIsNone(self.receiver.latest_jpeg())
            self.probe.return_value = True

        self.clock.writes = [(0.12, interrupt), (0.15, self.write_frame)]
        with self.assertRaises(screen.FrameTimeout):
            self.receiver.wait_settled(initial_delay_s=0)
        self.assertTrue(self.receiver.status()["has_frame"])

    def test_receiver_fence_is_instance_local_even_without_init(self):
        with patch.object(screen.Path, "mkdir"):
            other = screen.UxPlayScreen(auto_start=False)
        for receiver in (self.receiver, other):
            self.assertTrue({"_after_ns", "_had_frame", "_fence_lock"} <= vars(receiver).keys())
        self.assertIsNot(self.receiver._fence_lock, other._fence_lock)
        other.shm_dir = self.shm
        self.write_frame()
        with patch.object(other, "_external_running", return_value=True), \
                patch.object(other, "_airplay_connected", return_value=True):
            self.assertTrue(other.status()["has_frame"])
            self.assertFalse(self.receiver._had_frame)
            self.probe.return_value = False
            self.assertIsNone(self.receiver.latest_jpeg())
            self.assertNotEqual(self.receiver._after_ns, other._after_ns)
            self.assertTrue(other.status()["has_frame"])

    def test_initial_delay_consumes_the_same_deadline(self):
        with self.assertRaisesRegex(screen.FrameTimeout, "No fresh AirPlay frame"):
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

    def test_three_second_boundary_is_inclusive_and_cannot_be_relaxed(self):
        self.write_frame(mtime_ns=Clock.epoch - 3_000_000_000)
        self.assertTrue(self.receiver.status()["has_frame"])
        self.assertEqual(self.receiver.latest_jpeg(), self.jpeg)
        self.clock.sleep(1e-9)
        self.assertEqual(self.receiver.status()["frame_state"], "stale")
        self.assertIsNone(self.receiver.latest_jpeg())
        with self.assertRaises(TimeoutError):
            self.receiver.grab(wait_timeout_s=0.1, max_frame_age_s=90)

    def test_do_not_fall_back_to_previous_good_frame(self):
        self.write_frame()
        self.clock.sleep(0.1)
        path = self.shm / "frame_000002.jpg"
        black = screen.encode_jpeg(np.zeros((80, 48, 3), dtype=np.uint8))
        for state, data in (("black", black), ("invalid", b"partial"),
                            ("invalid", b"\xff\xd8" + b"0"*550 + b"\xff\xd9"), ("future", self.jpeg)):
            with self.subTest(state=state):
                path.write_bytes(data)
                ns = self.clock.time_ns() + (2_000_000_000 if state == "future" else 0)
                os.utime(path, ns=(ns, ns))
                st = self.receiver.status()
                self.assertIs(st["airplay_connected"], True)
                self.assertEqual(st["frame_state"], state)
                self.assertFalse(st["has_frame"])
                self.assertIsNone(self.receiver.latest_jpeg())
                with self.assertRaises(TimeoutError):
                    self.receiver.grab(wait_timeout_s=0.05)

    def test_probe_unknown_is_not_disconnect(self):
        self.write_frame()
        self.probe.side_effect = subprocess.TimeoutExpired("ss", 1)
        st = self.receiver.status()
        self.assertIsNone(st["airplay_connected"])
        self.assertEqual(st["frame_state"], "probe_unknown")
        self.assertFalse(st["has_frame"])
        self.assertIsNone(self.receiver.latest_jpeg())
        with self.assertRaises(TimeoutError):
            self.receiver.grab(wait_timeout_s=0.1)
        with patch.object(screen.subprocess, "run", return_value=subprocess.CompletedProcess(
                ["ss"], 1, stdout="ESTAB uxplay")):
            self.assertIsNone(screen.UxPlayScreen._airplay_connected())

    def test_disconnect_fences_retained_file_even_if_pixels_are_identical(self):
        self.write_frame()
        self.assertTrue(self.receiver.status()["has_frame"])
        self.clock.sleep(0.1)
        self.probe.return_value = False
        self.assertEqual(self.receiver.status()["frame_state"], "disconnected")
        self.probe.return_value = True
        self.assertEqual(self.receiver.status()["frame_state"], "waiting_new_frame")
        self.assertIsNone(self.receiver.latest_jpeg())
        with self.assertRaises(TimeoutError):
            self.receiver.grab(wait_timeout_s=0.1)
        self.clock.sleep(0.1)
        self.write_frame()
        self.assertTrue(self.receiver.status()["has_frame"])
        self.assertEqual(self.receiver.latest_jpeg(), self.jpeg)
        self.assertEqual(self.receiver.grab().captured_at, self.clock.time_ns() / 1_000_000_000)

    def test_moving_samples_return_latest_valid_frame_at_deadline(self):
        self.clock.writes = [(0.05, self.write_frame), (0.2, self.write_frame), (0.35, self.write_frame)]
        with patch.object(screen, "frames_changed", return_value=(True, 80)):
            frame = self.receiver.wait_settled(timeout_s=0.5, stable_ms=200, initial_delay_s=0)
        self.assertEqual(frame.captured_at, (Clock.epoch + 350_000_000) / 1_000_000_000)
        self.assertGreaterEqual(self.clock.elapsed, 0.4)
        self.assertLessEqual(self.clock.elapsed, 0.5)
        self.assertTrue(self.receiver.status()["airplay_connected"])

    def test_moving_deadline_never_returns_cached_frame_after_probe_fails(self):
        self.write_frame()
        self.clock.writes = [(0.44, lambda: setattr(self.probe, "return_value", None))]
        with patch.object(screen, "frames_changed", return_value=(True, 80)):
            with self.assertRaisesRegex(screen.FrameTimeout, "probe_unknown"):
                self.receiver.wait_settled(timeout_s=0.5, stable_ms=200, initial_delay_s=0)

    def test_deadline_and_age_are_checked_after_encoding(self):
        self.write_frame(mtime_ns=Clock.epoch - 2_990_000_000)

        def slow_encode(*args, **kwargs):
            self.clock.sleep(0.02)
            return self.jpeg

        with patch.object(screen, "encode_jpeg", side_effect=slow_encode):
            with self.assertRaises(TimeoutError):
                self.receiver.grab(wait_timeout_s=0.05)
            self.write_frame()
            with self.assertRaises(TimeoutError):
                self.receiver.grab(wait_timeout_s=0.01)

    def test_status_does_not_assign_new_generation_to_retired_sample(self):
        self.write_frame()
        read = self.receiver._read_raw_latest

        def interleaved_read():
            sample = read()
            self.clock.sleep(0.01)
            self.probe.return_value = False
            self.assertIsNone(self.receiver.latest_jpeg())
            self.probe.return_value = True
            return sample

        with patch.object(self.receiver, "_read_raw_latest", side_effect=interleaved_read):
            status = self.receiver.status()
        self.assertFalse(status["has_frame"])
        self.assertEqual(status["frame_state"], "waiting_new_frame")
        self.clock.sleep(0.01)
        self.write_frame()
        self.assertEqual(self.receiver.status()["frame_generation"], status["frame_generation"])
        self.assertEqual(self.receiver.latest_jpeg(), self.jpeg)

    def test_socket_probe_distinguishes_invalid_output_from_a_negative(self):
        header = "State  Recv-Q  Send-Q  Local Address:Port  Peer Address:Port  Process\n"
        for output, expected in (("garbage", None), (header + "ESTAB 0 0 host:1 peer:2", None),
                                 (header, False), (header + 'ESTAB 0 0 a:1 b:2 users:(("uxplay",pid=1))', True)):
            with self.subTest(output=output), patch.object(screen.subprocess, "run",
                    return_value=subprocess.CompletedProcess(["ss"], 0, stdout=output)):
                self.assertIs(screen.UxPlayScreen._airplay_connected(), expected)


class TestStaticRecovery(unittest.TestCase):
    def test_static_requires_real_update(self):
        with tempfile.TemporaryDirectory() as folder:
            receiver = screen.UxPlayScreen.__new__(screen.UxPlayScreen)
            receiver.shm_dir = Path(folder)
            receiver.frame_glob = "frame_*.jpg"
            receiver._proc = None
            receiver._external_running = lambda _: True
            receiver._airplay_connected = lambda _: True
            clock = Clock()
            path = Path(folder) / "frame_1.jpg"
            path.write_bytes(screen.encode_jpeg(np.full((80,48,3), 140, np.uint8)))
            old = clock.time_ns() - 5_000_000_000
            os.utime(path, ns=(old, old))
            with patch.object(screen, "time", clock):
                with self.assertRaises(screen.FrameTimeout):
                    receiver.wait_live_again(timeout_s=.31)
                self.assertEqual(old, path.stat().st_mtime_ns)
                def publish():
                    stamp = clock.time_ns()
                    os.utime(path, ns=(stamp, stamp))
                clock.writes = [(clock.elapsed+.4, publish)]
                generation = receiver.wait_live_again(timeout_s=1)
                self.assertEqual(generation, receiver.live_jpeg().generation)
                receiver._airplay_connected = lambda _: False
                with self.assertRaises(screen.ScreenUnavailable):
                    receiver.wait_live_again()
