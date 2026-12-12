from __future__ import annotations

import os
import shutil
import struct
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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


class UxPlayScreen:
    """AirPlay receiver backed by UxPlay writing latest JPEG into RAM (/dev/shm) with zero disk IO."""

    def __init__(self, airplay_name: str = "iPhoneHub", use_vaapi: bool = False, auto_start: bool = True) -> None:
        self.airplay_name = airplay_name
        self.shm_dir = Path("/dev/shm/iphone-hub")
        self.shm_dir.mkdir(parents=True, exist_ok=True)
        self.frame_glob = "frame_*.jpg"
        self.frame_path = self.shm_dir / "frame_%06d.jpg"
        self.decoder_mode = "vaapi" if (use_vaapi and self._has_vaapi()) else "software"
        self._proc: subprocess.Popen[bytes] | None = None
        self._owns_proc = False
        if auto_start and not self._external_running():
            if not shutil.which("uxplay"):
                raise RuntimeError("uxplay not found in PATH")
            self._start()
            self._owns_proc = True

    @staticmethod
    def _airplay_connected(timeout_s: float = 2.0) -> bool:
        try:
            r = subprocess.run(["ss", "-tnp"], capture_output=True, text=True, timeout=timeout_s)
            return any("uxplay" in ln and "ESTAB" in ln for ln in r.stdout.splitlines())
        except Exception:
            return True

    @staticmethod
    def _external_running() -> bool:
        try:
            r = subprocess.run(["pgrep", "-x", "uxplay"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2)
            return r.returncode == 0
        except Exception:
            return False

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
            "uxplay",
            "-n", self.airplay_name,
            "-nh", "-nohold", "-vsync", "no",
            "-avdec" if self.decoder_mode == "software" else "-vd",
        ]
        if self.decoder_mode == "vaapi":
            cmd.append("vah264dec")
        cmd.extend(["-vs", sink, "-as", "0"])
        self._proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )

    @staticmethod
    def _fresh(mtime_ns: int, max_age_s: float, newer_than_ns: int | None) -> bool:
        return (newer_than_ns is None or mtime_ns > newer_than_ns) and (
            max_age_s <= 0 or time.time_ns() - mtime_ns <= max_age_s * 1_000_000_000
        )

    def _read_raw_latest(
        self, max_age_s: float = 8.0, *, newer_than_ns: int | None = None
    ) -> tuple[bytes, int] | None:
        dated: list[tuple[int, str, Path]] = []
        for fp in self.shm_dir.glob(self.frame_glob):
            try:
                mt = fp.stat().st_mtime_ns
                if self._fresh(mt, max_age_s, newer_than_ns):
                    dated.append((mt, fp.name, fp))
            except OSError:
                continue
        dated.sort(reverse=True)
        for _, _, fp in dated:
            try:
                with fp.open("rb") as stream:
                    before = os.fstat(stream.fileno())
                    if not self._fresh(before.st_mtime_ns, max_age_s, newer_than_ns):
                        continue
                    raw = stream.read()
                    after = os.fstat(stream.fileno())
            except OSError:
                continue
            # The rolling sink can still be writing. Tie the age to the bytes we read.
            if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size):
                continue
            if len(raw) > 512 and raw[:2] == b"\xff\xd8" and raw[-2:] == b"\xff\xd9":
                return raw, after.st_mtime_ns
        return None

    def latest_jpeg(self) -> bytes | None:
        """Zero-reencode fresh JPEG from /dev/shm while AirPlay is connected."""
        if not self._airplay_connected():
            return None
        sample = self._read_raw_latest()
        return sample[0] if sample is not None else None

    def status(self) -> dict[str, Any]:
        running = self._external_running() or (self._proc is not None and self._proc.poll() is None)
        connected = running and self._airplay_connected()
        width = None
        height = None
        has_frame = False
        if connected:
            sample = self._read_raw_latest()
            if sample is not None:
                has_frame = True
                dims = jpeg_dimensions(sample[0])
                if dims:
                    width, height = dims
        return {
            "airplay_name": self.airplay_name,
            "uxplay_running": running,
            "airplay_connected": connected,
            "has_frame": has_frame,
            "width": width,
            "height": height,
            "orientation": ("landscape" if (width and height and width > height) else "portrait") if (width and height) else None,
        }

    def _grab_before(
        self,
        target_width: int,
        deadline: float,
        max_age_s: float,
        newer_than_ns: int | None = None,
    ) -> tuple[Frame, int] | None:
        t0 = time.perf_counter()
        while (remaining := deadline - time.perf_counter()) > 0:
            if self._airplay_connected(timeout_s=min(2.0, remaining)) and time.perf_counter() < deadline:
                sample = self._read_raw_latest(max_age_s, newer_than_ns=newer_than_ns)
                if sample is not None:
                    raw, mtime_ns = sample
                    bgr = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
                    if bgr is not None:
                        small = resize_to_width(bgr, target_width)
                        jpg = encode_jpeg(small, quality=80)
                        if self._fresh(mtime_ns, max_age_s, newer_than_ns) and time.perf_counter() < deadline:
                            return Frame(
                                bgr=small,
                                jpeg=jpg,
                                # This is the receiver file time, not the phone's capture time.
                                captured_at=mtime_ns / 1_000_000_000,
                                capture_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                            ), mtime_ns
            time.sleep(max(0.0, min(0.05, deadline - time.perf_counter())))
        return None

    def grab(self, target_width: int = 540, wait_timeout_s: float = 10.0, max_frame_age_s: float = 8.0) -> Frame:
        sample = self._grab_before(target_width, time.perf_counter() + wait_timeout_s, max_frame_age_s)
        if sample is not None:
            return sample[0]
        raise TimeoutError(
            f"No fresh AirPlay frame received from UxPlay ({self.airplay_name}) within {wait_timeout_s}s. "
            "On iPhone/iPad, open Control Center > Screen Mirroring and pick the AirPlay name."
        )

    def wait_settled(
        self,
        timeout_s: float = 1.8,
        stable_ms: int = 320,
        target_width: int = 540,
        initial_delay_s: float = 0.35,
    ) -> Frame:
        deadline = time.perf_counter() + timeout_s
        after_ns = time.time_ns()
        if initial_delay_s > 0:
            time.sleep(min(initial_delay_s, max(0.0, deadline - time.perf_counter())))
        first = self._grab_before(target_width, deadline, 8.0, newer_than_ns=after_ns)
        if first is None:
            raise TimeoutError(f"No new AirPlay frame while waiting for the screen to settle ({self.airplay_name}).")
        prev, prev_ns = first
        stable_since_ns = prev_ns
        advanced = False
        while (remaining := deadline - time.perf_counter()) > 0:
            time.sleep(min(0.10, remaining))
            sample = self._grab_before(target_width, deadline, 8.0, newer_than_ns=prev_ns)
            if sample is None:
                break
            cur, cur_ns = sample
            changed, _ = frames_changed(prev.bgr, cur.bgr)
            prev, prev_ns = cur, cur_ns
            advanced = True
            if changed:
                stable_since_ns = cur_ns
            elif cur_ns - stable_since_ns >= stable_ms * 1_000_000:
                return cur
        if advanced:
            # Preserve the latest observation for a moving screen at the deadline.
            return prev
        raise TimeoutError(f"AirPlay stopped updating while waiting for the screen to settle ({self.airplay_name}).")

    def close(self) -> None:
        if self._owns_proc and self._proc and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        self._proc = None


def generate_synthetic_iphone_screen(width: int = 1179, height: int = 2556) -> np.ndarray:
    """Create a realistic synthetic iPhone UI image (Chinese + English + buttons + TabBar) for offline bench."""
    img = Image.new("RGB", (width, height), (245, 246, 250))
    draw = ImageDraw.Draw(img)

    font_candidates = [
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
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


class MockScreen:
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

    def latest_jpeg(self) -> bytes | None:
        return encode_jpeg(resize_to_width(self._full, 720), quality=80)

    def status(self) -> dict[str, Any]:
        h, w = self._full.shape[:2]
        return {
            "airplay_name": "MockScreen",
            "uxplay_running": True,
            "airplay_connected": True,
            "has_frame": True,
            "width": w,
            "height": h,
            "orientation": "landscape" if w > h else "portrait",
        }

    def grab(self, target_width: int = 540) -> Frame:
        t0 = time.perf_counter()
        small = resize_to_width(self._full, target_width)
        jpg = encode_jpeg(small, quality=80)
        return Frame(
            bgr=small,
            jpeg=jpg,
            captured_at=time.time(),
            capture_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    def wait_settled(self, timeout_s: float = 1.2, stable_ms: int = 220, target_width: int = 540) -> Frame:
        return self.grab(target_width=target_width)

    def close(self) -> None:
        pass
