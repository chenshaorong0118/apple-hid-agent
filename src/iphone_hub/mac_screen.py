"""macOS UxPlay backend. GStreamer writes JPEG frames to an inherited pipe."""

import os
import shutil
import subprocess
import threading
import time

from .screen import LiveJPEG, MAX_FRAME_AGE_S, ScreenUnavailable, jpeg_dimensions
from .desktop_frames import DesktopFrames


def images(chunks):
    data = bytearray()
    for chunk in chunks:
        data.extend(chunk)
        while True:
            start = data.find(b"\xff\xd8")
            if start < 0:
                del data[:-1]
                break
            del data[:start]
            end = data.find(b"\xff\xd9", 2)
            if end < 0:
                if len(data) > 12_000_000:
                    data.clear()
                break
            yield bytes(data[: end + 2])
            del data[: end + 2]


class MacScreen(DesktopFrames):
    def __init__(self, name):
        exe = shutil.which("uxplay")
        if not exe:
            raise RuntimeError("Install UxPlay and GStreamer, then run hub serve again")
        self.sample = None
        self.generation = 0
        self.lock = threading.Lock()
        read_fd, write_fd = os.pipe()
        try:
            self.proc = subprocess.Popen(
                [
                    exe,
                    "-n",
                    name,
                    "-nh",
                    "-nohold",
                    "-avdec",
                    "-vsync",
                    "no",
                    "-as",
                    "0",
                    "-vs",
                    f"videoconvert ! jpegenc quality=85 ! fdsink fd={write_fd} sync=false",
                ],
                pass_fds=(write_fd,),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
            )
        except BaseException:
            os.close(read_fd)
            raise
        finally:
            os.close(write_fd)
        self.worker = threading.Thread(target=self._read, args=(read_fd,), daemon=True)
        self.worker.start()

    def _read(self, fd):
        with os.fdopen(fd, "rb", buffering=0) as pipe:
            for raw in images(iter(lambda: pipe.read(65536), b"")):
                dims = jpeg_dimensions(raw)
                if not dims:
                    continue
                now = time.time_ns()
                with self.lock:
                    prev = self.sample
                    if (
                        not prev
                        or (prev.width, prev.height) != dims
                        or not (0 <= now - prev.mtime_ns <= MAX_FRAME_AGE_S * 1e9)
                    ):
                        self.generation += 1
                    self.sample = LiveJPEG(raw, now, str(self.generation), *dims)

    def live_jpeg(self):
        with self.lock:
            f = self.sample
        if (
            self.proc.poll() is not None
            or not f
            or not 0 <= time.time_ns() - f.mtime_ns <= MAX_FRAME_AGE_S * 1e9
        ):
            raise ScreenUnavailable("Waiting for AirPlay")
        return f

    def status(self):
        try:
            f = self.live_jpeg()
        except ScreenUnavailable:
            return dict(
                airplay_connected=False,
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
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.worker.join(2)
