from __future__ import annotations

import math
from collections import deque

import numpy as np

SAMPLE_RATE = 24000
FRAME_MS = 20
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000  # 480 samples
FRAME_BYTES = FRAME_SAMPLES * 2  # 960 bytes (s16le mono)

DTMF_FREQS: dict[str, tuple[float, float]] = {
    "1": (697.0, 1209.0), "2": (697.0, 1336.0), "3": (697.0, 1477.0), "A": (697.0, 1633.0),
    "4": (770.0, 1209.0), "5": (770.0, 1336.0), "6": (770.0, 1477.0), "B": (770.0, 1633.0),
    "7": (852.0, 1209.0), "8": (852.0, 1336.0), "9": (852.0, 1477.0), "C": (852.0, 1633.0),
    "*": (941.0, 1209.0), "0": (941.0, 1336.0), "#": (941.0, 1477.0), "D": (941.0, 1633.0),
}


def pcm16_rms(pcm: bytes) -> float:
    if len(pcm) < 2:
        return 0.0
    arr = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
    if arr.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(arr * arr)))


def is_narrowband_ringback(pcm: bytes) -> bool:
    """Detect pure single/dual-tone telephone ringback (e.g. 450Hz CN / 440+480Hz US) vs broadband speech."""
    if len(pcm) < 512:
        return False
    arr = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
    spec = np.abs(np.fft.rfft(arr * np.hanning(len(arr))))
    if spec.size < 16:
        return False
    # Look at 250Hz..3400Hz telephone band
    freqs = np.fft.rfftfreq(len(arr), d=1.0 / SAMPLE_RATE)
    mask = (freqs >= 250.0) & (freqs <= 3400.0)
    band = spec[mask]
    if band.size < 8:
        return False
    total = float(np.sum(band)) + 1e-6
    # Top 3 bins concentration: pure ringback tone concentrates >62% energy in <=3 bins around 400-520Hz
    top3 = float(np.sum(np.sort(band)[-3:]))
    peak_freq = float(freqs[mask][int(np.argmax(band))])
    return (top3 / total) > 0.62 and (360.0 <= peak_freq <= 540.0)


def generate_dtmf_pcm24(digits: str, tone_ms: int = 120, gap_ms: int = 70, amplitude: float = 0.35) -> bytes:
    """Synthesize ITU-T Q.23 DTMF tones at 24kHz mono PCM16."""
    chunks: list[np.ndarray] = []
    tone_n = int(SAMPLE_RATE * tone_ms / 1000)
    gap_n = int(SAMPLE_RATE * gap_ms / 1000)
    pause_n = int(SAMPLE_RATE * 500 / 1000)
    t = np.arange(tone_n, dtype=np.float32) / float(SAMPLE_RATE)
    # 5ms cosine fade in/out to avoid click artifacts
    fade = min(120, tone_n // 4)
    env = np.ones(tone_n, dtype=np.float32)
    if fade > 0:
        ramp = 0.5 * (1.0 - np.cos(np.linspace(0.0, math.pi, fade, dtype=np.float32)))
        env[:fade] = ramp
        env[-fade:] = ramp[::-1]

    for ch in digits.upper():
        if ch == ",":
            chunks.append(np.zeros(pause_n, dtype=np.int16))
            continue
        pair = DTMF_FREQS.get(ch)
        if not pair:
            continue
        f1, f2 = pair
        sig = 0.5 * (np.sin(2.0 * math.pi * f1 * t) + np.sin(2.0 * math.pi * f2 * t)) * env * amplitude * 32767.0
        chunks.append(np.clip(sig, -32767, 32767).astype(np.int16))
        chunks.append(np.zeros(gap_n, dtype=np.int16))

    if not chunks:
        return b""
    return np.concatenate(chunks).tobytes()


class SmartAnswerGate:
    """Filters telephone ringback tones & silence until real human speech is detected."""

    def __init__(self, rms_threshold: float = 200.0, hold_frames: int = 8, preroll_frames: int = 30) -> None:
        self.rms_threshold = rms_threshold
        self.hold_frames = hold_frames  # 8 * 20ms = 160ms sustained non-ringback speech
        self._preroll: deque[bytes] = deque(maxlen=preroll_frames)
        self._speech_streak = 0
        self._ring_buf = bytearray()

    def reset(self) -> None:
        self._preroll.clear()
        self._speech_streak = 0
        self._ring_buf.clear()

    def feed(self, frame20ms: bytes) -> str | None:
        self._preroll.append(frame20ms)
        rms = pcm16_rms(frame20ms)
        if rms < self.rms_threshold:
            self._speech_streak = max(0, self._speech_streak - 1)
            return None

        self._ring_buf.extend(frame20ms)
        if len(self._ring_buf) > FRAME_BYTES * 5:
            del self._ring_buf[: len(self._ring_buf) - FRAME_BYTES * 5]

        if len(self._ring_buf) >= FRAME_BYTES * 3 and is_narrowband_ringback(bytes(self._ring_buf)):
            self._speech_streak = 0
            return None

        self._speech_streak += 1
        if self._speech_streak >= self.hold_frames:
            return f"speech_detected (rms={rms:.0f})"
        return None

    def take_preroll(self) -> bytes:
        data = b"".join(self._preroll)
        self._preroll.clear()
        return data
