from __future__ import annotations

import glob
import re
import secrets
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Callable

import serial

from .ports import HIDActuator as HIDBackend

# Standard USB HID Usage Page 0x07 keycodes for control/editing combos
KEY_MAP: dict[str, tuple[int, int]] = {
    "enter": (0x00, 0x28),
    "return": (0x00, 0x28),
    "esc": (0x00, 0x29),
    "escape": (0x00, 0x29),
    "backspace": (0x00, 0x2A),
    "delete": (0x00, 0x2A),
    "tab": (0x00, 0x2B),
    "space": (0x00, 0x2C),
    "right": (0x00, 0x4F),
    "left": (0x00, 0x50),
    "down": (0x00, 0x51),
    "up": (0x00, 0x52),
    "cmd+a": (0x08, 0x04),
    "cmd+c": (0x08, 0x06),
    "cmd+v": (0x08, 0x19),
    "cmd+x": (0x08, 0x1B),
    "cmd+z": (0x08, 0x1D),
    "cmd+space": (0x08, 0x2C),
}

_STATUS_KV_RE = re.compile(r"(?<!\S)([a-zA-Z_]+)=(-?\d+)(?=\s|$)")


def parse_status_reply(reply: str) -> dict[str, int]:
    """Parse `[STATUS] conn=1 enc=1 orient=1 map=429 sent=823 fail=0` into ints."""
    return {m.group(1): int(m.group(2)) for m in _STATUS_KV_RE.finditer(reply or "")}


@dataclass
class HIDResult:
    ok: bool
    cmd: str
    reply: str
    rtt_ms: float
    # The board may have executed the command before the serial reply was lost.
    outcome_unknown: bool = False


def discover_serial_port(preferred: str = "") -> str | None:
    if preferred:
        return preferred
    by_id = sorted(glob.glob("/dev/serial/by-id/*ESP32*"))
    if by_id:
        return by_id[0]
    candidates = sorted(glob.glob("/dev/ttyACM*") + glob.glob("/dev/ttyUSB*"))
    return candidates[0] if candidates else None


def _to10k(v: int) -> int:
    return max(0, min(10000, int(round(v * 10))))


def _invalid_command(line: str) -> bool:
    # CAN starts a new frame; the 1024-byte budget excludes framing and LF.
    return any(c in line for c in ("\n", "\x18", "\0")) or len(line.encode("utf-8")) > 1024


class SerialHID:
    """Thread-safe, auto-reconnecting USB CDC client for iHIDCore-Hub ESP32-S3 firmware."""

    def __init__(
        self, port: str = "", baud: int = 115200, timeout: float = 4.0, *,
        port_for_open: Callable[[str], str] | None = None,
    ) -> None:
        self._port_for_open = port_for_open
        self._preferred_port = port
        self._baud = baud
        self._timeout = timeout
        self._lock = threading.RLock()
        self._closed = threading.Event()
        self._inhibit = threading.Event()
        self._tagged = False
        self.port = ""
        self.ser: serial.Serial | None = None
        self._connect()

    def bind_inhibit(self, inhibit: threading.Event) -> None:
        """Bind before publishing this handle to any hub worker."""
        self._inhibit = inhibit

    @contextmanager
    def _command_lock(self):
        with self._lock:
            try:
                yield
            finally:
                if self._closed.is_set():
                    self._disconnect()

    def _connect(self) -> None:
        resolved = discover_serial_port(self._preferred_port)
        if not resolved:
            raise RuntimeError("No ESP32-S3 serial port found (/dev/serial/by-id/* or /dev/ttyACM*)")
        if self._port_for_open is not None:
            resolved = self._port_for_open(resolved)
        self.port = resolved
        if self.ser is not None:
            try:
                self.ser.close()
            except Exception:
                pass
            self.ser = None
        self._tagged = False
        self.ser = serial.Serial(
            resolved, baudrate=self._baud, timeout=self._timeout, write_timeout=self._timeout, exclusive=True,
        )
        time.sleep(0.15)
        self.ser.reset_input_buffer()

    def _exchange(self, line: str, wait_prefix: tuple[str, ...]) -> str | None:
        """Match a single complete v2 reply, never a late ACK, event, or partial line."""
        assert self.ser is not None
        # A fresh request ID on every attempt also separates different host processes.
        # CAN resets the firmware's line buffer without committing a previous short write.
        tag = b"@" + secrets.token_hex(16).encode("ascii") + b" "
        payload = b"\x18" + tag + line.encode("utf-8") + b"\n"
        if self.ser.write(payload) != len(payload):
            raise OSError("short serial write")
        self.ser.flush()
        deadline = time.perf_counter() + self._timeout
        try:
            while (remaining := deadline - time.perf_counter()) > 0:
                self.ser.timeout = remaining
                raw = self.ser.read_until(b"\n", size=2048)
                if not raw.endswith(b"\n"):  # Timed out mid-reply or exceeded line budget.
                    return None
                if not raw.startswith(tag):
                    continue
                text = raw[len(tag):].rstrip(b"\r\n").decode("utf-8", errors="replace")
                if text.partition(" ")[0] in wait_prefix:
                    return text
        finally:
            self.ser.timeout = self._timeout
        return None

    def _send_once(self, line: str, wait_prefix: tuple[str, ...]) -> HIDResult:
        t0 = time.perf_counter()
        text = self._exchange(line, wait_prefix)
        rtt_ms = round((time.perf_counter() - t0) * 1000, 1)
        if text is not None:
            self._tagged = True
            return HIDResult(not text.startswith("[ERR]"), line, text, rtt_ms)
        if line == "s":
            return HIDResult(False, line, "[ERR] no tagged status; check serial link or upgrade hub firmware to v2", rtt_ms)
        return HIDResult(
            False, line, "[ERR] serial command outcome unknown: reply timed out; not retried", rtt_ms,
            outcome_unknown=True,
        )

    def send_cmd(self, line: str, wait_prefix: tuple[str, ...] = ("[OK]", "[ERR]")) -> HIDResult:
        # One frame per call: CAN is reserved for recovery and must never be injected by text.
        line = line.replace("\r", "")
        if _invalid_command(line):
            return HIDResult(False, line, "[ERR] invalid or oversized serial command", 0.0)
        read_only = line == "s"
        if read_only:
            wait_prefix = ("[STATUS]",)
        else:
            wait_prefix = tuple(p for p in wait_prefix if p in ("[OK]", "[ERR]"))
        attempts = 2 if read_only else 1
        with self._command_lock():
            for attempt in range(attempts):
                if self._closed.is_set() or (not read_only and self._inhibit.is_set()):
                    return HIDResult(False, line, "[ERR] control stopped", 0.0)
                try:
                    if self.ser is None or not self.ser.is_open:
                        self._connect()
                    if not read_only and not self._tagged:
                        # Never send a mutation to a legacy board. Probe even with BLE offline.
                        probe = self._send_once("s", ("[STATUS]",))
                        if not probe.ok:
                            self._disconnect()
                            return HIDResult(False, line, probe.reply, probe.rtt_ms)
                except (OSError, RuntimeError) as exc:
                    result = HIDResult(False, line, f"[ERR] serial setup failed before command: {exc}", 0.0)
                else:
                    try:
                        # Recheck after reconnect/probe. This is the commit point for
                        # each individual command, including clear and multiline type.
                        if self._closed.is_set() or (not read_only and self._inhibit.is_set()):
                            return HIDResult(False, line, "[ERR] control stopped", 0.0)
                        result = self._send_once(line, wait_prefix)
                    except OSError as exc:
                        if read_only:
                            result = HIDResult(False, line, f"[ERR] serial status failed: {exc}", 0.0)
                        else:
                            result = HIDResult(
                                False, line,
                                f"[ERR] serial command outcome unknown: {exc}; not retried",
                                0.0, outcome_unknown=True,
                            )
                    else:
                        # Reopen after a missing ACK. Only the tag, not a port flush,
                        # keeps a delayed response from satisfying the next request.
                        if result.outcome_unknown or (read_only and not result.ok):
                            self._disconnect()
                        return result
                self._disconnect()
                if attempt + 1 < attempts:
                    time.sleep(0.25)
            return result

    def status(self) -> HIDResult:
        return self.send_cmd("s", wait_prefix=("[STATUS]",))

    def status_info(self) -> dict[str, Any]:
        res = self.status()
        parsed = parse_status_reply(res.reply)
        return {
            "ok": res.ok,
            "port": self.port,
            "rtt_ms": res.rtt_ms,
            "reply": res.reply,
            "ble_connected": res.ok and parsed.get("conn", -1) >= 0,
            "encrypted": parsed.get("enc", 0) == 1,
            "orient": parsed.get("orient"),
            "map_bytes": parsed.get("map"),
            "sent": parsed.get("sent"),
            "fail": parsed.get("fail"),
        }

    def set_orient(self, orient: int) -> HIDResult:
        val = int(orient) % 4
        return self.send_cmd(f"orient {val}")

    def tap(self, x1000: int, y1000: int, hold_ms: int = 45) -> HIDResult:
        return self.send_cmd(f"tap {_to10k(x1000)} {_to10k(y1000)} {hold_ms}")

    def hold(self, x1000: int, y1000: int, hold_ms: int = 800) -> HIDResult:
        return self.send_cmd(f"hold {_to10k(x1000)} {_to10k(y1000)} {hold_ms}")

    def swipe(self, x1: int, y1: int, x2: int, y2: int, ms: int = 260) -> HIDResult:
        return self.send_cmd(f"swipe {_to10k(x1)} {_to10k(y1)} {_to10k(x2)} {_to10k(y2)} {ms} 20")

    def pinch(self, cx: int, cy: int, r1: int, r2: int, ms: int = 360) -> HIDResult:
        return self.send_cmd(f"pinch {_to10k(cx)} {_to10k(cy)} {_to10k(r1)} {_to10k(r2)} {ms} 24")

    def rotate(self, cx: int, cy: int, radius: int, degrees: int, ms: int = 600) -> HIDResult:
        # Symmetric endpoints keep the final finger separation unchanged on rectangular screens.
        half = degrees / 2
        return self.send_cmd(f"rotate {_to10k(cx)} {_to10k(cy)} {_to10k(radius)} {-half:g} {half:g} {ms}")

    def type_text(self, text: str) -> HIDResult:
        # Firmware w:<utf8> uses HID Usage Page 0x10 fast-switch (~10ms/unit).
        # Preserve embedded newlines by splitting and pressing Enter between lines.
        lines = text.replace("\r", "").split("\n")
        if any(_invalid_command(f"w:{part}") for part in lines):
            return HIDResult(False, "type", "[ERR] invalid or oversized serial command", 0.0)
        total_ms = 0.0
        replies: list[str] = []
        for idx, part in enumerate(lines):
            if part:
                res = self.send_cmd(f"w:{part}")
                total_ms += res.rtt_ms
                replies.append(res.reply)
                if not res.ok:
                    return HIDResult(False, f"w:{text}", " | ".join(replies), round(total_ms, 1), res.outcome_unknown)
            if idx < len(lines) - 1:
                kres = self.key("enter")
                total_ms += kres.rtt_ms
                replies.append(kres.reply)
                if not kres.ok:
                    return HIDResult(False, f"w:{text}", " | ".join(replies), round(total_ms, 1), kres.outcome_unknown)
        return HIDResult(True, f"w:{text}", " | ".join(replies), round(total_ms, 1))

    def key(self, combo: str) -> HIDResult:
        norm = combo.strip().lower()
        if norm not in KEY_MAP:
            return HIDResult(False, f"key {combo}", f"[ERR] unknown key combo: {combo}", 0.0)
        mod, kc = KEY_MAP[norm]
        return self.send_cmd(f"key {mod:02x} {kc:02x}")

    def clear(self) -> HIDResult:
        r1 = self.key("cmd+a")
        if not r1.ok:
            return HIDResult(False, "clear", r1.reply, r1.rtt_ms, r1.outcome_unknown)
        r2 = self.key("backspace")
        return HIDResult(r2.ok, "clear", f"{r1.reply} | {r2.reply}", round(r1.rtt_ms + r2.rtt_ms, 1), r2.outcome_unknown)

    def home(self) -> HIDResult:
        return self.send_cmd("home")

    def back(self) -> HIDResult:
        return self.send_cmd("back")

    def _disconnect(self) -> None:
        if self.ser is not None:
            try:
                self.ser.close()
            except Exception:
                pass
            self.ser = None
        self._tagged = False

    def close(self) -> None:
        # A busy command owns cleanup on exit, even if the bounded drain expires.
        self._closed.set()
        if self._lock.acquire(timeout=1.0):
            try:
                self._disconnect()
            finally:
                self._lock.release()


class MockHID:
    """In-memory mock HID for offline pipeline testing & benchmarking."""

    def __init__(self, ble_connected: bool = True, orient: int = 0) -> None:
        self.history: list[str] = []
        self.ble_connected = ble_connected
        self.orient = orient

    def _ok(self, cmd: str, delay_ms: float = 5.0) -> HIDResult:
        self.history.append(cmd)
        return HIDResult(True, cmd, f"[OK] mock {cmd}", delay_ms)

    def status(self) -> HIDResult:
        conn = 0 if self.ble_connected else -1
        return HIDResult(True, "s", f"[STATUS] conn={conn} enc=1 orient={self.orient} map=429 sent={len(self.history)} fail=0", 1.0)

    def status_info(self) -> dict[str, Any]:
        res = self.status()
        parsed = parse_status_reply(res.reply)
        return {
            "ok": True,
            "port": "mock",
            "rtt_ms": res.rtt_ms,
            "reply": res.reply,
            "ble_connected": parsed.get("conn", -1) >= 0,
            "encrypted": parsed.get("enc", 0) == 1,
            "orient": parsed.get("orient"),
            "map_bytes": parsed.get("map"),
            "sent": parsed.get("sent"),
            "fail": parsed.get("fail"),
        }

    def set_orient(self, orient: int) -> HIDResult:
        self.orient = int(orient) % 4
        return self._ok(f"orient {self.orient}")

    def tap(self, x1000: int, y1000: int, hold_ms: int = 45) -> HIDResult:
        return self._ok(f"tap {x1000} {y1000} {hold_ms}")

    def hold(self, x1000: int, y1000: int, hold_ms: int = 800) -> HIDResult:
        return self._ok(f"hold {x1000} {y1000} {hold_ms}")

    def swipe(self, x1: int, y1: int, x2: int, y2: int, ms: int = 260) -> HIDResult:
        return self._ok(f"swipe {x1} {y1} {x2} {y2} {ms}")

    def pinch(self, cx: int, cy: int, r1: int, r2: int, ms: int = 360) -> HIDResult:
        return self._ok(f"pinch {cx} {cy} {r1} {r2} {ms}")

    def rotate(self, cx: int, cy: int, radius: int, degrees: int, ms: int = 600) -> HIDResult:
        return self._ok(f"rotate {cx} {cy} {radius} {degrees} {ms}")

    def type_text(self, text: str) -> HIDResult:
        return self._ok(f"w:{text}")

    def key(self, combo: str) -> HIDResult:
        return self._ok(f"key {combo}")

    def clear(self) -> HIDResult:
        return self._ok("clear")

    def home(self) -> HIDResult:
        return self._ok("home")

    def back(self) -> HIDResult:
        return self._ok("back")

    def close(self) -> None:
        pass
