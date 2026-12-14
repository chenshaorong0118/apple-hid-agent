"""Strict MCP schemas, dispatch, privacy and uncertain device outcomes, entirely offline."""

import asyncio
import json
from unittest.mock import Mock

import pytest

pytest.importorskip("mcp")

from mcp import Client

from iphone_hub.config import Config
from iphone_hub.mcp_server import create_mcp
from iphone_hub.mcp_tools import invoke

IDS = {"frame_id": "a" * 32, "control_epoch": "1" * 32}


def test_sdk_registry_closed_schemas_and_safe_errors():
    async def exercise():
        async with Client(create_mcp(Config())) as client:
            tools = (await client.list_tools()).tools
            assert len(tools) == 12
            schemas = {t.name: t.input_schema for t in tools}
            assert set(schemas) == {
                "phone_screen", "phone_status", "phone_tap", "phone_swipe", "phone_multitouch",
                "phone_type", "phone_home", "phone_call_start", "phone_call_nudge",
                "phone_call_status", "phone_call_hangup", "phone_stop",
            }
            for schema in schemas.values():
                assert schema["type"] == "object" and schema["additionalProperties"] is False
            opt = schemas["phone_call_status"]["properties"]["include_transcript"]
            assert opt["default"] is False and opt["type"] == "boolean"
            assert set(schemas["phone_call_start"]["properties"]) == {"brief"}
            assert "0x10" in next(t.description for t in tools if t.name == "phone_type")
            invalid = await client.call_tool("phone_type", {**IDS, "text": "private\nvalue"})
            assert invalid.is_error and "private" not in invalid.model_dump_json()
    asyncio.run(exercise())


@pytest.mark.parametrize("name,args", [
    ("phone_type", {**IDS, "text": ""}),
    ("phone_type", {**IDS, "text": "🍎" * 65}),
    ("phone_type", {**IDS, "text": "ok", "enter": True}),
    ("phone_type", {**IDS, "text": "ok\u2028bad"}),
    ("phone_type", {**IDS, "text": "ok\x00bad"}),
    ("phone_type", {**IDS, "text": "ok\ud800bad"}),
    ("phone_tap", {**IDS, "x": True, "y": 5}),
    ("phone_tap", {**IDS, "x": -1, "y": 5}),
    ("phone_tap", {**IDS, "x": 1, "y": 5, "hold_ms": 1001}),
    ("phone_tap", {"x": 1, "y": 5}),
    ("phone_swipe", {**IDS, "x1": 0, "y1": 1001, "x2": 7, "y2": 9}),
    ("phone_multitouch", {**IDS, "cx": 10, "cy": 20, "r1": 11, "r2": 9}),
    ("phone_multitouch", {**IDS, "cx": 500, "cy": 20, "r1": 30, "r2": 90, "ms": 49}),
    ("phone_home", {}),
    ("phone_call_start", {"brief": "x", "target": "Alice"}),
    ("phone_call_start", {"brief": "  "}),
    ("phone_call_nudge", {"text": "a" * 513}),
    ("phone_call_status", {"include_transcript": 1}),
    ("phone_call_status", {"include_transcript": "true"}),
    ("phone_call_status", {"include_transcript": None}),
    ("phone_status", {"include_transcript": True}),
    ("phone_stop", {"path": "/api/run"}),
    ("phone_memory", {}),
])
def test_invalid_arguments_never_reach_daemon(name, args):
    daemon = Mock()
    result, image = invoke(Config(), daemon, name, args)
    assert not result["ok"] and image is None
    daemon.request.assert_not_called()


def test_bounded_dispatch_only_to_guarded_endpoints():
    daemon = Mock()
    for name, args, expected in [
        ("tap", {"x": 0, "y": 1000}, {"action": "tap", "hold_ms": 45}),
        ("swipe", {"x1": 0, "y1": 8, "x2": 5, "y2": 500}, {"action": "swipe", "ms": 260}),
        ("multitouch", {"cx": 100, "cy": 200, "r1": 99, "r2": 100}, {"action": "pinch", "ms": 360}),
        ("type", {"text": "🍎" * 64}, {"action": "type"}),
    ]:
        daemon.request.return_value = {**expected, "ok": True, "outcome_unknown": False, "cmd": "never echo this"}
        assert invoke(Config(), daemon, "phone_" + name, {**IDS, **args}) == ({"ok": True}, None)
        daemon.request.assert_called_with("/api/kvm/input", {**IDS, **args, **expected})
    daemon.request.return_value = {"ok": True, "brief": "never echo this"}
    assert invoke(Config(), daemon, "phone_call_start", {"brief": "voice"}) == ({"ok": True}, None)
    daemon.request.assert_called_with("/api/call/start", {"channel": "manual", "brief": "voice",
                                                        "auto_dial": False, "web_search": False})
    assert invoke(Config(), daemon, "phone_call_nudge", {"text": "test"}) == ({"ok": True}, None)
    daemon.request.assert_called_with("/api/call/nudge", {"text": "test"})


def test_status_and_call_status_rebuild_whitelists_and_require_explicit_opt_in():
    cfg = Config(web_api_token="web-special", mcp_bearer_token="mcp-special", openai_api_key="service-special")
    daemon = Mock()
    sensitive = [
        cfg.openai_api_key, cfg.mcp_bearer_token, cfg.web_api_token, "https://example.org/path", "a@example.com",
        "sk-test", "eyJ.abc.xyz", "PIN: ab", "138 0000 1234", "二三五零六", "Bearer abc", "验证码：五",
        "密码 abc", "data:audio/wav;base64,aGVsbG8=", "x" * 513,
    ]
    metadata = {"summary": "private", "audio": "private", "cmd": "private", "brief": "private",
                "target": "private", "text": "private", "api_key": cfg.openai_api_key}
    turns = [
        {"role": "caller", "text": "你好", "audio": "private"}, {"role": "ai", "text": "明天见"},
        *[{"role": "caller", "text": s} for s in sensitive],
        *[{"role": r, "text": "private"} for r in ("nudge", "search", "dtmf", "unknown")],
        None, {"role": "ai", "text": metadata},
    ]
    daemon.request.return_value = {
        **metadata, "ok": True, "ready": True, "control_epoch": IDS["control_epoch"],
        "screen": {**metadata, "generation": "private", "age_ms": "private"},
        "call": {**metadata, "state": "ended", "active": False, "transcript": turns},
    }
    status, _ = invoke(cfg, daemon, "phone_status", {})
    assert status["ready"] and "transcript" not in status and "private" not in json.dumps(status)
    daemon.request.assert_called_once_with("/api/kvm/status")
    for args in ({}, {"include_transcript": False}):
        assert invoke(cfg, daemon, "phone_call_status", args) == ({"ok": True, "state": "ended", "active": False}, None)
    result, _ = invoke(cfg, daemon, "phone_call_status", {"include_transcript": True})
    daemon.request.assert_called_with("/api/audio/status")
    assert result["transcript"] == [
        {"role": "caller", "text": "你好"}, {"role": "ai", "text": "明天见"},
        *[{"role": "caller", "text": "[redacted]"} for _ in sensitive],
    ]
    assert "private" not in json.dumps(result)


@pytest.mark.parametrize("reply,expected", [
    ({"ok": True}, None),
    ({"ok": True, "hangup": {"ok": False, "hung_up": None, "error": "private"}}, None),
    ({"ok": True, "hangup": {"ok": False, "hung_up": False}}, False),
    ({"ok": True, "hangup": {"ok": True, "hung_up": True}}, True),
    ({"ok": True, "hangup": {"ok": True, "hung_up": "true"}}, None),
])
def test_hangup_reports_device_outcome_not_outer_ack(reply, expected):
    daemon = Mock()
    daemon.request.return_value = reply
    result, _ = invoke(Config(), daemon, "phone_call_hangup", {})
    daemon.request.assert_called_once_with("/api/call/hangup", {})
    assert result == {"ok": expected is True, "hung_up": expected, "outcome_unknown": expected is None}


@pytest.mark.parametrize("uncertain", [
    TimeoutError("private"), {"ok": False, "outcome_unknown": True}, {},
    {"ok": True, "action": "type"}, {"ok": True, "outcome_unknown": False, "action": "home"},
])
def test_ambiguous_input_never_echoed_or_replayed(uncertain):
    daemon = Mock()
    daemon.request.side_effect = [uncertain]
    result, _ = invoke(Config(), daemon, "phone_type", {**IDS, "text": "private"})
    assert not result["ok"] and result["outcome_unknown"] and "private" not in str(result)
    assert daemon.request.call_count == 1
