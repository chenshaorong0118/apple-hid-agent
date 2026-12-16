"""Experimental local Bluetooth LE peripheral. No serial or audio dependency."""

import asyncio
from concurrent.futures import TimeoutError as FutureTimeout
import hashlib
import math
import struct
import sys
import threading
import time

from .hid import HIDResult, KEY_MAP

# Same wire layout as the project's firmware. Two contacts fit a default ATT MTU.
_FINGER = bytes.fromhex(
    "050d 0922 a102 0942 1500 2501 7501 9501 8102 7507 9501 8103 "
    "0951 7508 9501 1500 26ff00 8102 0501 0930 1500 261027 7510 9501 8102 0931 8102 c0"
)
REPORT_MAP = (
    bytes.fromhex("050d 0904 a101 8501")
    + _FINGER * 2
    + bytes.fromhex(
        "050d 0954 1500 2502 7508 9501 8102 c0 "
        "050c 0901 a101 8502 1500 26ff03 1900 2aff03 7510 9501 8100 c0 "
        "0501 0906 a101 8503 0507 19e0 29e7 1500 2501 7501 9508 8102 "
        "7508 9501 8103 7508 9506 1500 26ff00 1900 29ff 8100 c0 "
        "0501 0906 a101 8504 0510 1500 27ffff0000 1900 2affff 7510 9501 8100 c0"
    )
)
SIZES = {1: 13, 2: 2, 3: 8, 4: 2}
# UUID, initial value, input report reference. No boot protocol.
ATTRS = [
    (0x2A4A, b"\x11\x01\x00\x02", 0),
    (0x2A4B, REPORT_MAP, 0),
    (0x2A4C, b"", 0),
    *((0x2A4D, bytes(n), i) for i, n in SIZES.items()),
]


def uuid(n):
    return f"0000{n:04x}-0000-1000-8000-00805f9b34fb"


def fingerprint(identifier):
    return hashlib.sha256(str(identifier).encode()).hexdigest()[:16]


def radio():
    if sys.platform == "darwin":
        from .host_mac import MacRadio as Radio
    elif sys.platform == "win32":
        from .host_windows import WindowsRadio as Radio
    elif sys.platform.startswith("linux"):
        from .host_linux import LinuxRadio as Radio
    else:
        raise RuntimeError("Host HID needs Linux, macOS or Windows")
    return Radio()


def touch(points, orient, down=True):
    frame = bytearray(13)
    for i, (x, y) in enumerate(points):
        if not (0 <= x <= 1000 and 0 <= y <= 1000):
            raise ValueError("Touch outside the screen")
        x, y = ((x, y), (1000 - y, x), (y, 1000 - x), (1000 - x, 1000 - y))[orient]
        struct.pack_into(
            "<BBHH", frame, 6 * i, int(down), i, round(x * 10), round(y * 10)
        )
    frame[-1] = len(points)
    return bytes(frame)


class HostHID:
    """A single radio owner. Discovery never authorizes arbitrary subscribers."""

    def __init__(self, peer, backend=None):
        self.peer = peer.strip().lower()
        self.orient = self.sent = self.fail = 0
        self.lock = threading.RLock()
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self.backend = backend
        try:
            self._wait(self._start(), 15)
        except BaseException:
            self.close()
            raise

    async def _start(self):
        if self.backend is None:
            self.backend = radio()
        await self.backend.start()

    def _wait(self, coroutine, timeout):
        if self.loop.is_closed():
            coroutine.close()
            raise RuntimeError("Bluetooth stopped")
        task = asyncio.run_coroutine_threadsafe(coroutine, self.loop)
        try:
            return task.result(timeout)
        except FutureTimeout:
            task.cancel()
            raise

    def close(self):
        with self.lock:
            if self.loop.is_closed():
                return
            try:
                if self.backend:
                    self._wait(self.backend.close(), 3)
            finally:
                self.loop.call_soon_threadsafe(self.loop.stop)
                self.thread.join(4)
                if not self.thread.is_alive():
                    self.loop.close()

    def status_info(self):
        with self.lock:
            peers = self._wait(self.backend.peers(), 2)
            ready = bool(self.peer and 1 in peers.get(self.peer, ()))
            return dict(
                ok=True,
                port="host",
                ble_connected=ready,
                encrypted=None,
                orient=self.orient,
                sent=self.sent,
                fail=self.fail,
                map_bytes=len(REPORT_MAP),
                candidates=sorted(peers),
                reports=sorted(peers.get(self.peer, ())),
            )

    def status(self):
        st = self.status_info()
        return HIDResult(
            True,
            "s",
            f"[STATUS] conn={0 if st['ble_connected'] else -1} orient={self.orient}",
            0,
        )

    async def _sequence(self, events):
        peers = await self.backend.peers()
        available = peers.get(self.peer, ())
        if (
            not self.peer
            or 1 not in available
            or any(i not in available for i, _, _ in events)
        ):
            return False
        held = set()
        try:
            for i, value, delay in events:
                held.add(i)
                await self.backend.notify(self.peer, i, value)
                if not any(value):
                    held.discard(i)
                self.sent += 1
                if delay:
                    await asyncio.sleep(delay)
        finally:
            # Never replay a possibly delivered command. Only release held inputs.
            for i in held:
                await self.backend.notify(self.peer, i, bytes(SIZES[i]))
        return True

    def _send(self, name, events):
        with self.lock:
            start = time.perf_counter()
            try:
                ok = self._wait(
                    self._sequence(events), 4 + sum(e[2] for e in events) * 2
                )
                unknown = False
            except Exception:
                ok, unknown = False, True
            self.fail += int(not ok)
            detail = (
                "outcome unknown"
                if unknown
                else "check HID_PEER and report subscriptions"
            )
            return HIDResult(
                ok,
                name,
                "[OK]" if ok else "[ERR] " + detail,
                (time.perf_counter() - start) * 1000,
                unknown,
            )

    def set_orient(self, orient):
        with self.lock:
            self.orient = int(orient) % 4
            return HIDResult(True, "orient", "[OK]", 0)

    def _gesture(self, name, start, end, ms):
        if not 0 <= ms <= 30000:
            return HIDResult(False, name, "Invalid duration", 0)
        with self.lock:
            count = max(1, math.ceil(ms / 16)) if start != end else 0
            events = []
            for k in range(count + 1):
                a = k / max(count, 1)
                points = [
                    (x + (u - x) * a, y + (v - y) * a)
                    for (x, y), (u, v) in zip(start, end)
                ]
                delay = ms / 1000 / max(count, 1) if k < count or not count else 0.012
                events.append((1, touch(points, self.orient), delay))
            events.extend(
                [(1, touch(end, self.orient, False), 0.012), (1, bytes(13), 0)]
            )
            return self._send(name, events)

    def tap(self, x1000, y1000, hold_ms=45):
        return self._gesture("tap", [(x1000, y1000)], [(x1000, y1000)], hold_ms)

    def hold(self, x1000, y1000, ms=800):
        return self.tap(x1000, y1000, ms)

    def swipe(self, x1, y1, x2, y2, ms=260):
        return self._gesture("swipe", [(x1, y1)], [(x2, y2)], ms)

    def pinch(self, cx, cy, r1, r2, ms=360):
        return self._gesture(
            "pinch", [(cx - r1, cy), (cx + r1, cy)], [(cx - r2, cy), (cx + r2, cy)], ms
        )

    def type_text(self, text):
        from .manual_control import valid_text

        if not valid_text(text):
            return HIDResult(False, "type", "Invalid text", 0)
        raw = text.encode("utf-16-le")
        return self._send(
            "type",
            [
                (4, v, 0.016)
                for j in range(0, len(raw), 2)
                for v in (raw[j : j + 2], bytes(2))
            ],
        )

    def key(self, combo):
        combo = combo.strip().lower()
        if combo not in KEY_MAP:
            return HIDResult(False, "key", "Unknown shortcut", 0)
        mod, k = KEY_MAP[combo]
        return self._send(
            "key", [(3, bytes([mod, 0, k]) + bytes(5), 0.03), (3, bytes(8), 0)]
        )

    def clear(self):
        return self._send(
            "clear",
            [
                (3, v, 0.035)
                for v in (
                    bytes([8, 0, 4]) + bytes(5),
                    bytes(8),
                    bytes([0, 0, 42]) + bytes(5),
                    bytes(8),
                )
            ],
        )

    def home(self):
        return self._send("home", [(2, b"\x40\x00", 0.04), (2, bytes(2), 0)])

    def back(self):
        return self.swipe(0, 500, 750, 500)
