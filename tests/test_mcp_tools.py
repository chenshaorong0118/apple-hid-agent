"""Strict MCP schemas, dispatch, privacy and uncertain device outcomes, entirely offline."""

import asyncio
import base64
import json
import time
from unittest.mock import Mock

import numpy as np
import pytest

pytest.importorskip("mcp")

from mcp import Client

from iphone_hub.config import Config
from iphone_hub.mcp_server import create_mcp
from iphone_hub.mcp_tools import invoke
from iphone_hub.screen import encode_jpeg

IDS = {"frame_id": "a" * 32, "control_epoch": "1" * 32}


def test_sdk_registry_closed_schemas_and_safe_errors():
    async def exercise():
        async with Client(create_mcp(Config())) as client:
            tools = (await client.list_tools()).tools
            assert len(tools) == 17
            schemas = {t.name: t.input_schema for t in tools}
            assert set(schemas) == {
                "phone_screen", "phone_status", "phone_tap", "phone_swipe", "phone_multitouch",
                "phone_type", "phone_home", "phone_call_start", "phone_call_nudge",
                "phone_call_status", "phone_call_hangup", "phone_stop",
                "phone_read_list", "phone_lease", "phone_memory_list", "phone_memory_read", "phone_memory_write",
            }
            for name, schema in schemas.items():
                flag = schema["properties"].get("return_screen")
                if name in {"phone_tap", "phone_swipe", "phone_multitouch", "phone_type", "phone_home"}:
                    assert flag["default"] is False and flag["type"] == "boolean"
                    assert "return_screen" not in schema["required"]
                else:
                    assert flag is None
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
    ("phone_home", {"control_epoch": IDS["control_epoch"], "return_screen": 1}),
    ("phone_swipe", {**IDS, "x1": 0, "x2": 1, "y1": 2, "y2": 3, "return_screen": "true"}),
    ("phone_read_list", {**IDS, "direction": "right"}),
    ("phone_read_list", {**IDS, "max_pages": True}),
    ("phone_read_list", {**IDS, "max_pages": 5}),
    ("phone_read_list", {**IDS, "allow_list": True}),
    ("phone_read_list", {**IDS, "x": 10}),
    ("phone_lease", {"operation": "acquire", "control_epoch": IDS["control_epoch"], "allow_list": 1}),
    ("phone_lease", {"operation": "release", "control_epoch": IDS["control_epoch"]}),
    ("phone_memory_read", {"page": "wechat", "query": "same"}),
    ("phone_memory_read", {"page": "../wechat"}),
    ("phone_memory_write", {"page": "wechat", "revision": "new", "locked": False}),
    ("phone_memory_write", {"page": "wechat", "revision": "new", "lines": [{"text": "x", "locked": True}]}),
    ("phone_memory_write", {"page": "wechat", "revision": "new", "lines": [{"text": "x", "author": "owner"}]}),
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
        result, image = invoke(Config(), daemon, "phone_" + name, {**IDS, **args})
        assert result["ok"] and result["outcome"] == "sent" and not result["outcome_unknown"]
        assert "cmd" not in result and image is None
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


def test_verified_call_release_without_any_tap():
    daemon = Mock()
    daemon.request.return_value = {"ok": True, "hangup": {
        "ok": True, "already_ended": True, "hung_up": True, "outcome": None, "outcome_unknown": False,
    }}
    result, _ = invoke(Config(), daemon, "phone_call_hangup", {})
    assert result["ok"] and result["already_ended"] and result["outcome"] is None
    assert result["goal_verification"] == "verified" and result["observation"] == "ready"
    daemon.request.assert_called_once_with("/api/call/hangup", {})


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


def _page(color, age=0):
    jpg = encode_jpeg(np.full((50, 30, 3), color, dtype=np.uint8))
    return {"width": 30, "height": 50, "generation": "10", "age_ms": 1, "cmd": "private",
            "jpeg_base64": base64.b64encode(jpg).decode(), "captured_ns": time.time_ns() - age * 10**9}


def test_return_screen_is_opt_in_and_observation_failure_cannot_undo_ack():
    endpoint = Mock()
    cfg = Config()
    ids = {"control_epoch": IDS["control_epoch"], "frame_id": "c" * 32}
    screen = {"status": "ready", **_page(80), **ids}
    ack = {"ok": True, "outcome_unknown": False, "action": "tap", "screen": screen}
    endpoint.request.return_value = ack
    args = {**IDS, "x": 30, "y": 40}
    result, image = invoke(cfg, endpoint, "phone_tap", {**args, "return_screen": False})
    assert result["ok"] and result["observation"] == "not_attempted" and image is None
    endpoint.request.assert_called_once_with("/api/kvm/input", {**args, "action": "tap", "hold_ms": 45})
    args["return_screen"] = True
    endpoint.request.side_effect = lambda *_: {**ack, "screen": {**screen, "captured_ns": time.time_ns()}}
    result, image = invoke(cfg, endpoint, "phone_tap", args)
    assert result["ok"] and result["screen"]["frame_id"] == ids["frame_id"]
    assert image == base64.b64decode(screen["jpeg_base64"]) and "private" not in str(result)
    for corrupted in ({"captured_ns": 1}, {"width": 1}, {"jpeg_base64": "bad"}, {"status": "private"},
                      {"frame_id": IDS["frame_id"]}, {"control_epoch": "b" * 32}):
        endpoint.request.side_effect = lambda *_: {**ack, "screen": {**screen, "captured_ns": time.time_ns(), **corrupted}}
        result, image = invoke(cfg, endpoint, "phone_tap", args)
        assert result["ok"] and result["screen"] == {"status": "unavailable"} and image is None
        assert result["outcome"] == "sent" and result["observation"] == "unavailable"
    endpoint.request.side_effect = None
    endpoint.request.return_value = {**ack, "outcome_unknown": True}
    endpoint.request.reset_mock()
    result, image = invoke(cfg, endpoint, "phone_tap", args)
    assert result["outcome_unknown"] and result["screen"]["status"] == "unavailable" and image is None
    endpoint.request.assert_called_once()


def test_multi_image_result_and_expiring_only_the_terminal_ticket(monkeypatch):
    first, second = _page(20, 5), _page(200)
    ticket = {**IDS, "frame_id": "b" * 32, "index": 1, **second}
    result = {"ok": True, "frames": [first, second], "final": ticket,
              "reason": "max_pages", "outcome_unknown": False, "pages": 2, "swipes": 1}
    endpoint = Mock()
    endpoint.request.return_value = result
    monkeypatch.setattr("iphone_hub.mcp_server.MCPDaemon", lambda cfg: endpoint)

    async def check():
        async with Client(create_mcp(Config())) as client:
            reply = await client.call_tool("phone_read_list", {**IDS, "max_pages": 2})
            assert not reply.is_error and len(reply.content) == 3
            assert [i.data for i in reply.content[1:]] == [first["jpeg_base64"], second["jpeg_base64"]]
            assert reply.structured_content["final"]["frame_id"] == ticket["frame_id"]
            assert "private" not in reply.content[0].text and "jpeg_base64" not in reply.content[0].text

    asyncio.run(check())
    result["final"] = {**ticket, "index": 0}
    reply, images = invoke(Config(), endpoint, "phone_read_list", IDS)
    assert not reply["ok"] and reply["final"] is None and len(images) == 2
    result.update(ok=False, outcome_unknown=True, reason="unknown", final=ticket)
    reply, images = invoke(Config(), endpoint, "phone_read_list", IDS)
    assert reply["outcome_unknown"] and reply["final"] is None and len(images) == 2
    result["steps"] = [
        {"action": "swipe", "ok": True, "outcome": "sent", "outcome_unknown": False, "cmd": "private"},
        {"action": "swipe", "ok": False, "outcome": "outcome_unknown", "outcome_unknown": True,
         "error": "private"},
    ]
    reply, images = invoke(Config(), endpoint, "phone_read_list", IDS)
    assert reply["partial"] and reply["outcome_unknown"] and len(images) == 2
    assert [step["outcome"] for step in reply["steps"]] == ["sent", "outcome_unknown"]
    assert "private" not in str(reply) and reply["final"] is None
    result["steps"][1]["outcome"] = "sent"
    reply, images = invoke(Config(), endpoint, "phone_read_list", IDS)
    assert reply["outcome_unknown"] and reply["final"] is None and images is None
    endpoint.request.side_effect = TimeoutError("private")
    endpoint.request.reset_mock()
    reply, images = invoke(Config(), endpoint, "phone_read_list", IDS)
    assert reply["outcome_unknown"] and reply["final"] is None and images is None
    assert "private" not in str(reply)
    endpoint.request.assert_called_once()


def test_memory_api_keeps_errors_and_index_minimal():
    endpoint = Mock()
    endpoint.request.return_value = {"ok": False, "error": "private", "text": "private"}
    assert invoke(Config(), endpoint, "phone_memory_list", {}) == ({"ok": False, "error": "refused"}, None)
    endpoint.request.return_value = {"ok": True, "pages": [{"page": "app", "summary": "layout"}],
                                     "lines": ["private"], "authorization": "private"}
    result, _ = invoke(Config(), endpoint, "phone_memory_list", {})
    assert result == {"ok": True, "pages": [{"page": "app", "summary": "layout"}]}


def test_mcp_only_secrets_not_reflected_through_labels_or_notes():
    cfg = Config(mcp_bearer_token="private-synthetic")
    daemon = Mock()
    requests = [
        ("phone_lease", {"operation": "acquire", "control_epoch": IDS["control_epoch"],
                         "label": cfg.mcp_bearer_token}),
        ("phone_memory_write", {"page": "about-you", "revision": "new",
                                "lines": [{"text": cfg.mcp_bearer_token}]}),
    ]
    for name, args in requests:
        result, _ = invoke(cfg, daemon, name, args)
        assert result["ok"] is False and cfg.mcp_bearer_token not in str(result)
    daemon.request.assert_not_called()
    daemon.request.return_value = {"ok": False, "read_only": True, "error": "private"}
    result, _ = invoke(cfg, daemon, "phone_call_hangup", {})
    assert result == {"ok": False, "hung_up": None, "outcome_unknown": False, "error": "read_only"}
