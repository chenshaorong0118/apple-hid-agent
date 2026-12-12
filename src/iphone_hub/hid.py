from __future__ import annotations

import glob
import re
import threading
import time
from dataclasses import dataclass
from typing import Any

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


class SerialHID:
    """Thread-safe, auto-reconnecting USB CDC client for iHIDCore-Hub ESP32-S3 firmware."""

    def __init__(self, port: str = "", baud: int = 115200, timeout: float = 4.0) -> None:
        self._preferred_port = port
        self._baud = baud
        self._timeout = timeout
        self._lock = threading.RLock()
        self.port = ""
        self.ser: serial.Serial | None = None
        self._connect()

    def _connect(self) -> None:
        resolved = discover_serial_port(self._preferred_port)
        if not resolved:
            raise RuntimeError("No ESP32-S3 serial port found (/dev/serial/by-id/* or /dev/ttyACM*)")
        self.port = resolved
        if self.ser is not None:
            try:
                self.ser.close()
            except Exception:
                pass
            self.ser = None
        self.ser = serial.Serial(resolved, baudrate=self._baud, timeout=self._timeout, write_timeout=self._timeout)
        time.sleep(0.15)
        self.ser.reset_input_buffer()

    def _send_once(self, line: str, wait_prefix: tuple[str, ...]) -> HIDResult:
        assert self.ser is not None
        t0 = time.perf_counter()
        payload = (line.replace("\r", "") + "\n").encode("utf-8")
        if self.ser.write(payload) != len(payload):
            raise OSError("short serial write")
        self.ser.flush()
        reply_lines: list[str] = []
        deadline = time.perf_counter() + (self.ser.timeout or self._timeout)
        while time.perf_counter() < deadline:
            raw = self.ser.readline()
            if not raw:
                continue
            text = raw.decode("utf-8", errors="replace").strip()
            if not text:
                continue
            reply_lines.append(text)
            if any(text.startswith(p) for p in wait_prefix):
                rtt_ms = round((time.perf_counter() - t0) * 1000, 1)
                return HIDResult(not text.startswith("[ERR]"), line, " | ".join(reply_lines), rtt_ms)
        rtt_ms = round((time.perf_counter() - t0) * 1000, 1)
        unknown = line != "s"
        reply_lines.append(
            "[ERR] serial command outcome unknown: reply timed out; not retried"
            if unknown else "[ERR] serial status reply timed out"
        )
        return HIDResult(False, line, " | ".join(reply_lines), rtt_ms, outcome_unknown=unknown)

    def send_cmd(self, line: str, wait_prefix: tuple[str, ...] = ("[OK]", "[ERR]", "[STATUS]")) -> HIDResult:
        # The firmware exposes a plain line protocol without command IDs. Only
        # the status query is safe to repeat after an uncertain serial failure.
        read_only = line == "s"
        attempts = 2 if read_only else 1
        with self._lock:
            for attempt in range(attempts):
                try:
                    if self.ser is None or not self.ser.is_open:
                        self._connect()
                except (OSError, RuntimeError) as exc:
                    result = HIDResult(False, line, f"[ERR] could not open serial connection: {exc}", 0.0)
                else:
                    try:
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
                        # Discard the handle after no acknowledgement so a
                        # later command can open a clean connection.
                        if result.outcome_unknown or (read_only and not result.ok):
                            self.close()
                        return result
                self.close()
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

    def type_text(self, text: str) -> HIDResult:
        # Firmware w:<utf8> uses HID Usage Page 0x10 fast-switch (~10ms/unit).
        # Preserve embedded newlines by splitting and pressing Enter between lines.
        lines = text.split("\n")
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

    def close(self) -> None:
        with self._lock:
            if self.ser is not None:
                try:
                    self.ser.close()
                except Exception:
                    pass
                self.ser = None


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
