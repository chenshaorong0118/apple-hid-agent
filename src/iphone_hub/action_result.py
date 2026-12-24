"""A device acknowledgment, a later observation and goal verification are independent."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from .ports import HIDActuator


class ControlDenied(RuntimeError):
    """Only fixed, client-safe error strings, never input, serial replies or exceptions."""

def outcome(action: str, state: str, error: str = "") -> dict[str, Any]:
    return {"action": action, "ok": state == "sent", "outcome": state,
            "outcome_unknown": state == "outcome_unknown",
            "observation": "not_attempted", "goal_verification": "unverified",
            **({"error": error} if error else {})}


def compound(action: str, *steps: dict[str, Any]) -> dict[str, Any]:
    """Preserve a confirmed prefix. A partial operation must never look safe to replay."""
    last = steps[-1]
    partial = not last["ok"] and any(step["ok"] for step in steps[:-1])
    state = "partial" if partial and not last["outcome_unknown"] else last["outcome"]
    return {**outcome(action, state, last.get("error", "")), "steps": list(steps), "partial": partial,
            "rtt_ms": round(sum(step.get("rtt_ms", 0) for step in steps), 1)}


def perform(
    hid: HIDActuator, action: str, args: tuple, *,
    guard: Callable[[], None], on_unknown: Callable[[], None],
) -> dict[str, Any]:
    """Commit one validated command. Never echo driver strings, even from a mock."""
    if action == "clear":
        select = perform(hid, "key", ("cmd+a",), guard=guard, on_unknown=on_unknown)
        if not select["ok"]:
            return compound(action, select)
        try:
            delete = perform(hid, "backspace", (), guard=guard, on_unknown=on_unknown)
        except ControlDenied:
            delete = outcome("backspace", "rejected", "Control stopped after selection")
        return compound(action, select, delete)

    keys = {"enter": "enter", "spotlight": "cmd+space", "backspace": "backspace"}
    guard()  # Admission failure is known to precede the driver's commit point.
    try:
        if action in keys:
            result = hid.key(keys[action])
        elif action in ("orient", "auto_orient"):
            result = hid.set_orient(*args)
        else:
            result = getattr(hid, "type_text" if action == "type" else action)(*args)
        if result.outcome_unknown is False and type(result.ok) is bool:
            reply = (outcome(action, "sent") if result.ok else
                     outcome(action, "rejected", "HID command rejected; observe again"))
            ms = getattr(result, "rtt_ms", None)
            if type(ms) in (int, float) and math.isfinite(ms) and 0 <= ms < 1e9:
                reply["rtt_ms"] = round(ms, 1)
            return reply
    except Exception:
        pass  # Includes transport failures after the device might have acted.
    on_unknown()
    return outcome(action, "outcome_unknown", "Outcome unknown; do not replay. Observe a newer frame")
