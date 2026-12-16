"""Capture only the UxPlay video HWND. Never fall back to a monitor."""

import ctypes
from ctypes import wintypes as wt
import threading
import time

from .desktop_frames import DesktopFrames
import psutil

from .screen import MAX_FRAME_AGE_S, LiveJPEG, ScreenUnavailable, encode_jpeg


def video_window():
    u = ctypes.windll.user32
    hwnd = u.FindWindowW(None, "AirPlay Video Stream")
    if not hwnd or u.IsIconic(hwnd):
        return None
    pid = wt.DWORD()
    u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    try:
        if psutil.Process(pid.value).name().lower() in {
            "uxplay.exe",
            "uxplay-windows.exe",
        }:
            if not u.IsWindowVisible(hwnd):
                # A hidden launcher may hide the first GStreamer window.
                # Reveal just the video underneath other windows without focus.
                u.SetWindowPos(hwnd, 1, 0, 0, 0, 0, 0x53)
            return hwnd if u.IsWindowVisible(hwnd) else None
    except psutil.Error:
        pass
    return None


def crop_client(hwnd, buf, aspect):
    u = ctypes.windll.user32
    # WGC supplies physical pixels, including on 150% scaled monitors.
    u.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    previous = u.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    try:
        return _physical_client(hwnd, buf, aspect)
    finally:
        if previous:
            u.SetThreadDpiAwarenessContext(ctypes.c_void_p(previous))


def _physical_client(hwnd, buf, aspect):
    u = ctypes.windll.user32
    ext, client, origin = wt.RECT(), wt.RECT(), wt.POINT()
    if (
        ctypes.windll.dwmapi.DwmGetWindowAttribute(
            hwnd, 9, ctypes.byref(ext), ctypes.sizeof(ext)
        )
        or not u.GetClientRect(hwnd, ctypes.byref(client))
        or not u.ClientToScreen(hwnd, ctypes.byref(origin))
    ):
        raise ScreenUnavailable("No client area")
    x, y = origin.x - ext.left, origin.y - ext.top
    w, h = client.right, client.bottom
    if min(x, y) < 0 or min(w, h) < 2 or x + w > buf.shape[1] or y + h > buf.shape[0]:
        raise ScreenUnavailable("Window resizing")
    if aspect:
        cw, ch = min(w, round(h * aspect)), min(h, round(w / aspect))
        x, y = x + (w - cw) // 2, y + (h - ch) // 2
        w, h = cw, ch
    return buf[y : y + h, x : x + w, :3].copy()


class WindowsScreen(DesktopFrames):
    def __init__(self, aspect=None):
        self.aspect = aspect
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.generation = 0
        self.sample = None
        self.hwnd = None
        self.worker = threading.Thread(target=self._watch, daemon=True)
        self.worker.start()

    def _watch(self):
        from windows_capture import WindowsCapture

        while not self.stop.wait(0.25):
            hwnd = video_window()
            if not hwnd:
                continue
            ended = threading.Event()
            with self.lock:
                self.generation += 1
                generation = self.generation
                self.hwnd = hwnd
            control = None
            try:

                def on_frame_arrived(frame, capture_control):
                    stamp = time.time_ns()
                    try:
                        bgr = crop_client(hwnd, frame.frame_buffer, self.aspect)
                        h, w = bgr.shape[:2]
                        shot = LiveJPEG(
                            encode_jpeg(bgr, 88), stamp, str(generation), w, h
                        )
                    except Exception:
                        shot = None
                    with self.lock:
                        if self.hwnd == hwnd and self.generation == generation:
                            self.sample = shot

                def on_closed():
                    ended.set()

                def start_capture():
                    cap = WindowsCapture(
                        window_hwnd=hwnd,
                        cursor_capture=False,
                        draw_border=False,
                        minimum_update_interval=50,
                    )
                    cap.event(on_frame_arrived)
                    cap.event(on_closed)
                    return cap.start_free_threaded()

                control = start_capture()
                started = time.monotonic()
                while (
                    not self.stop.wait(0.1)
                    and not ended.is_set()
                    and video_window() == hwnd
                ):
                    # WGC often stops delivering frames on static pages. Request
                    # a new physical window capture, never re-date cached bytes.
                    with self.lock:
                        last = self.sample
                    if time.monotonic() - started < 1.25:
                        continue
                    if last and 0 <= time.time_ns() - last.mtime_ns < 1_250_000_000:
                        continue
                    control.stop()
                    control = None
                    if ended.is_set() or video_window() != hwnd or self.stop.is_set():
                        break
                    control = start_capture()
                    started = time.monotonic()
            except Exception as exc:
                print("UxPlay capture:", type(exc).__name__, flush=True)
                self.stop.wait(1)
            finally:
                with self.lock:
                    self.sample = self.hwnd = None
                if control:
                    try:
                        control.stop()
                    except Exception:
                        pass

    def live_jpeg(self):
        with self.lock:
            shot, hwnd = self.sample, self.hwnd
        if (
            not shot
            or not hwnd
            or video_window() != hwnd
            or not (0 <= time.time_ns() - shot.mtime_ns <= MAX_FRAME_AGE_S * 1e9)
        ):
            raise ScreenUnavailable("No current UxPlay frame")
        return shot

    def status(self):
        try:
            f = self.live_jpeg()
        except ScreenUnavailable:
            return dict(
                airplay_connected=bool(video_window()),
                has_frame=False,
                frame_state="no_live_frame",
                frame_generation=str(self.generation),
            )
        return dict(
            airplay_connected=True,
            has_frame=True,
            frame_state="live",
            frame_generation=f.generation,
            frame_age_ms=(time.time_ns() - f.mtime_ns) / 1e6,
            orientation="portrait" if f.width <= f.height else "landscape",
            width=f.width,
            height=f.height,
        )

    def close(self):
        self.stop.set()
        self.worker.join(3)
