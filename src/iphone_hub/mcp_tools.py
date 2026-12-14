"""Narrow device API. The daemon owns the HID, frame fences, stop epoch and voice session."""

from __future__ import annotations

import re
import time
import unicodedata
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field

from .config import Config
from .daemon_client import MCPDaemon
from .manual_control import (
    GESTURE_MAX_MS, GESTURE_MIN_MS, HOLD_MAX_MS, HOLD_MIN_MS, MAX_TEXT_UNITS, valid_text,
)
from .screen import MAX_FRAME_AGE_S, jpeg_dimensions

Ticket = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
Coord = Annotated[int, Field(ge=0, le=1000)]
Radius = Annotated[int, Field(ge=1, le=500)]
Duration = Annotated[int, Field(ge=GESTURE_MIN_MS, le=GESTURE_MAX_MS)]


class Empty(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)


class Home(Empty):
    control_epoch: Ticket


class Framed(Home):
    frame_id: Ticket


class Tap(Framed):
    x: Coord
    y: Coord
    hold_ms: int = Field(default=45, ge=HOLD_MIN_MS, le=HOLD_MAX_MS)


class Swipe(Framed):
    x1: Coord
    y1: Coord
    x2: Coord
    y2: Coord
    ms: Duration = 260


class Pinch(Framed):
    cx: Coord
    cy: Coord
    r1: Radius
    r2: Radius
    ms: Duration = 360


class TypeText(Framed):
    text: str = Field(min_length=1, max_length=MAX_TEXT_UNITS)


class Start(Empty):
    brief: str = Field(min_length=1, max_length=2048)


class Nudge(Empty):
    text: str = Field(min_length=1, max_length=512)


class CallStatus(Empty):
    include_transcript: bool = False


TOOLS = {
    "phone_screen": (Empty, "Get a live JPEG, frame_id and control_epoch. Reobserve before each gesture or text input."),
    "phone_status": (Empty, "Check screen, BLE and control_epoch only. Does not return call content or input text."),
    "phone_tap": (Tap, "Tap once at normalized coordinates 0..1000."),
    "phone_swipe": (Swipe, "Swipe once via HID 0x0D. Coordinates 0..1000."),
    "phone_multitouch": (Pinch, "HID 0x0D horizontal two-finger pinch only. cx ± r1 and cx ± r2 must be in 0..1000."),
    "phone_type": (TypeText, "Native HID 0x10 Unicode, no clipboard or Enter. Confirm focus first. Max 128 UTF-16 units."),
    "phone_home": (Home, "Send Home (may wake a dark screen). Use control_epoch from phone_status or phone_screen."),
    "phone_call_start": (Start, "Start the existing voice bridge for a manual call. Requires voice API key; no dialing or search."),
    "phone_call_nudge": (Nudge, "Send a private instruction to the running voice session."),
    "phone_call_status": (CallStatus, "Voice session status. Only true includes up to 80 redacted current/last in-memory turns. May still contain private information."),
    "phone_call_hangup": (Empty, "Stop voice and request verified device hangup. Null hung_up is unconfirmed; do not retry blindly."),
    "phone_stop": (Empty, "Emergency stop: invalidate control requests and stop run/voice, without hanging up the device."),
}
_ACTIONS = {"phone_tap": "tap", "phone_swipe": "swipe", "phone_multitouch": "pinch",
            "phone_type": "type", "phone_home": "home"}
_READS = {"phone_screen", "phone_status", "phone_call_status"}


# Omit a whole suspicious utterance, not just one matching substring. This is a
# conservative filter for common secrets/identifiers, not general anonymization.
_SENSITIVE = re.compile(
    r"密码|密碼|口令|密钥|金鑰|验证码|驗證碼|令牌|账号|帳號|手机号|電話|电话|身份证|地址|住址|邮箱|郵箱|银行卡|信用卡"
    r"|password|passcode|passwd|secret|token|api[-_ ]?key|bearer|authorization|cookie|private[-_ ]?key"
    r"|\b(?:pin|otp|cvv|cvc|2fa|code|address|account|phone|email)\b|sk[-_]|@|://|www\.|data:|base64"
    r"|[a-z0-9-]+\.[a-z]{2,}\b|[a-z0-9_-]+\.[a-z0-9_-]+\.[a-z0-9_-]+|[a-z0-9_+/=-]{20,}",
    re.IGNORECASE,
)


def _transcript(items: object, cfg: Config) -> list[dict[str, str]]:
    if not isinstance(items, list):
        return []
    turns = []
    for item in items[-80:]:
        if not isinstance(item, dict) or item.get("role") not in ("ai", "caller"):
            continue
        text = item.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        check = unicodedata.normalize("NFKC", text)
        digits = sum(c.isnumeric() or c in "幺两兩" for c in check)
        secrets = (cfg.web_api_token, cfg.mcp_bearer_token, cfg.openai_api_key)
        if (len(text) > 512 or digits >= 4 or _SENSITIVE.search(check)
                or any(s and s in text for s in secrets) or not text.isprintable()):
            text = "[redacted]"
        turns.append({"role": item["role"], "text": text})
    return turns


def _call_status(data: dict, include: bool, cfg: Config) -> dict:
    call = data["call"]
    state = call.get("state")
    known = ("idle", "connecting", "armed", "live", "ended", "error")
    result = {"ok": True, "state": state if state in known else "unknown",
              "active": call.get("active") if type(call.get("active")) is bool else None}
    if include:
        result["transcript"] = _transcript(call.get("transcript"), cfg)
    return result


def _status(data: dict) -> dict:
    screen = data["screen"]
    age, generation = screen.get("age_ms"), screen.get("generation")
    return {
        "ok": data["ok"] is True,
        "screen": {
            "connected": screen.get("connected") is True, "ready": screen.get("ready") is True,
            "age_ms": age if type(age) is int else None,
            "generation": generation if isinstance(generation, str) and re.fullmatch(r"[0-9]{1,20}", generation) else None,
        },
        "ble_connected": data.get("ble_connected") is True,
        "busy": data.get("busy") is True,
        "ready": data.get("ready") is True,
        "control_epoch": Home(control_epoch=data["control_epoch"]).control_epoch,
    }


def _frame(daemon: MCPDaemon) -> tuple[dict, bytes]:
    start = time.monotonic()
    data = daemon.request("/api/kvm/frame")
    headers, image = data["headers"], data["jpeg"]
    ids = Framed(control_epoch=headers["X-Control-Epoch"], frame_id=headers["X-Frame-Id"])
    age = int(headers["X-Frame-Age-Ms"])
    width, height = int(headers["X-Frame-Width"]), int(headers["X-Frame-Height"])
    generation = headers["X-Frame-Generation"]
    if (not re.fullmatch(r"[0-9]{1,20}", generation) or age < 0
            or age / 1000 + time.monotonic() - start > MAX_FRAME_AGE_S
            or not image.endswith(b"\xff\xd9") or jpeg_dimensions(image) != (width, height)):
        raise ValueError("Invalid or stale frame")
    return {"ok": True, **ids.model_dump(), "age_ms": age, "generation": generation,
            "width": width, "height": height}, image


def _mutate(daemon: MCPDaemon, name: str, args: dict) -> dict:
    if name in _ACTIONS:
        data = daemon.request("/api/kvm/input", {"action": _ACTIONS[name], **args})
        if data.get("ok") is True and (
            data.get("action") != _ACTIONS[name] or data.get("outcome_unknown") is not False
        ):
            raise ValueError("Unconfirmed device action")
    elif name == "phone_stop":
        data = daemon.request("/api/kvm/stop", {})
        if data.get("ok") is True:
            return {"ok": True, "control_epoch": Home(control_epoch=data["control_epoch"]).control_epoch,
                    "run_stop_requested": data.get("run_stop_requested") is True,
                    "voice_stop_requested": data.get("voice_stop_requested") is True,
                    "device_hangup_requested": False}
    elif name == "phone_call_start":
        data = daemon.request("/api/call/start", {**args, "channel": "manual", "auto_dial": False, "web_search": False})
    elif name == "phone_call_nudge":
        data = daemon.request("/api/call/nudge", args)
    elif name == "phone_call_hangup":
        data = daemon.request("/api/call/hangup", {})
        nested = data.get("hangup") or {}
        hung = nested.get("hung_up")
        if type(hung) is not bool or (hung and not (data.get("ok") is True and nested.get("ok") is True)):
            hung = None
        return {"ok": hung is True, "hung_up": hung, "outcome_unknown": hung is None}
    else:
        raise ValueError("Unknown action")
    if data.get("outcome_unknown", False) is not False:
        raise ValueError("Uncertain device response")
    if data.get("ok") is True:
        return {"ok": True}
    if data.get("ok") is False:
        return {"ok": False, "error": "Daemon refused request; check status and prerequisites."}
    raise ValueError("Missing acknowledgement")


def invoke(cfg: Config, daemon: MCPDaemon, name: str, arguments: dict) -> tuple[dict, bytes | None]:
    """Never forward arbitrary upstream fields, errors or validation inputs."""
    try:
        args = TOOLS[name][0].model_validate(arguments)
        if isinstance(args, TypeText) and not valid_text(args.text):
            raise ValueError
        if isinstance(args, Pinch) and max(args.r1, args.r2) > min(args.cx, 1000 - args.cx):
            raise ValueError
        if isinstance(args, (Nudge, Start)):
            text = args.text if isinstance(args, Nudge) else args.brief
            if not text.strip() or "\x00" in text:
                raise ValueError
    except (KeyError, ValueError):
        return {"ok": False, "error": "Invalid tool or arguments."}, None

    try:
        if name == "phone_screen":
            return _frame(daemon)
        if name == "phone_status":
            return _status(daemon.request("/api/kvm/status")), None
        if name == "phone_call_status":
            return _call_status(daemon.request("/api/audio/status"), args.include_transcript, cfg), None
        return _mutate(daemon, name, args.model_dump()), None
    except Exception:
        if name in _READS:
            return {"ok": False, "error": "No valid live data. Check hub serve and daemon authorization."}, None
        result = {"ok": False, "outcome_unknown": True, "error": "Outcome uncertain. Do not replay."}
        if name == "phone_call_hangup":
            result["hung_up"] = None
        return result, None
