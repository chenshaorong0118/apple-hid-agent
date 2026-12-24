"""One optional, hub-wide read-only task. The holder may authorize only bounded list scrolling."""

from __future__ import annotations

import re
import secrets
import time
import unicodedata
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Iterator

from .manual_control import ControlDenied

if TYPE_CHECKING:
    from .config import Config
    from .controller import HubController

_TTL_S = 120
_TOKEN = re.compile(r"[0-9a-f]{32}")
_PRIVATE = re.compile(
    r"密码|密碼|验证码|驗證碼|密钥|金鑰|口令|password|passcode|secret|token|api[-_ ]?key|bearer|"
    r"authorization|cookie|sk[-_]|\b(?:otp|cvv|cvc|pin)\b|\d[\d -]{5,}\d|[a-z0-9_+/=-]{20,}",
    re.IGNORECASE,
)


def safe_label(value: object, cfg: Config) -> bool:
    """Task labels are public in status; never accept credentials as display names."""
    if not isinstance(value, str) or not 1 <= len(value) <= 64 or not value.strip() or not value.isprintable():
        return False
    check = unicodedata.normalize("NFKC", value)
    secrets_to_keep = (cfg.web_api_token, cfg.mcp_bearer_token, cfg.openai_api_key)
    return not (_PRIVATE.search(check) or any(key and (key in value or key in check) for key in secrets_to_keep))


def _token(value: object) -> bool:
    return isinstance(value, str) and _TOKEN.fullmatch(value) is not None


class LeaseDenied(ControlDenied):
    """A write was denied on admission, before any device or voice side effect."""


class TaskLease:
    """The daemon's job lock serializes admissions, not I/O. This is not client authentication."""

    def __init__(self, hub: HubController) -> None:
        self._hub = hub
        self._lock = hub._job_lock
        self._writers = 0
        self.revoke_locked()

    def revoke_locked(self) -> None:
        # ManualControl.stop() does the epoch rotation itself, even with no lease.
        self._id: str | None = None
        self._deadline_ns = 0
        self._label = ""
        self._allow_list = False

    def disable_list_locked(self) -> None:
        self._allow_list = False

    def _fence_locked(self) -> None:
        manual = self._hub.manual
        manual._epoch = secrets.token_hex(16)
        manual._retire()

    def _expire_locked(self) -> None:
        if self._id is not None and time.monotonic_ns() >= self._deadline_ns:
            self.revoke_locked()
            self._fence_locked()

    def status_locked(self) -> dict[str, Any] | None:
        self._expire_locked()
        return {"read_only": True, "label": self._label} if self._id is not None else None

    def check_locked(self, *, list_request: bool = False, lease_id: str | None = None) -> None:
        self._expire_locked()
        if self._id is None:
            if lease_id is not None:
                raise ControlDenied("Lease invalid or expired")
            return
        if (list_request and self._allow_list and _token(lease_id)
                and secrets.compare_digest(self._id, lease_id)):
            return
        raise LeaseDenied("Read-only task; action not authorized")

    def has_writers_locked(self) -> bool:
        return self._writers > 0

    @contextmanager
    def mutation(self, *, stopping: bool = False, voice: bool = False) -> Iterator[None]:
        """Block lease acquisition while a non-HID write is in flight, without nesting locks."""
        with self._lock:
            self.check_locked()
            if not stopping:
                owner = self._hub.writers.check_locked(voice=voice)
                if owner is not None and not voice:
                    raise LeaseDenied("An active writer cannot change hub settings, routing or memory")
                if owner is None and (self._writers or self._hub.manual._busy()):
                    raise LeaseDenied("Controller busy. Write not queued.")
            if not stopping and self._hub.manual.inhibited.is_set():
                raise LeaseDenied("Emergency stop latched; operator rearm required")
            self._writers += 1
        try:
            yield
        finally:
            with self._lock:
                self._writers -= 1

    def update(self, payload: dict[str, Any]) -> dict[str, Any]:
        op = payload.get("operation")
        epoch = payload.get("control_epoch")
        if not _token(epoch):
            raise ValueError
        if op == "acquire":
            label = payload.get("label", "Inspection")
            allow_list = payload.get("allow_list", False)
            if (payload.keys() - {"operation", "control_epoch", "label", "allow_list"}
                    or type(allow_list) is not bool or not safe_label(label, self._hub.cfg)):
                raise ValueError
        elif op == "release":
            if payload.keys() != {"operation", "control_epoch", "lease_id"} or not _token(payload["lease_id"]):
                raise ValueError
        else:
            raise ValueError

        with self._lock:
            self._expire_locked()
            manual = self._hub.manual
            if epoch != manual._epoch:
                raise ControlDenied("Control epoch changed; refresh status")
            if op == "release":
                if self._id is None or not secrets.compare_digest(self._id, payload["lease_id"]):
                    raise ControlDenied("Lease invalid or expired")
                # A release may interrupt a list. Do not wait for BLE or settling.
                self.revoke_locked()
                self._fence_locked()
                return {"ok": True, "control_epoch": manual._epoch, "lease": None}

            if (manual.inhibited.is_set() or self._id is not None or self._writers or manual._busy()
                    or self._hub.writers.active is not None):
                raise ControlDenied("Controller busy; lease not acquired")
            # New calls are fenced by mutation() before touching _call. Never
            # rotate an active call's auto-hangup epoch, nor acquire _call_lock
            # inside _job_lock (voice callbacks take them in the opposite order).
            call = self._hub._call
            if call is not None and getattr(call, "state", None) not in ("ended", "error"):
                raise ControlDenied("Voice session busy; lease not acquired")
            self._fence_locked()
            self._id = secrets.token_hex(16)
            self._deadline_ns = time.monotonic_ns() + _TTL_S * 1_000_000_000
            self._label = label.strip()
            self._allow_list = allow_list
            return {"ok": True, "control_epoch": manual._epoch, "lease_id": self._id,
                    "ttl_s": _TTL_S, "allow_list": allow_list, "lease": self.status_locked()}
