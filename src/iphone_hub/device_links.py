"""Track observed link continuity. Three ready flags cannot identify one physical phone."""

from __future__ import annotations

import secrets
from typing import TYPE_CHECKING, Any

from .action_result import ControlDenied
from .hid import parse_status_reply

if TYPE_CHECKING:
    from .controller import HubController


class DeviceLinks:
    """Only the local operator can attest the currently observed combination."""

    def __init__(self, hub: HubController) -> None:
        self._hub = hub
        self._ble: tuple | None = None
        self._screen: str | None = None
        self._static = False
        self._phone: str | None = None
        self._confirmed = False
        self.revision = 0

    def _invalidate_locked(self, *, hfp_only: bool = False, static: bool = False) -> None:
        self._confirmed = False
        self.revision += 1
        hub = self._hub
        gate = hub.manual
        owner = hub.writers.active
        if hfp_only and (owner is None or owner.scope != "call"):
            return
        gate._retire()
        if static and (owner is None or owner.scope != "call"):
            return  # A supported VFR recovery must sign a new observation.
        if owner is not None:
            hub.writers.release_locked(owner, interrupt=True)
        elif not gate.inhibited.is_set():
            gate._epoch = secrets.token_hex(16)
        hub.lease.disable_list_locked()

    def ble(self, data: dict[str, Any]) -> None:
        if data.get("busy") is True:
            return
        value = None
        if data.get("ok") is True and data.get("ble_connected") is True:
            handle = data.get("connection_id")
            if handle is None and isinstance(data.get("reply"), str):
                handle = parse_status_reply(data["reply"]).get("conn")
            # A serial reopen can reuse the previous BLE connection handle.
            value = (data.get("port"), handle, getattr(self._hub.device.driver, "ser", None))
        with self._hub._job_lock:
            if self._ble is not None and value != self._ble:
                self._invalidate_locked()
            self._ble = value

    def same_serial_locked(self) -> bool:
        if self._ble is None:
            return False
        if self._ble[2] is not getattr(self._hub.device.driver, "ser", None):
            self._ble = None
            self._invalidate_locked()
            return False
        return True

    def screen_locked(self, generation: str | None, *, static: bool = False) -> None:
        if self._screen is not None and self._screen != generation:
            self._invalidate_locked(static=generation is not None and (static or self._static))
        self._static = static
        self._screen = generation

    def screen_status(self, data: dict) -> None:
        with self._hub._job_lock:
            self.screen_status_locked(data)

    def screen_status_locked(self, data: dict) -> None:
        state = data.get("frame_state")
        connected = data.get("airplay_connected") is True
        static = connected and state in ("stale", "waiting_new_frame")
        # A dark screen on the same live AirPlay connection permits a deliberate Home wake.
        # Frame admission still rejects black pixels and retires actionable observations.
        valid = connected and (static or state == "black" or data.get("has_frame") is True)
        self.screen_locked(data.get("frame_generation", "0") if valid else None, static=static)

    def hfp(self, data: dict) -> None:
        selected = data.get("selected_address")
        if (not isinstance(selected, str) or not selected or data.get("route_conflict")
                or data.get("hfp_link_ready") is not True or data.get("pipewire_ok", True) is not True):
            selected = None
        with self._hub._job_lock:
            if self._phone is not None and selected != self._phone:
                self._invalidate_locked(hfp_only=True)
            self._phone = selected

    def confirm_locked(self) -> None:
        if (self._screen is None or self._static or self._ble is None or self._phone is None
                or type(self._ble[1]) is not int or self._ble[1] < 0):
            raise ControlDenied("Need live AirPlay, an identified BLE connection and one HFP route")
        self._confirmed = True

    def require_locked(self) -> None:
        if not self._confirmed:
            raise ControlDenied("Device association unconfirmed. Verify the phone locally before dialing or hanging up.")

    def clear_locked(self) -> None:
        self._confirmed = False

    def status_locked(self) -> dict[str, Any]:
        return {"operator_confirmed": self._confirmed, "airplay_generation": self._screen,
                "ble_connection": self._ble[1] if self._ble is not None and type(self._ble[1]) is int else None,
                "hfp_selected": self._phone is not None}
