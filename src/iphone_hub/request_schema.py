"""Strict, bounded request parsing shared by HTTP and the local direct console."""

from __future__ import annotations

import json
import re
from typing import Any


def decode_object(raw: bytes) -> dict[str, Any]:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        if len(pairs) != len(dict(pairs)):
            raise ValueError
        return dict(pairs)

    def invalid_constant(_: str) -> None:
        raise ValueError

    data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid_constant)
    if not isinstance(data, dict):
        raise ValueError
    return data


# Required keys and accepted fields. KVM, HID, memory and settings have dedicated schemas.
_FIELDS = {
    "/api/run": ("goal", {"goal": str, "max_steps": int, "safety_confirm": bool, "use_jev": bool}),
    "/api/stop": ("", {"run_id": str}),
    "/api/audio/bt-pair": ("", {"timeout_s": int}),
    "/api/audio/bt-route": ("", {}),
    "/api/audio/search-test": ("query", {"query": str}),
    "/api/call/start": ("brief", {"brief": str, "target": str, "channel": str, "audio_mode": str,
                                  "voice": str, "web_search": bool, "wait_for_answer": bool,
                                  "ai_speak_first": bool, "auto_dial": bool}),
    "/api/call/stop": ("", {"reason": str, "call_id": str, "hangup_device": bool}),
    "/api/call/hangup": ("", {}),
    "/api/call/open-gate": ("", {}),
    "/api/call/nudge": ("text", {"text": str}),
    "/api/call/dtmf": ("digits", {"digits": str}),
}


def validate_operation(path: str, data: dict[str, Any]) -> None:
    if path not in _FIELDS:
        return
    required, fields = _FIELDS[path]
    for key, value in data.items():
        if key not in fields or type(value) is not fields[key]:
            raise ValueError
        if isinstance(value, str):
            if "\x00" in value or len(value.encode()) > (8192 if key in {"goal", "brief", "text"} else 512):
                raise ValueError
            if key in {"call_id", "run_id", "reason", "voice"} and (not value.strip() or not value.isprintable()):
                raise ValueError
    if required and not data.get(required, "").strip():
        raise ValueError
    if not 1 <= data.get("max_steps", 20) <= 60 or not 1 <= data.get("timeout_s", 180) <= 600:
        raise ValueError
    if data.get("channel", "phone") not in ("phone", "facetime", "wechat", "manual"):
        raise ValueError
    if data.get("audio_mode", "bluetooth") not in ("bluetooth", "local", "usb"):
        raise ValueError
    if "digits" in data and not re.fullmatch(r"[0-9A-Da-d*#,]{1,64}", data["digits"]):
        raise ValueError
