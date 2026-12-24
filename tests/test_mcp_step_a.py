"""Step A across the SDK, daemon client and authenticated HTTP hub; synthetic devices only."""

import asyncio
import base64
import json
import os
import tempfile
import threading
from http.client import HTTPConnection
from unittest.mock import Mock

import numpy as np
import pytest

pytest.importorskip("mcp")
from mcp import Client

from iphone_hub.config import Config
from iphone_hub.controller import HubController
from iphone_hub.hid import MockHID
from iphone_hub.mcp_server import create_mcp
from iphone_hub.screen import MockScreen
from iphone_hub.server import create_server


@pytest.fixture
def daemon(monkeypatch):
    screen = MockScreen.__new__(MockScreen)
    screen._full = np.full((100, 60, 3), 45, dtype=np.uint8)
    cfg = Config(web_api_token="synthetic-loopback-test-only")
    hub = HubController(cfg, screen=screen, hid=MockHID(), mock=True)
    hub._get_tree_builder = Mock(side_effect=AssertionError("No OCR in Step A"))
    # A test runner's default temp root can itself be in a checkout (forbidden storage).
    temp_root = None if os.name == "nt" else os.path.realpath("/tmp")
    with tempfile.TemporaryDirectory(dir=temp_root) as data_home, create_server(hub, port=0) as http:
        monkeypatch.setenv("XDG_DATA_HOME", data_home)
        cfg.web_port = http.server_port
        worker = threading.Thread(target=http.serve_forever, args=(.01,), daemon=True)
        worker.start()
        try:
            yield hub
        finally:
            http.shutdown()
            worker.join(2)
            hub.close()
            hub._get_tree_builder.assert_not_called()


def _ids(meta):
    return {key: meta[key] for key in ("frame_id", "control_epoch")}


async def _call(client, name, **kwargs):
    result = await client.call_tool(name, kwargs)
    assert not result.is_error, result.structured_content
    return result.structured_content


def test_ack_image_ticket_and_legacy_reply(daemon):
    async def check():
        async with Client(create_mcp(daemon.cfg)) as client:
            first = await _call(client, "phone_screen")
            reply = await client.call_tool("phone_tap", {**_ids(first), "x": 50, "y": 100, "return_screen": True})
            data = reply.structured_content
            assert data["ok"] and data["screen"]["status"] == "ready"
            assert data["screen"]["frame_id"] != first["frame_id"]
            assert len(reply.content) == 2 and "jpeg_base64" not in reply.content[0].text
            assert base64.b64decode(reply.content[1].data) == daemon._screen.live_jpeg().raw
            # The next command reuses the returned ticket, without a phone_screen call.
            legacy = await _call(client, "phone_type", **_ids(data["screen"]), text="你好🍎", return_screen=False)
            assert legacy["ok"] and legacy["outcome"] == "sent" and not legacy["outcome_unknown"]
            assert "screen" not in legacy and "你好" not in str(legacy)
            assert daemon._hid.history == ["tap 50 100 45", "w:你好🍎"]

    asyncio.run(check())


def test_read_only_requires_both_explicit_grant_and_holder_credential(daemon):
    async def check():
        async with Client(create_mcp(daemon.cfg)) as client:
            status = await _call(client, "phone_status")
            denied = await _call(client, "phone_lease", operation="acquire", control_epoch=status["control_epoch"])
            first = await _call(client, "phone_screen")
            assert (await client.call_tool("phone_read_list", {**_ids(first), "lease_id": denied["lease_id"]})).is_error
            assert daemon._hid.history == []
            release = await _call(client, "phone_lease", operation="release", lease_id=denied["lease_id"],
                                  control_epoch=denied["control_epoch"])
            grant = await _call(client, "phone_lease", operation="acquire", label="查看菜单", allow_list=True,
                                control_epoch=release["control_epoch"])
            current = await _call(client, "phone_screen")
            for extra in ({}, {"lease_id": denied["lease_id"]}):
                assert (await client.call_tool("phone_read_list", {**_ids(current), **extra})).is_error
            assert (await client.call_tool("phone_home", {"control_epoch": grant["control_epoch"]})).is_error
            assert daemon._hid.history == []
            result = await client.call_tool("phone_read_list", {**_ids(current), "lease_id": grant["lease_id"]})
            data = result.structured_content
            assert data["ok"] and data["reason"] == "unchanged"
            assert data["pages"] == data["swipes"] == len(daemon._hid.history) == 1
            assert data["outcome"] == "sent" and data["observation"] == "ready" and not data["partial"]
            assert [step["action"] for step in data["steps"]] == ["swipe"]
            assert len(result.content) == 2 and data["final"]["index"] == 0
            assert data["final"]["frame_id"] != current["frame_id"]
            assert grant["lease_id"] not in result.model_dump_json()
            assert not (await _call(client, "phone_stop"))["device_hangup_requested"]

    asyncio.run(check())


def test_independent_client_can_stop_an_in_flight_batch(daemon):
    entered, finish = threading.Event(), threading.Event()
    swipe = daemon._hid.swipe

    def delayed(*args):
        result = swipe(*args)
        entered.set()
        assert finish.wait(8)
        daemon._screen._full.fill(170)
        return result

    daemon._hid.swipe = delayed
    daemon.hangup_call_on_device = Mock(side_effect=AssertionError("Emergency stop must not hang up"))

    async def check():
        async with Client(create_mcp(daemon.cfg)) as a, Client(create_mcp(daemon.cfg)) as b:
            status = await _call(a, "phone_status")
            grant = await _call(a, "phone_lease", operation="acquire", control_epoch=status["control_epoch"],
                                label="inspection", allow_list=True)
            initial = await _call(a, "phone_screen")
            task = asyncio.create_task(a.call_tool("phone_read_list", {**_ids(initial), "lease_id": grant["lease_id"]}))
            try:
                assert await asyncio.to_thread(entered.wait, 3)
                busy = await asyncio.wait_for(_call(b, "phone_status"), timeout=2)
                assert busy["busy"] and grant["lease_id"] not in json.dumps(busy)
                stopped = await asyncio.wait_for(_call(b, "phone_stop"), timeout=2)
                assert stopped["control_epoch"] != grant["control_epoch"] and not stopped["device_hangup_requested"]
            finally:
                finish.set()
            partial = (await task).structured_content
            assert not partial["ok"] and partial["final"] is None
            assert partial["swipes"] == len(daemon._hid.history) == 1
            assert not (await _call(b, "phone_status")).get("lease")
            daemon.hangup_call_on_device.assert_not_called()

    asyncio.run(check())


@pytest.mark.skipif(os.name == "nt", reason="Device notes require POSIX fcntl and dir_fd")
def test_owner_locks_during_agent_edit(daemon):
    # Separate HTTP owner and SDK clients, synchronized by the owner response,
    # not by a timing assumption about file system or thread scheduling.
    daemon.cfg.memory_enabled = True

    def owner(**payload):
        conn = HTTPConnection("127.0.0.1", daemon.cfg.web_port, timeout=3)
        try:
            headers = {"Content-Type": "application/json", "Authorization": "Bearer " + daemon.cfg.web_api_token}
            conn.request("POST", "/api/kvm/memory/owner", json.dumps(payload), headers)
            res = conn.getresponse()
            assert res.status == 200 and json.loads(res.read())["ok"]
        finally:
            conn.close()

    async def check():
        async with Client(create_mcp(daemon.cfg)) as client:
            await _call(client, "phone_memory_write", page="settings", revision="new",
                        lines=[{"text": "蓝牙在设置首页"}, {"text": "通用在下面"}])
            stale = await _call(client, "phone_memory_read", page="settings")
            row_id = stale["lines"][0]["id"]
            await asyncio.to_thread(owner, page="settings", revision=stale["revision"], mode="update",
                                    lines=[{"id": row_id, "locked": True}])
            locked = await _call(client, "phone_memory_read", page="settings")
            assert locked["revision"] != stale["revision"] and locked["lines"][0]["locked"]
            assert locked["lines"][0]["text"] == stale["lines"][0]["text"]
            rejected = await client.call_tool("phone_memory_write", {
                "page": "settings", "mode": "replace", "lines": [], "revision": stale["revision"],
            })
            assert rejected.is_error and rejected.structured_content["error"] == "conflict"
            assert (await _call(client, "phone_memory_read", page="settings")) == locked
            updated = await _call(client, "phone_memory_write", page="settings", mode="replace", lines=[],
                                  revision=locked["revision"])
            assert updated["preserved_locked_ids"] == [row_id]
            assert (await _call(client, "phone_memory_read", page="settings"))["lines"] == [locked["lines"][0]]

    asyncio.run(check())
