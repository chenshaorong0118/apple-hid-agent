from __future__ import annotations

import os
import shutil
import struct
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .ports import ScreenSource as ScreenBackend


@dataclass
class Frame:
    bgr: np.ndarray
    jpeg: bytes
    captured_at: float
    capture_ms: float
    source: LiveJPEG | None = field(default=None, repr=False, compare=False)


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


def encode_jpeg(bgr: np.ndarray, quality: int = 80) -> bytes:
    ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        raise RuntimeError("Failed to encode JPEG frame")
    return buf.tobytes()


def resize_to_width(bgr: np.ndarray, target_width: int = 540) -> np.ndarray:
    h, w = bgr.shape[:2]
    if target_width <= 0 or w <= target_width:
        return bgr
    scale = target_width / float(w)
    return cv2.resize(bgr, (target_width, int(round(h * scale))), interpolation=cv2.INTER_AREA)


def frames_changed(a: np.ndarray, b: np.ndarray, threshold: float = 2.2) -> tuple[bool, float]:
    """Fast Mean Absolute Difference (MAD) on downscaled grayscale frames."""
    ga = cv2.resize(cv2.cvtColor(a, cv2.COLOR_BGR2GRAY), (135, 292), interpolation=cv2.INTER_AREA)
    gb = cv2.resize(cv2.cvtColor(b, cv2.COLOR_BGR2GRAY), (135, 292), interpolation=cv2.INTER_AREA)
    mad = float(np.mean(np.abs(ga.astype(np.float32) - gb.astype(np.float32))))
    return mad >= threshold, round(mad, 2)


MAX_FRAME_AGE_S = 3.0
_SHM_ROOT = Path("/dev/shm")


class ScreenUnavailable(RuntimeError):
    """The current action no longer has a trustworthy display."""


class FrameTimeout(TimeoutError):
    """Frame/settling deadline, distinct from model and HID timeouts."""


def screen_status(screen: ScreenBackend) -> dict[str, Any]:
    try:
        status = screen.status()
        if isinstance(status, dict):
            age = status.get("frame_age_ms")
            if status.get("frame_state", "live") != "live":
                return {**status, "has_frame": False}
            if age is not None and not 0 <= age <= MAX_FRAME_AGE_S * 1000:
                return {**status, "has_frame": False, "frame_state": "stale" if age > 0 else "future"}
            return status
    except Exception:
        pass
    return {"airplay_connected": None, "has_frame": False, "frame_state": "probe_unknown"}


def require_live_screen(screen: ScreenBackend, generation: str | None = None) -> dict[str, Any]:
    status = screen_status(screen)
    if status.get("airplay_connected") is not True or status.get("has_frame") is not True:
        raise ScreenUnavailable(f"画面不可用（{status.get('frame_state', 'unknown')}），已停止操作。")
    if generation is not None and generation != status.get("frame_generation", "0"):
        raise ScreenUnavailable("投屏曾中断，已停止旧指令。请重新确认画面。")
    return status


@dataclass
class _Sample:
    state: str
    mtime_ns: int | None = None
    raw: bytes | None = None
    generation: str = "0"


@dataclass(frozen=True)
class LiveJPEG:
    """Original JPEG and producer metadata from one verified sample, not status + a second read."""

    raw: bytes
    mtime_ns: int
    generation: str
    width: int
    height: int
    frame_id: str | None = field(default=None, repr=False, compare=False)


def wait_settled_jpeg(
    read: Callable[[], LiveJPEG], *, after_ns: int, generation: str, dimensions: tuple[int, int] | None,
    deadline: float, stable_ms: int = 320,
) -> LiveJPEG:
    """Wait for a *producer* sample after dispatch, never a re-encoded preview.

    One new VFR sample is sufficient if it remains live throughout the quiet
    window. Unlike wait_settled(), never return an animation at the deadline.
    The caller's read guard also checks cancellation and lease ownership.
    """
    reference = None
    stable_at = deadline
    newest_ns = 0
    while time.perf_counter() < deadline:
        frame = read()
        dims = (frame.width, frame.height)
        if dimensions is None:
            dimensions = dims  # Home can wake a display without a preceding ticket.
        if (frame.generation != generation or dims != dimensions or frame.mtime_ns < newest_ns
                or not 0 <= time.time_ns() - frame.mtime_ns <= MAX_FRAME_AGE_S * 1e9):
            raise ScreenUnavailable("Display changed or expired")
        newest_ns = frame.mtime_ns
        if newest_ns > after_ns:
            # Keep the actual JPEG and its original timestamp. Compare against
            # the last transition, not the last poll (slow drags accumulate).
            bgr = cv2.imdecode(np.frombuffer(frame.raw, np.uint8), cv2.IMREAD_REDUCED_COLOR_4)
            if bgr is None or bgr.max() < 8:
                raise ScreenUnavailable("Invalid frame")
            if reference is None or frames_changed(reference, bgr)[0]:
                reference = bgr
                stable_at = time.perf_counter() + stable_ms / 1000
            now = time.perf_counter()
            if stable_at <= now < deadline and 0 <= time.time_ns() - newest_ns <= MAX_FRAME_AGE_S * 1e9:
                return frame
        time.sleep(max(0.0, min(0.1, min(stable_at, deadline) - time.perf_counter())))
    raise FrameTimeout("No new settled frame")



def region_mad(a_gray, b_gray, roi=(0., 0., 1., 1.)):
    """Mean absolute grayscale difference in normalized coordinates."""
    x, y, right, bottom = roi
    if not (0 <= x < right <= 1 and 0 <= y < bottom <= 1):
        raise ValueError("invalid region")
    if a_gray.shape != b_gray.shape or a_gray.ndim != 2:
        raise ValueError("expected matching gray images")
    h, w = a_gray.shape
    if tuple(roi) == (0, 0, 1, 1):
        y = .05
    sl = np.s_[int(np.ceil(h*y)):int(h*bottom), int(w*x):int(w*right)]
    if not a_gray[sl].size:
        raise ValueError("empty region")
    return cv2.mean(cv2.absdiff(a_gray[sl], b_gray[sl]))[0]


def verify_static_frame(
    before_bgr: np.ndarray,
    after_bgr: np.ndarray,
    *,
    target_norm: tuple[int, int] | None = None,
    body_top: float = 0.06,
    global_mad_max: float = 1.0,
    block_mad_max: float = 4.0,
    roi_mad_max: float = 1.5,
    grid: tuple[int, int] = (8, 4),
) -> tuple[bool, dict[str, float | str]]:
    """Verify a fresh post-static frame still matches the planned screen and target."""
    if (
        before_bgr.ndim != 3
        or after_bgr.ndim != 3
        or before_bgr.shape != after_bgr.shape
        or before_bgr.shape[0] < 32
        or before_bgr.shape[1] < 32
        or int(after_bgr.max()) < 8
    ):
        return False, {"reason": "shape_or_black"}

    gray_a = cv2.cvtColor(before_bgr, cv2.COLOR_BGR2GRAY)
    gray_b = cv2.cvtColor(after_bgr, cv2.COLOR_BGR2GRAY)
    diff = cv2.absdiff(gray_a, gray_b)

    h, w = diff.shape
    top = min(h - 1, max(0, int(np.ceil(h * body_top))))
    body = diff[top:, :]
    body_mad = float(np.mean(body))
    if body_mad >= global_mad_max:
        return False, {"reason": "body_changed", "body_mad": round(body_mad, 3)}

    rows, cols = grid
    bh, bw = body.shape
    row_edges = np.linspace(0, bh, rows + 1, dtype=int)
    col_edges = np.linspace(0, bw, cols + 1, dtype=int)
    max_block_mad = 0.0
    for r in range(rows):
        r0, r1 = int(row_edges[r]), int(row_edges[r + 1])
        if r1 <= r0:
            continue
        for c in range(cols):
            c0, c1 = int(col_edges[c]), int(col_edges[c + 1])
            if c1 <= c0:
                continue
            block_mad = float(np.mean(body[r0:r1, c0:c1]))
            if block_mad > max_block_mad:
                max_block_mad = block_mad
    if max_block_mad >= block_mad_max:
        return False, {
            "reason": "block_changed",
            "body_mad": round(body_mad, 3),
            "max_block_mad": round(max_block_mad, 3),
        }

    metrics: dict[str, float | str] = {
        "reason": "ok",
        "body_mad": round(body_mad, 3),
        "max_block_mad": round(max_block_mad, 3),
    }
    if target_norm is not None:
        tx, ty = target_norm
        if not (0 <= tx <= 1000 and 0 <= ty <= 1000):
            return False, {**metrics, "reason": "invalid_target"}
        cx = round(w * tx / 1000.0)
        cy = round(h * ty / 1000.0)
        half_w = max(12, round(w * 0.08))
        half_h = max(12, round(h * 0.04))
        x0, x1 = max(0, cx - half_w), min(w, cx + half_w)
        y_min = top if cy >= top else 0
        y0, y1 = max(y_min, cy - half_h), min(h, cy + half_h)
        if x1 <= x0 or y1 <= y0:
            return False, {**metrics, "reason": "empty_target_roi"}
        roi_mad = float(np.mean(diff[y0:y1, x0:x1]))
        metrics["roi_mad"] = round(roi_mad, 3)
        if roi_mad >= roi_mad_max:
            return False, {**metrics, "reason": "target_changed"}

    return True, metrics


def draw_coord_grid(bgr, step=100):
    if not 1 <= step <= 1000:
        raise ValueError("invalid grid step")
    h, w = bgr.shape[:2]
    overlay = bgr.copy()
    for n in range(step, 1000, step):
        x, y = round(w*n/1000), round(h*n/1000)
        cv2.line(overlay, (x, 0), (x, h), (180, 100, 35))
        cv2.line(overlay, (0, y), (w, y), (180, 100, 35))
        for origin in ((x, 12), (1, y)):
            cv2.putText(overlay, str(n), origin, cv2.FONT_HERSHEY_SIMPLEX, .35, (245, 65, 15))
    return cv2.addWeighted(bgr, .77, overlay, .23, 0)


class VideoProbe:
    last_first_after: LiveJPEG | None = None
    last_settle_mode: str | None = None

    def wait_region_settled(self, roi, baseline_bgr, *, min_change_mad=10., quiet_frames=2,
                            timeout_s=1.5, after_ns=0):
        return self.wait_fast(timeout_s=timeout_s, target_width=baseline_bgr.shape[1],
                              baseline_bgr=baseline_bgr, roi=roi, min_change_mad=min_change_mad,
                              quiet_frames=quiet_frames, after_ns=after_ns)

    def wait_fast(self, *, timeout_s=1.8, target_width=540, stable_ms=320, quiet_frames=2,
                  after_ns=0, baseline_bgr=None, roi=(0., 0., 1., 1.), min_change_mad=0.):
        start = time.perf_counter()
        deadline = start + timeout_s
        self.last_first_after = self.last_settle_mode = None
        ambient_since = start
        ambient_frames = 0
        ref = prev_gray = base = identity = None
        previous = -1
        quiet = 0
        stable_at = deadline
        while time.perf_counter() < deadline:
            tick = time.perf_counter()
            bounded = getattr(self, "live_jpeg_before", None)
            f = bounded(deadline) if bounded else self.live_jpeg()
            key = f.generation, f.width, f.height
            if identity is None:
                identity = key
            if (identity != key or f.mtime_ns < previous or
                    not 0 <= time.time_ns()-f.mtime_ns <= MAX_FRAME_AGE_S*1e9):
                raise ScreenUnavailable("Frame expired or stream changed")
            if f.mtime_ns > max(previous, after_ns):
                gray = cv2.imdecode(np.frombuffer(f.raw, np.uint8), cv2.IMREAD_REDUCED_GRAYSCALE_8)
                if gray is None or gray.max() < 8:
                    raise ScreenUnavailable("Invalid video frame")
                if self.last_first_after is None:
                    self.last_first_after = f  # Retain producer bytes without another decode.
                if baseline_bgr is not None and base is None:
                    base = cv2.resize(cv2.cvtColor(baseline_bgr, cv2.COLOR_BGR2GRAY),
                                      gray.shape[::-1], interpolation=cv2.INTER_AREA)
                if base is not None and region_mad(base, gray, roi) < min_change_mad:
                    ref = prev_gray = None
                    quiet = 0
                    ambient_frames = 0
                else:
                    if ref is None or region_mad(ref, gray, roi) >= 2.2:
                        ref = gray
                        quiet = 0
                        stable_at = time.perf_counter() + stable_ms / 1000
                    else:
                        quiet += 1
                    if min_change_mad == 0:
                        step_motion = float("inf") if prev_gray is None else region_mad(prev_gray, gray, roi)
                        prev_gray = gray
                        if step_motion >= 6:
                            ambient_since = time.perf_counter()
                            ambient_frames = 0
                        else:
                            ambient_frames += 1
                previous = f.mtime_ns
            now = time.perf_counter()
            ambient = ambient_frames >= 2 and now - ambient_since >= max(stable_ms / 1000, .45)
            if ref is not None and (quiet >= quiet_frames or now >= stable_at or ambient):
                image = cv2.imdecode(np.frombuffer(f.raw, np.uint8), cv2.IMREAD_COLOR)
                if image is None or image.shape[:2] != (f.height, f.width):
                    raise ScreenUnavailable("Invalid frame dimensions")
                bgr = resize_to_width(image, target_width)
                jpg = f.raw if image is bgr else encode_jpeg(bgr)
                if (time.perf_counter() >= deadline or
                        not 0 <= time.time_ns()-f.mtime_ns <= MAX_FRAME_AGE_S*1e9 or
                        getattr(self, "observed_generation", f.generation) != f.generation):
                    break
                self.last_settle_mode = ("quiet" if quiet >= quiet_frames else
                                         "stable_window" if now >= stable_at else "ambient_motion")
                return Frame(bgr, jpg, f.mtime_ns / 1_000_000_000, (time.perf_counter()-start)*1000, source=f)
            time.sleep(max(0, min(tick+1/30, deadline)-now))
        raise FrameTimeout("No fresh settled frame satisfying the visual condition")


class UxPlayScreen(VideoProbe):
    """AirPlay receiver backed by UxPlay writing latest JPEG into RAM (/dev/shm) with zero disk IO."""

    def __new__(cls, *args: Any, **kwargs: Any) -> UxPlayScreen:
        # Keep the observed-interruption fence local even for receivers built without __init__.
        self = super().__new__(cls)
        self._after_ns = 0
        self._had_frame = False
        self._fence_lock = threading.Lock()
        return self

    def __init__(self, airplay_name: str = "iPhoneHub", use_vaapi: bool = False, auto_start: bool = True) -> None:
        self.airplay_name = airplay_name
        legacy = _SHM_ROOT / "iphone-hub"
        override = os.getenv("IPHONE_HUB_SHM_DIR")
        uid = os.getuid() if hasattr(os, "getuid") else None
        default = _SHM_ROOT / f"iphone-hub-{uid}" if uid is not None else legacy
        self.shm_dir = Path(override) if override else default
        self.frame_glob = "frame_*.jpg"
        self.decoder_mode = "vaapi" if (use_vaapi and self._has_vaapi()) else "software"
        self._proc: subprocess.Popen[bytes] | None = None
        self._owns_proc = False
        produce = auto_start and self._external_running() is False
        if produce:
            if not shutil.which(os.getenv("UXPLAY_BIN") or "uxplay"):
                raise RuntimeError("uxplay not found in PATH")
            self.shm_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        if uid is not None and self.shm_dir.exists():
            if self.shm_dir.is_symlink() or self.shm_dir.stat().st_uid != uid:
                raise PermissionError("Unsafe UxPlay frame directory")
            if produce:
                self.shm_dir.chmod(0o700)
        if not produce and not override and uid is not None and legacy.is_dir():
            # Older systemd runners still write here. Readers never clean or chmod it.
            if (not legacy.is_symlink() and legacy.stat().st_uid == uid
                    and self._read_raw_latest().state != "live"
                    and self._read_raw_latest(legacy).state == "live"):
                self.shm_dir = legacy
        self.frame_path = self.shm_dir / "frame_%06d.jpg"
        if produce:
            self._start()
            self._owns_proc = True

    @staticmethod
    def _airplay_connected(timeout_s: float = 2.0) -> bool | None:
        try:
            r = subprocess.run(["ss", "-tnp"], capture_output=True, text=True, timeout=timeout_s)
            if r.returncode or r.stderr or not r.stdout.strip():
                return None
            lines = r.stdout.splitlines()
            established = [line for line in lines if line.lstrip().startswith("ESTAB ")]
            if any('"uxplay"' in line for line in established):
                return True
            # Without a valid header/process ownership we cannot prove absence.
            if "Recv-Q" not in lines[0] or any("users:" not in line for line in established):
                return None
            return False
        except (OSError, subprocess.SubprocessError, UnicodeError):
            return None

    @staticmethod
    def _external_running(timeout_s: float = 2.0) -> bool | None:
        try:
            r = subprocess.run(["pgrep", "-x", "uxplay"], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=timeout_s)
            return {0: True, 1: False}.get(r.returncode)
        except (OSError, subprocess.SubprocessError):
            return None

    @staticmethod
    def _has_vaapi() -> bool:
        try:
            r = subprocess.run(
                ["gst-inspect-1.0", "vah264dec"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3,
            )
            return r.returncode == 0
        except Exception:
            return False

    def _start(self) -> None:
        sink = (
            f"videoconvert ! "
            f"jpegenc quality=85 ! multifilesink location={self.frame_path} max-files=3"
        )
        cmd = [
            os.getenv("UXPLAY_BIN") or "uxplay",
            "-n", self.airplay_name,
            "-nh", "-nohold", "-vsync", "no",
            "-avdec" if self.decoder_mode == "software" else "-vd",
        ]
        if self.decoder_mode == "vaapi":
            cmd.append("vah264dec")
        cmd.extend(["-vs", sink, "-as", "0"])
        if os.name == "posix":
            # Share the runner's directory lock. Exec in place so we still own UxPlay.
            cmd = ["flock", "-n", "--no-fork", str(self.shm_dir), *cmd]
        self._proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def _read_raw_latest(self, directory: Path | None = None) -> _Sample:
        # Never fall through to an older, attractive JPEG behind a black or corrupt one.
        try:
            frames = (directory or self.shm_dir).glob(self.frame_glob)
            newest = max(((p.stat().st_mtime_ns, p) for p in frames), default=None)
            if newest is None:
                return _Sample("missing")
            mt, path = newest
            with path.open("rb") as stream:
                before = os.fstat(stream.fileno())
                raw = stream.read()
                after = path.stat()
            if (not os.path.samestat(before, after) or before.st_mtime_ns != mt or
                    after.st_mtime_ns != mt or before.st_size != len(raw) or after.st_size != len(raw)):
                return _Sample("invalid")
            if not raw.startswith(b"\xff\xd8") or not raw.endswith(b"\xff\xd9") or not jpeg_dimensions(raw):
                return _Sample("invalid", mt)
            small = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_REDUCED_GRAYSCALE_8)
        except (OSError, cv2.error):
            return _Sample("invalid")
        if small is None:
            return _Sample("invalid", mt)
        age_ns = time.time_ns() - mt
        if age_ns < 0:
            return _Sample("future", mt)
        if age_ns > MAX_FRAME_AGE_S * 1e9:
            return _Sample("stale", mt)
        if small.max() < 8:
            return _Sample("black", mt)  # Possible lock, not proof of one.
        return _Sample("live", mt, raw)

    def _snapshot(self, deadline: float | None = None) -> tuple[bool | None, bool | None, _Sample]:
        def budget() -> float:
            return 2.0 if deadline is None else min(2.0, max(0.0, deadline - time.perf_counter()))

        started = self._after_ns
        running = connected = None
        try:
            running = (self._proc is not None and self._proc.poll() is None) or self._external_running(budget())
            if running is True and budget() > 0:
                connected = self._airplay_connected(budget())
            elif running is False:
                connected = False
        except Exception:
            connected = None
        if connected is True:
            sample = self._read_raw_latest()
        else:
            sample = _Sample("disconnected" if connected is False else "probe_unknown")

        # A simultaneous status/preview reader may have observed an interruption.
        # Never stamp that reader's new generation on an older JPEG.
        with self._fence_lock:
            if sample.raw is not None:
                if started != self._after_ns or (sample.mtime_ns or 0) <= self._after_ns:
                    sample = _Sample("waiting_new_frame", sample.mtime_ns)
                else:
                    self._had_frame = True
            elif sample.state != "missing" or self._had_frame:
                self._after_ns = max(self._after_ns + 1, time.time_ns())
                self._had_frame = False
            sample.generation = str(self._after_ns)
        return running, connected, sample

    @property
    def observed_generation(self) -> str:
        # Read the 1A interruption fence again after hashing without re-sampling the JPEG.
        return str(self._after_ns)

    def live_jpeg(self) -> LiveJPEG:
        return self.live_jpeg_before(None)

    def live_jpeg_before(self, deadline: float | None) -> LiveJPEG:
        running, connected, sample = self._snapshot(deadline)
        dims = jpeg_dimensions(sample.raw) if sample.raw else None
        if (running is not True or connected is not True or sample.state != "live" or
                not dims or not sample.raw or sample.mtime_ns is None or
                sample.generation != self.observed_generation):
            raise ScreenUnavailable("No live AirPlay frame")
        return LiveJPEG(sample.raw, sample.mtime_ns, sample.generation, *dims)

    def latest_jpeg(self) -> bytes | None:
        return self._snapshot()[2].raw

    def status(self) -> dict[str, Any]:
        running, connected, sample = self._snapshot()
        dims = jpeg_dimensions(sample.raw) if sample.raw else None
        width, height = dims or (None, None)
        return {
            "airplay_name": self.airplay_name,
            "uxplay_running": running,
            "airplay_connected": connected,
            "has_frame": sample.raw is not None,
            "frame_state": sample.state,
            "frame_generation": sample.generation,
            "frame_age_ms": round((time.time_ns() - sample.mtime_ns) / 1e6) if sample.mtime_ns else None,
            "width": width,
            "height": height,
            "orientation": ("landscape" if width > height else "portrait") if dims else None,
        }

    def wait_live_again(self, *, timeout_s=65., cancelled=lambda: False):
        """Wait through a static AirPlay interval, never re-date the last JPEG.

        A resumed producer starts a new observation. Callers must discard
        actions associated with the previous generation before using it.
        """
        end = time.perf_counter()+timeout_s
        while not cancelled() and time.perf_counter()<end:
            running, connected, sample = self._snapshot(end)
            if not running or not connected:
                raise ScreenUnavailable("AirPlay disconnected")
            if sample.state == "live" and sample.raw:
                return sample.generation
            if sample.state not in {"stale", "waiting_new_frame"}:
                raise ScreenUnavailable(f"Cannot resume from {sample.state}")
            time.sleep(max(0., min(.15, end-time.perf_counter())))
        raise FrameTimeout("Stopped or no fresh AirPlay frame")

    def _grab_before(
        self, target_width: int, deadline: float, max_age_s: float, newer_than_ns: int = 0,
    ) -> tuple[Frame, int] | None:
        t0 = time.perf_counter()
        generation = self._after_ns
        while time.perf_counter() < deadline:
            _, _, sample = self._snapshot(deadline)
            if self._after_ns != generation or sample.state not in {"live", "missing", "waiting_new_frame"}:
                raise FrameTimeout(f"No fresh AirPlay frame ({sample.state}).")
            mt = sample.mtime_ns
            if sample.raw and mt is not None and mt > newer_than_ns and time.perf_counter() < deadline:
                try:
                    bgr = cv2.imdecode(np.frombuffer(sample.raw, np.uint8), cv2.IMREAD_COLOR)
                except cv2.error as exc:
                    raise FrameTimeout("No fresh AirPlay frame (decode failed).") from exc
                if bgr is None:
                    raise FrameTimeout("No fresh AirPlay frame (decode failed).")
                small = resize_to_width(bgr, target_width)
                jpg = encode_jpeg(small, quality=80)
                if (self._after_ns == generation and 0 <= time.time_ns() - mt <= min(max_age_s, MAX_FRAME_AGE_S) * 1e9
                        and time.perf_counter() < deadline):
                    source = LiveJPEG(sample.raw, mt, sample.generation, bgr.shape[1], bgr.shape[0])
                    return Frame(small, jpg, mt / 1_000_000_000, round((time.perf_counter() - t0) * 1000, 1), source), mt
            time.sleep(max(0.0, min(0.05, deadline - time.perf_counter())))
        return None

    def grab(self, target_width: int = 540, wait_timeout_s: float = 10.0,
             max_frame_age_s: float = MAX_FRAME_AGE_S) -> Frame:
        sample = self._grab_before(target_width, time.perf_counter() + wait_timeout_s, max_frame_age_s)
        if sample is None:
            raise FrameTimeout(f"No fresh AirPlay frame from UxPlay ({self.airplay_name}) within {wait_timeout_s}s.")
        return sample[0]

    def wait_settled(
        self,
        timeout_s: float = 1.8,
        stable_ms: int = 320,
        target_width: int = 540,
        initial_delay_s: float = 0.35,
        *, quiet_frames: int | None = None, after_ns: int = 0,
    ) -> Frame:
        deadline = time.perf_counter() + timeout_s
        generation = self._after_ns
        if initial_delay_s > 0:
            time.sleep(min(initial_delay_s, max(0.0, deadline - time.perf_counter())))
        if quiet_frames is not None:
            return self.wait_fast(timeout_s=deadline-time.perf_counter(), target_width=target_width,
                                  stable_ms=stable_ms, quiet_frames=quiet_frames, after_ns=after_ns)
        # A static VFR page need not produce two new JPEGs. Measure quiet time
        # monotonically, but re-probe and validate the original mtime on every poll.
        prev = None
        stable_at = deadline
        while time.perf_counter() < deadline:
            sample = self._grab_before(target_width, deadline, MAX_FRAME_AGE_S)
            if sample is None:
                break
            cur, mt = sample
            if prev is None or frames_changed(prev.bgr, cur.bgr)[0]:
                stable_at = time.perf_counter() + stable_ms / 1000
            if generation != self._after_ns or not 0 <= time.time_ns() - mt <= MAX_FRAME_AGE_S * 1e9:
                raise FrameTimeout("AirPlay interrupted or frame expired while settling.")
            now = time.perf_counter()
            if now >= deadline:
                break
            # On the last in-budget poll, return the current trusted observation
            # even during animation. It is not proof that the preceding action succeeded.
            if now >= stable_at or deadline - now <= 0.05:
                return cur
            prev = cur
            time.sleep(min(0.1, stable_at - now, (deadline - now) / 2))
        raise FrameTimeout("No fresh AirPlay frame available within the settle deadline.")

    def close(self) -> None:
        if self._owns_proc and self._proc and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                try:
                    self._proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
        self._proc = None


def generate_synthetic_iphone_screen(width: int = 1179, height: int = 2556) -> np.ndarray:
    """Create a realistic synthetic iPhone UI image (Chinese + English + buttons + TabBar) for offline bench."""
    img = Image.new("RGB", (width, height), (245, 246, 250))
    draw = ImageDraw.Draw(img)

    font_candidates = [
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    if os.name == "nt":
        fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        font_candidates.extend(str(fonts / name) for name in ("msyh.ttc", "arial.ttf"))
    font_path = next((p for p in font_candidates if os.path.exists(p)), None)
    font_lg = ImageFont.truetype(font_path, 48) if font_path else ImageFont.load_default()
    font_md = ImageFont.truetype(font_path, 38) if font_path else ImageFont.load_default()
    font_sm = ImageFont.truetype(font_path, 30) if font_path else ImageFont.load_default()

    # Status bar & search bar
    draw.text((60, 40), "13:08", fill=(20, 20, 20), font=font_md)
    draw.text((width - 210, 40), "5G  92%", fill=(20, 20, 20), font=font_md)
    draw.rounded_rectangle([50, 150, width - 50, 250], radius=28, fill=(255, 255, 255), outline=(200, 205, 215), width=3)
    draw.text((95, 178), "搜索咖啡 / Search Coffee", fill=(130, 135, 145), font=font_md)

    # Cards list
    cards = [
        ("瑞幸咖啡 (中关村店)", "生椰拿铁 · 月售 2800+", "去下单"),
        ("星巴克专星送", "美式咖啡 · 30分钟送达", "去下单"),
        ("库迪咖啡 COTTI", "柚见美式 · 满20减5", "去下单"),
        ("Manner Coffee", "燕麦拿铁 · 评分 4.9", "去下单"),
    ]
    y = 310
    for title, sub, btn in cards:
        draw.rounded_rectangle([50, y, width - 50, y + 290], radius=30, fill=(255, 255, 255), outline=(225, 228, 235), width=2)
        draw.rounded_rectangle([85, y + 45, 265, y + 225], radius=24, fill=(65, 130, 240))
        draw.text((300, y + 50), title, fill=(25, 25, 30), font=font_lg)
        draw.text((300, y + 125), sub, fill=(110, 115, 125), font=font_sm)
        draw.rounded_rectangle([width - 270, y + 185, width - 85, y + 255], radius=22, fill=(25, 118, 255))
        draw.text((width - 235, y + 200), btn, fill=(255, 255, 255), font=font_sm)
        y += 330

    # Bottom TabBar
    bar_y = height - 210
    draw.rectangle([0, bar_y, width, height], fill=(255, 255, 255))
    draw.line([0, bar_y, width, bar_y], fill=(220, 220, 225), width=2)
    tabs = ["首页", "订单", "消息", "我的"]
    col_w = width // len(tabs)
    for i, label in enumerate(tabs):
        cx = i * col_w + col_w // 2
        draw.ellipse([cx - 28, bar_y + 28, cx + 28, bar_y + 84], fill=(80, 140, 245) if i == 0 else (180, 185, 195))
        draw.text((cx - 32, bar_y + 102), label, fill=(25, 118, 255) if i == 0 else (90, 95, 105), font=font_sm)

    rgb = np.array(img)
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)


class MockScreen(VideoProbe):
    """Offline synthetic screen backend for testing and benchmarking without an iPhone."""

    def __init__(self, image_path: Path | None = None, landscape: bool = False) -> None:
        if image_path and image_path.exists():
            bgr = cv2.imread(str(image_path))
            if bgr is None:
                raise RuntimeError(f"Failed to read mock image: {image_path}")
            self._full = bgr
        elif landscape:
            self._full = generate_synthetic_iphone_screen(1646, 1080)
        else:
            self._full = generate_synthetic_iphone_screen()

    def live_jpeg(self) -> LiveJPEG:
        mt = time.time_ns()
        status = require_live_screen(self)
        mt -= int(status.get("frame_age_ms", 0) * 1_000_000)
        frame = resize_to_width(self._full.copy(), 720)
        if frame.max() < 8:
            raise ScreenUnavailable("Black mock frame")
        h, w = frame.shape[:2]
        return LiveJPEG(encode_jpeg(frame), mt, status.get("frame_generation", "0"), w, h)

    def latest_jpeg(self) -> bytes | None:
        return encode_jpeg(resize_to_width(self._full, 720), quality=80)

    def status(self) -> dict[str, Any]:
        h, w = self._full.shape[:2]
        black = self._full.max() < 8
        return {
            "airplay_name": "MockScreen",
            "frame_age_ms": 0,
            "frame_generation": "0",
            "uxplay_running": True,
            "airplay_connected": True,
            "has_frame": not black,
            "frame_state": "black" if black else "live",
            "width": w,
            "height": h,
            "orientation": "landscape" if w > h else "portrait",
        }

    def grab(self, target_width: int = 540) -> Frame:
        t0 = time.perf_counter()
        image = self._full.copy()
        stamp = time.time_ns()
        small = resize_to_width(image, target_width)
        jpg = encode_jpeg(small, quality=80)
        raw = resize_to_width(image, 720)
        source = LiveJPEG(encode_jpeg(raw), stamp, getattr(self, "observed_generation", "0"), raw.shape[1], raw.shape[0])
        return Frame(small, jpg, stamp / 1_000_000_000, round((time.perf_counter() - t0) * 1000, 1), source)

    def wait_settled(self, timeout_s: float = 1.2, stable_ms: int = 220, target_width: int = 540) -> Frame:
        return self.grab(target_width=target_width)

    def close(self) -> None:
        pass
