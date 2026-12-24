"""Process ownership of the board, including gaps between serial connections."""

from __future__ import annotations

import hashlib
import os
import tempfile
import threading
from pathlib import Path
from typing import TYPE_CHECKING

from .device_links import DeviceLinks
from .hid import MockHID, SerialHID
from .manual_control import ActionGate
from .writer_lease import WriterLease

if TYPE_CHECKING:
    from .controller import HubController
    from .ports import HIDActuator


class DeviceBusy(RuntimeError):
    """A direct process cannot share the daemon's serial port or its control epoch."""


class DeviceLock:
    """OS-owned locks survive a link reset and are released on process exit.

    Linux auto-discovery can select any board, so it takes the inventory lock
    exclusively. Explicit paths share that lock and additionally lock the real
    port. On Windows, reserve the single board for the process. Never unlink a
    live lock file: an opener could otherwise lock a different inode.
    """

    def __init__(self, port: str, root: Path | None = None) -> None:
        self.port = port
        self.root = root or Path(tempfile.gettempdir() if os.name == "nt" else "/tmp")
        self._fds: list[int] = []

    def _lock(self, name: str, *, shared: bool = False) -> None:
        path = self.root / f"apple-hid-agent-{name}.lock"
        fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
        self._fds.append(fd)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)

    def acquire(self) -> None:
        if self._fds:
            return
        try:
            shared = bool(self.port) and os.name != "nt"
            self._lock("inventory", shared=shared)
            if shared:
                port = os.path.realpath(self.port)
                self._lock(hashlib.sha256(os.fsencode(port)).hexdigest())
        except OSError:
            self.close()
            raise DeviceBusy("Cannot exclusively own the device. Check hub serve and port access.") from None

    def close(self) -> None:
        while self._fds:
            os.close(self._fds.pop())


class _SerialFence:
    """Read-only view for SerialHID.bind_inhibit, checked at every serial commit."""

    def __init__(self, gate: ActionGate) -> None:
        self._gate = gate

    def is_set(self) -> bool:
        return self._gate.serial_inhibited()


class DeviceSession:
    """The single lazy constructor and lifetime owner of a hub's HID driver."""

    def __init__(self, hub: HubController, driver: HIDActuator | None) -> None:
        self._hub = hub
        self._lock = threading.Lock()
        self._closed = False
        self._port = hub.cfg.serial_port
        self._baud = hub.cfg.serial_baud
        self._claim = None if hub.mock or driver is not None else DeviceLock(self._port)
        self.driver = driver
        self.links = DeviceLinks(hub)
        self.writers = WriterLease(hub)
        self.gate = ActionGate(hub)
        if isinstance(driver, SerialHID):
            driver.bind_inhibit(_SerialFence(self.gate))

    def _claim_locked(self) -> None:
        if self._closed or self._hub._closed:
            raise RuntimeError("Controller closed")
        if self._claim is not None:
            self._claim.acquire()

    def claim(self) -> None:
        with self._lock:
            self._claim_locked()

    def actuator(self) -> HIDActuator:
        with self._lock:
            self._claim_locked()
            if self.driver is None:
                if self._hub.mock:
                    self.driver = MockHID()
                else:
                    driver = SerialHID(port=self._port, baud=self._baud)
                    driver.bind_inhibit(_SerialFence(self.gate))
                    self.driver = driver
            return self.driver

    def close(self) -> None:
        with self._lock:
            self._closed = True
            try:
                if self.driver is not None:
                    self.driver.close()
                    self.driver = None
            finally:
                if self._claim is not None:
                    self._claim.close()
