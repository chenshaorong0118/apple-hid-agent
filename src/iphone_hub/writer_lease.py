"""A single writer per device. Public run/call IDs are never capabilities."""

from __future__ import annotations

import secrets
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Iterator

from .action_result import ControlDenied

if TYPE_CHECKING:
    from .controller import HubController


_TTL_S = 120


@dataclass(eq=False)
class Writer:
    scope: str
    epoch: str
    token: str = field(default_factory=lambda: secrets.token_hex(32), repr=False)
    revoked: threading.Event = field(default_factory=threading.Event, repr=False)
    deadline: float = field(default_factory=lambda: time.monotonic() + _TTL_S)
    session: Any = field(default=None, repr=False)
    stopping_thread: threading.Thread | None = field(default=None, repr=False)

    @property
    def stopping(self) -> bool:
        return self.stopping_thread is not None


# Thread-local request/worker context. Never accept an external task label as a Writer.
_principal: ContextVar[str | Writer | None] = ContextVar("device_writer", default=None)
_worker: ContextVar[threading.Event | None] = ContextVar("authorized_run", default=None)


@contextmanager
def as_worker(owner: Writer, stop: threading.Event) -> Iterator[None]:
    # Voice and dial share a Writer. Only the assigned worker may submit a dial task.
    token = _worker.set(stop)
    try:
        with as_writer(owner):
            yield
    finally:
        _worker.reset(token)


@contextmanager
def as_writer(principal: str | Writer | None) -> Iterator[None]:
    reset = _principal.set(principal)
    try:
        yield
    finally:
        _principal.reset(reset)


class WriterLease:
    """All *_locked operations run under the short hub job lock, never the serial lock alone."""

    def __init__(self, hub: HubController) -> None:
        self._hub = hub
        self.active: Writer | None = None

    def _rotate_locked(self) -> None:
        gate = self._hub.manual
        gate._epoch = secrets.token_hex(16)
        gate._retire()

    def release_locked(self, owner: Writer | None, *, interrupt: bool = False) -> None:
        if owner is None or self.active is not owner:
            return
        self.active = None
        owner.revoked.set()
        self._rotate_locked()
        if interrupt:
            hub = self._hub
            if hub._run_owner is owner and hub._stop_event is not None:
                hub._stop_event.set()
            # Signal out of lock. The revocation flag already blocks the next PCM slice.
            if owner.session is not None and owner.session is hub._call:
                threading.Thread(target=hub._request_voice_stop, args=(owner.session, "writer_revoked"),
                                 daemon=True).start()

    def expire_locked(self) -> None:
        owner = self.active
        if owner is None:
            return
        replaced = owner.session is not None and owner.session is not self._hub._call and not owner.stopping
        if replaced or time.monotonic() >= owner.deadline:
            self.release_locked(owner, interrupt=True)

    def owns_locked(self) -> bool:
        self.expire_locked()
        current, owner = _principal.get(), self.active
        if owner is None:
            return current is None
        if owner.epoch != self._hub.manual._epoch or owner.revoked.is_set():
            return False
        if owner.stopping and (current is not owner or owner.stopping_thread is not threading.current_thread()):
            return False
        if isinstance(current, Writer):
            return current is owner
        return (owner.scope != "run" and isinstance(current, str) and current.isascii()
                and secrets.compare_digest(current, owner.token))

    def check_locked(self, *, voice: bool = False) -> Writer | None:
        if not self.owns_locked():
            raise ControlDenied("Writer changed or device reserved. Input not queued.")
        owner = self.active
        if owner is not None:
            if voice and owner.scope != "call":
                raise ControlDenied("Writer does not own audio")
            owner.deadline = time.monotonic() + _TTL_S
        return owner

    def voice_ready(self, owner: Writer) -> bool:
        """Invoked before the next audio block, independently of serial I/O."""
        with self._hub._job_lock:
            self.expire_locked()
            if (self.active is not owner or owner.stopping or owner.revoked.is_set()
                    or owner.session is not self._hub._call or self._hub.manual.inhibited.is_set()):
                return False
            owner.deadline = time.monotonic() + _TTL_S
            return True

    def is_worker_locked(self) -> bool:
        return (self.active is not None and self.active is self._hub._run_owner
                and _worker.get() is not None and _worker.get() is self._hub._stop_event
                and _principal.get() is self.active and self.owns_locked())

    def claim_locked(self, scope: str) -> Writer:
        hub, gate = self._hub, self._hub.manual
        hub.lease.check_locked()
        self.expire_locked()
        if (hub._closed or gate.inhibited.is_set() or gate._needs_observation or self.active is not None
                or _principal.get() is not None or gate._busy() or hub.lease.has_writers_locked()
                or hub._starting_call is not None):
            raise ControlDenied("Controller busy or unavailable. Writer not acquired.")
        self._rotate_locked()
        self.active = Writer(scope, gate._epoch)
        return self.active

    def status_locked(self) -> dict[str, Any] | None:
        self.expire_locked()
        if self.active is None:
            return None
        return {"scope": self.active.scope, "held_by_client": self.owns_locked()}

    def delivery_failed(self, token: str | None) -> None:
        """Retire only the grant associated with an undeliverable response."""
        if not isinstance(token, str) or len(token) != 64 or not token.isascii():
            return
        with self._hub._job_lock:
            owner = self.active
            if owner is not None and secrets.compare_digest(owner.token, token):
                self.release_locked(owner, interrupt=True)

    def update(self, data: dict[str, Any]) -> dict[str, Any]:
        op = data.get("operation")
        if (data.keys() != {"operation", "control_epoch"} or op not in ("acquire", "release", "renew")
                or not isinstance(data["control_epoch"], str)):
            raise ValueError
        with self._hub._job_lock:
            self.expire_locked()
            gate = self._hub.manual
            if data["control_epoch"] != gate._epoch:
                raise ControlDenied("Control epoch changed")
            if op == "acquire":
                owner = self.claim_locked("screen")
                return {"ok": True, "control_epoch": owner.epoch, "writer_token": owner.token, "ttl_s": _TTL_S}
            owner = self.check_locked()
            if owner is None or owner.scope != "screen":
                raise ControlDenied("No screen writer")
            if op == "release":
                self.release_locked(owner)
            return {"ok": True, "control_epoch": gate._epoch, "ttl_s": _TTL_S}
