"""Exercise the actual SDK on isolated, synthetic loopback traffic only."""

import asyncio
import os
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

pytest.importorskip("mcp")

import anyio
import httpx2
from mcp import Client, StdioServerParameters
from mcp.client.streamable_http import streamable_http_client
from starlette.testclient import TestClient

from iphone_hub.config import Config
from iphone_hub.daemon_client import MCPDaemon
from iphone_hub.hid import MockHID
from iphone_hub.mcp_server import create_mcp, http_app
from iphone_hub.mcp_tools import invoke
from iphone_hub.server import HubController, create_server

TOKEN = "synthetic-mcp-token-only-for-tests"
WEB = "synthetic-web-token-only-for-tests"
CMD = ["-m", "iphone_hub.cli", "mcp"]


def _environment(tmp_path, **values):
    (tmp_path / ".env").write_text("# synthetic test environment\n")
    # Windows needs SystemRoot to initialize Winsock in an isolated child.
    system = {"SystemRoot": os.environ["SystemRoot"]} if os.name == "nt" else {}
    return {**system, "PATH": os.environ["PATH"], "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
            "HOME": str(tmp_path), "WEB_API_TOKEN": WEB, **values}


@pytest.fixture
def hub(tmp_path, request):
    cfg = Config(runs_dir=tmp_path, web_api_token=WEB, audio_mode=getattr(request, "param", "off"))
    hid = MockHID()
    ctrl = HubController(cfg, hid=hid, mock=True)
    with create_server(ctrl, port=0) as http:
        cfg.web_port = http.server_port
        worker = threading.Thread(target=http.serve_forever, args=(.02,), daemon=True)
        worker.start()
        try:
            yield cfg, ctrl, hid
        finally:
            http.shutdown()
            worker.join(2)


async def _check_step_a(client):
    async def call(name, **args):
        response = await client.call_tool(name, args)
        assert not response.is_error, response.structured_content
        return response

    def ids(frame):
        return {k: frame[k] for k in ("control_epoch", "frame_id")}

    first = (await call("phone_screen")).structured_content
    action = await call("phone_tap", **ids(first), x=10, y=20, return_screen=True)
    assert action.content[1].mime_type == "image/jpeg"
    fresh = action.structured_content["screen"]
    assert fresh["status"] == "ready" and fresh["frame_id"] != first["frame_id"]
    lease = (await call("phone_lease", operation="acquire", control_epoch=fresh["control_epoch"],
                        allow_list=True)).structured_content
    current = (await call("phone_screen")).structured_content
    batch = await call("phone_read_list", **ids(current), max_pages=2, lease_id=lease["lease_id"])
    assert batch.content[1].mime_type == "image/jpeg"
    assert batch.structured_content["reason"] == "unchanged" and batch.structured_content["swipes"] == 1
    await call("phone_lease", operation="release", control_epoch=lease["control_epoch"], lease_id=lease["lease_id"])
    for name, payload in [
        ("phone_memory_list", {}),
        ("phone_memory_read", {"page": "about-you"}),
        ("phone_memory_write", {"page": "about-you", "revision": "new", "summary": "offline"}),
    ]:
        response = await client.call_tool(name, payload)
        assert response.is_error and response.structured_content == {"ok": False, "error": "disabled"}


def test_stdio_cli_to_mock_daemon_without_model_key(hub, tmp_path):
    cfg, ctrl, hid = hub

    async def check():
        child = StdioServerParameters(command=sys.executable, args=CMD, cwd=tmp_path,
                                      env=_environment(tmp_path, WEB_PORT=str(cfg.web_port)))
        async with Client(child, read_timeout_seconds=20) as client:
            assert len((await client.list_tools()).tools) == 17
            result = await client.call_tool("phone_screen")
            assert result.content[1].mime_type == "image/jpeg"
            ids = {k: result.structured_content[k] for k in ("frame_id", "control_epoch")}
            args = {**ids, "text": "你好🍎"}
            assert not (await client.call_tool("phone_type", args)).is_error
            assert (await client.call_tool("phone_type", args)).is_error  # single-use
            ctrl._screen._full[:] = 0
            assert (await client.call_tool("phone_screen")).is_error
            home = {"control_epoch": ids["control_epoch"]}
            assert not (await client.call_tool("phone_home", home)).is_error
            assert not (await client.call_tool("phone_stop")).is_error
            assert (await client.call_tool("phone_home", home)).is_error
            assert hid.history == ["w:你好🍎", "home"]
            ctrl._screen._full.fill(140)
            # A fresh observation alone cannot restore a stopped MCP client's writes.
            observed = (await client.call_tool("phone_screen")).structured_content
            assert (await client.call_tool("phone_home", {"control_epoch": observed["control_epoch"]})).is_error
            ctrl.manual.rearm(observed["control_epoch"])  # Trusted operator, outside MCP.
            await _check_step_a(client)

    asyncio.run(check())


def test_streamable_http_cli_real_client(hub, tmp_path):
    cfg, _, _ = hub
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}/mcp"
    env = _environment(tmp_path, WEB_PORT=str(cfg.web_port), MCP_PORT=str(port), MCP_BEARER_TOKEN=TOKEN)

    async def check():
        headers = {"Authorization": f"Bearer {TOKEN}", "Origin": f"http://127.0.0.1:{port}"}
        async with httpx2.AsyncClient(headers=headers, trust_env=False) as http:
            async with Client(streamable_http_client(url, http_client=http), read_timeout_seconds=10) as client:
                assert len((await client.list_tools()).tools) == 17
                status = await client.call_tool("phone_status")
                assert status.structured_content["ready"] is True
                assert (await client.call_tool("phone_call_status", {"include_transcript": "true"})).is_error
                await _check_step_a(client)

    with subprocess.Popen([sys.executable, *CMD, "--transport", "streamable-http"], env=env, cwd=tmp_path,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
        try:
            deadline = time.monotonic() + 20
            while True:
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=.2):
                        break
                except OSError:
                    assert child.poll() is None and time.monotonic() < deadline
                    time.sleep(.05)
            asyncio.run(check())
        finally:
            child.terminate()
            out, err = child.communicate(timeout=10)
        assert not out and TOKEN.encode() not in err and WEB.encode() not in err


def test_http_guards_all_methods_and_duplicate_headers():
    cfg = Config(mcp_bearer_token=TOKEN, web_api_token=WEB)
    auth = ("Authorization", "Bearer " + TOKEN)
    base = f"http://127.0.0.1:{cfg.mcp_port}"
    with TestClient(http_app(create_mcp(cfg), cfg), base_url=base) as client:
        for method in ("GET", "POST", "DELETE", "OPTIONS"):
            for headers in ([], [("Cookie", f"hub_session={TOKEN}")], [("Authorization", "Bearer " + WEB)],
                            [auth, auth], [("Authorization", "Basic " + TOKEN)]):
                assert client.request(method, "/mcp", headers=headers).status_code == 401
            for headers in ([("Origin", "null")], [("Origin", base), ("Origin", base)],
                            [("Origin", "http://127.0.0.1:8888")], [("Host", "example.org")],
                            [("Host", "127.0.0.1:1234")], [("Origin", base + ".example.org")]):
                assert client.request(method, "/mcp", headers=[auth, *headers]).status_code == 403
        assert client.post("/mcp?token=" + TOKEN).status_code == 401
        assert client.post("/mcp?token=" + TOKEN, headers=[auth]).status_code == 400
        assert client.post("/mcp", headers=[auth, ("Cookie", "token=other")]).status_code == 400
        assert client.post("/other", headers=[auth]).status_code == 404
        denied = client.post("/mcp")
        assert "no-store" in denied.headers["cache-control"] and denied.headers["www-authenticate"] == "Bearer"


def test_fail_closed_configuration_and_endpoint_allowlist():
    for bad in ("", "too-short", WEB, " " * 32, "fake-provider-secret-only-for-tests"):
        cfg = Config(mcp_bearer_token=bad, web_api_token=WEB, openai_api_key="fake-provider-secret-only-for-tests")
        with pytest.raises(ValueError):
            http_app(create_mcp(cfg), cfg)
    for host in ("other.example", "0.0.0.0", "localhost:1234", "127.0.0.1@other"):
        with pytest.raises(ValueError):
            create_mcp(Config(web_host=host))
    client = MCPDaemon(Config())
    for path, data in (("/api/run", {}), ("/api/hid", {}), ("/api/kvm/input", None),
                       ("/api/kvm/status", {}), ("/api/kvm/memory/owner", {}), ("/api/kvm/lease", None),
                       ("/api/kvm/memory/read?token=x", {}), ("http://example.org", None)):
        with pytest.raises(ValueError):
            client.request(path, data)


def test_no_proxy_redirect_or_post_retry(monkeypatch):
    seen = []

    class Redirect(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            seen.append((self.path, self.headers.get("Authorization")))
            self.send_response(307)
            self.send_header("Location", "/redirected")
            self.end_headers()

        do_GET = do_POST

    with ThreadingHTTPServer(("127.0.0.1", 0), Redirect) as server:
        worker = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
        worker.start()
        try:
            monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
            monkeypatch.setenv("NO_PROXY", "")
            cfg = Config(web_port=server.server_port, mcp_bearer_token=TOKEN, web_api_token=WEB)
            result, _ = invoke(cfg, MCPDaemon(cfg), "phone_stop", {})
            assert result["outcome_unknown"] and seen == [("/api/kvm/stop", "Bearer " + WEB)]
        finally:
            server.shutdown()
            worker.join(2)


def test_guard_rechecks_staleness_after_observation(hub, monkeypatch):
    cfg, ctrl, hid = hub
    client = MCPDaemon(cfg)
    result, _ = invoke(cfg, client, "phone_screen", {})
    ids = {key: result[key] for key in ("frame_id", "control_epoch")}
    status = ctrl._screen.status()
    monkeypatch.setattr(ctrl._screen, "status", lambda: {**status, "frame_age_ms": 3001})
    refused, _ = invoke(cfg, client, "phone_tap", {**ids, "x": 2, "y": 3})
    assert refused["ok"] is False and hid.history == []


@pytest.mark.parametrize("hub", ["bluetooth"], indirect=True)
def test_mock_voice_session_transcript_is_opt_in_before_and_after_stop(hub):
    cfg, ctrl, hid = hub

    async def check():
        async with Client(create_mcp(cfg)) as client:
            started = await client.call_tool("phone_call_start", {"brief": "private goal"})
            assert not started.is_error and ctrl._call.cfg.web_search_enabled is False
            ctrl._call.transcript.extend([
                {"role": "caller", "text": "明天见", "audio": "private"},
                {"role": "ai", "text": "验证码 1234"},
                {"role": "nudge", "text": "private"},
            ])
            for state in ("armed", "ended"):
                status = await client.call_tool("phone_call_status")
                assert status.structured_content["state"] == state
                assert "transcript" not in status.structured_content and "private" not in status.model_dump_json()
                details = await client.call_tool("phone_call_status", {"include_transcript": True})
                assert details.structured_content["transcript"] == [
                    {"role": "caller", "text": "明天见"}, {"role": "ai", "text": "[redacted]"},
                ]
                assert "private" not in details.model_dump_json()
                if state == "armed":
                    stop = await client.call_tool("phone_stop")
                    assert stop.structured_content["voice_stop_requested"]
            assert not hid.history

    asyncio.run(check())


@pytest.mark.parametrize("web_token", ["", WEB])
def test_memory_owner_requires_configured_explicit_web_bearer(web_token, monkeypatch):
    # The owner operation is not on MCPDaemon's allowlist. Browser credentials
    # and query-string tokens must also fail, even on an otherwise trusted host.
    calls = []
    def record(*args, **kwargs):
        calls.append(kwargs)
        return {"ok": True}

    monkeypatch.setattr("iphone_hub.server.DeviceMemory.handle", record)
    ctrl = HubController(Config(web_api_token=web_token), mock=True, hid=MockHID())
    with create_server(ctrl, port=0) as server:
        worker = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
        worker.start()
        path = "/api/kvm/memory/owner"
        auth = {"Authorization": "Bearer " + WEB}

        def request(path, **headers):
            conn = HTTPConnection(*server.server_address, timeout=3)
            try:
                if path == "/":
                    conn.request("GET", path, headers=headers)
                else:
                    conn.request("POST", path, b"{}", {"Content-Type": "application/json", **headers})
                res = conn.getresponse()
                res.read()
                return res.status, res.getheader("Set-Cookie")
            finally:
                conn.close()

        try:
            assert request(path)[0] in (401, 403)
            assert request(path + "?token=" + WEB)[0] == 403
            assert request(path, Host="other.invalid", **auth)[0] == 403
            assert request(path, Origin="https://other.invalid", **auth)[0] == 403
            assert request(path, **{"Sec-Fetch-Site": "cross-site", **auth})[0] == 403
            if web_token:
                cookie = request("/", **auth)[1].split(";")[0]
                assert request(path, Cookie=cookie)[0] == 403
                assert request(path, Cookie=cookie, **auth)[0] == 403
            assert not calls
            assert request(path, **auth)[0] == (200 if web_token else 403)
            assert calls == ([{"owner": True}] if web_token else [])
        finally:
            server.shutdown()
            worker.join(2)
            ctrl.close()


@pytest.mark.parametrize("http", [False, True])
def test_stop_bypasses_saturated_tool_pool(http, monkeypatch):
    cfg = Config(mcp_bearer_token=TOKEN, web_api_token=WEB)
    entered, release = threading.Event(), threading.Event()

    def invoke_fake(cfg, daemon, name, args):
        if name == "phone_status":
            entered.set()
            assert release.wait(5)
        return {"ok": True, "accepted": name}, []

    monkeypatch.setattr("iphone_hub.mcp_server.invoke", invoke_fake)
    server = create_mcp(cfg)

    async def limit_pool():
        anyio.to_thread.current_default_thread_limiter().total_tokens = 1

    async def check():
        await limit_pool()
        async with Client(server) as client:
            slow = asyncio.create_task(client.call_tool("phone_status"))
            try:
                assert await asyncio.to_thread(entered.wait, 2)
                stop = await asyncio.wait_for(client.call_tool("phone_stop"), 1)
                assert stop.structured_content["accepted"] == "phone_stop" and not slow.done()
            finally:
                release.set()
                await slow

    if not http:
        asyncio.run(check())
        return

    with TestClient(http_app(server, cfg), base_url=f"http://127.0.0.1:{cfg.mcp_port}") as client:
        client.portal.call(limit_pool)

        def call(name):
            response = client.post("/mcp", headers={"Authorization": "Bearer " + TOKEN,
                                   "Accept": "application/json, text/event-stream"},
                                   json={"jsonrpc": "2.0", "id": name, "method": "tools/call",
                                         "params": {"name": name, "arguments": {}}})
            return response.json()["result"]["structuredContent"]["accepted"]

        with ThreadPoolExecutor(2) as pool:
            slow = pool.submit(call, "phone_status")
            try:
                assert entered.wait(2)
                assert pool.submit(call, "phone_stop").result(1) == "phone_stop" and not slow.done()
            finally:
                release.set()
                slow.result(2)


@pytest.mark.parametrize("hub", ["bluetooth"], indirect=True)
def test_stateless_mcp_call_grant_is_request_scoped(hub):
    cfg, ctrl, hid = hub
    endpoint = MCPDaemon(cfg)

    def send(name, **args):
        return invoke(cfg, endpoint, "phone_" + name, args)[0]

    started = send("call_start", brief="offline")
    grant = started["call_lease_id"]
    assert len(grant) == 64
    assert not send("call_nudge", text="other")["ok"]
    assert not send("call_hangup", call_lease_id="0" * 64)["outcome_unknown"]
    assert not send("screen")["ok"]
    assert not send("screen", call_lease_id="invalid")["ok"]
    assert not send("stop", call_lease_id=grant)["ok"]  # stop takes no secret
    assert grant not in str(send("call_status")) and grant not in str(send("status"))
    screen = send("screen", call_lease_id=grant)
    ticket = {key: screen[key] for key in ("frame_id", "control_epoch")}
    assert not send("tap", x=9, y=15, **ticket)["ok"]
    assert send("tap", x=9, y=15, call_lease_id=grant, **ticket)["ok"]
    assert not send("screen")["ok"]  # the shared adapter did not retain a grant
    assert send("stop")["stopped"] and hid.history == ["tap 9 15 45"]
    assert not send("call_hangup", call_lease_id=grant)["ok"]
    assert not ctrl.writers.active
