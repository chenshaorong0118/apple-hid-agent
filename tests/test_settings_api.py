"""Offline settings storage and HTTP admission, with no physical device."""

import json
import os
import socket
import threading
from http.client import HTTPResponse
from http.server import ThreadingHTTPServer
from unittest.mock import Mock, patch

import pytest
from dotenv import dotenv_values

from iphone_hub.config import Config
from iphone_hub.controller import HubController
from iphone_hub.server import create_server
from iphone_hub.settings_store import SettingsStore


@pytest.fixture(autouse=True)
def restore_environment():
    with patch.dict(os.environ):
        yield


def test_persistence(tmp_path):
    path = tmp_path / ".env"
    path.write_bytes(b"# keep\r\nOTHER=original # comment\r\nexport OPENAI_API_KEY=old # preserve\n"
                     b"OPENAI_API_KEY='obsolete\nvalue'\nLAST=1")
    cfg = Config()
    store = SettingsStore(cfg, path)
    key = "private'key\\with # punctuation"
    data = store.save({"openai_api_key": key, "live_model": "live-1.0_test",
                       "flash_grid_model": "flash", "openai_base_url": "https://example.org/v1"})
    assert not data["restart_required"]
    assert path.read_bytes().startswith(b"# keep\r\nOTHER=original # comment\r\n")
    assert "# preserve" in path.read_text()
    assert path.read_text().count("OPENAI_API_KEY=") == 1
    assert dotenv_values(path)["OPENAI_API_KEY"] == key
    assert dotenv_values(path)["LAST"] == "1"
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
    assert store.save({"airplay_name": "Room A"})["restart_required"]
    assert store.save({"openai_base_url": ""})["restart_required"]
    assert not store.save({"airplay_name": "iPhoneHub"})["restart_required"]


@pytest.mark.parametrize("bad", [
    {}, {"web_api_token": "token"}, {"vision_backend": "other"}, {"serial_port": 3},
    {"airplay_name": "a\rX=1"}, {"openai_api_key": "abc\nX=1"}, {"gemini_api_key": "x\0"},
    {"serial_port": "x\t"}, {"serial_port": "$" + "{OPENAI_API_KEY}"},
    {"live_model": "../model"}, {"flash_grid_model": "a b"},
    *[{"openai_base_url": url} for url in ("file:///etc", "http://", "http://a:bad",
                                           "https://a b", "https://user:pass@host")],
])
def test_invalid(tmp_path, bad):
    path = tmp_path / ".env"
    with pytest.raises(ValueError):
        SettingsStore(Config(), path).save(bad)
    assert not path.exists()


@pytest.fixture
def api(tmp_path, request):
    cfg = Config(runs_dir=tmp_path, web_api_token="local-test")
    hub = HubController(cfg, screen=Mock(), hid=Mock(), mock=True)
    host = getattr(request, "param", "127.0.0.1")
    path = tmp_path / ".env"
    # Exercise wildcard policy without ever opening a listener on the LAN.
    bind = ThreadingHTTPServer.server_bind

    def bind_local(server):
        server.server_address = ("127.0.0.1", 0)
        bind(server)

    with patch.object(ThreadingHTTPServer, "server_bind", autospec=True, side_effect=bind_local), \
            create_server(hub, host, 0, settings_path=path) as server:
        worker = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        worker.start()

        def call(body=None, headers=(), auth=True, media="application/json", remote=False):
            original = server.get_request

            def get_request():
                sock, addr = original()
                return sock, ("192.0.2.1", addr[1]) if remote else addr

            method = "GET" if body is None else "POST"
            lines = [f"{method} /api/settings HTTP/1.1"]
            if not any(k == "Host" for k, _ in headers):
                lines.append(f"Host: 127.0.0.1:{server.server_port}")
            if auth:
                lines.append("Authorization: Bearer local-test")
            lines.extend(f"{k}: {v}" for k, v in headers)
            raw = json.dumps(body).encode() if body is not None else b""
            lines.extend([f"Content-Type: {media}", f"Content-Length: {len(raw)}", "", ""])
            # Send headers and body together. A rejected request can close the
            # connection before a separate body write reaches Windows sockets.
            with patch.object(server, "get_request", get_request), \
                    socket.create_connection(server.server_address, timeout=4) as conn:
                conn.sendall("\r\n".join(lines).encode() + raw)
                with HTTPResponse(conn) as res:
                    res.begin()
                    assert res.headers["Cache-Control"] == "no-store"
                    reply = res.read()
                    assert b"SECRET_SENTINEL" not in reply
                    return res.status, json.loads(reply)

        try:
            yield hub, path, call
        finally:
            server.shutdown()
            worker.join()
            hub.close()


def test_save_and_read(api):
    hub, path, call = api
    assert not call()[1]["openai_key_configured"]
    status, result = call({"gemini_api_key": "SECRET_SENTINEL_G", "openai_api_key": "SECRET_SENTINEL_O",
                           "vision_backend": "live", "serial_port": "/dev/example"})
    assert status == 200 and result["restart_required"]
    assert result["openai_key_configured"] and result["gemini_key_configured"]
    assert "openai_api_key" not in result and "gemini_api_key" not in result
    assert call() == (200, result)
    assert hub.cfg.vision_backend == os.environ["VISION_BACKEND"] == "live"
    assert hub.cfg.openai_api_key == os.environ["OPENAI_API_KEY"] == "SECRET_SENTINEL_O"
    assert hub.cfg.gemini_api_key == dotenv_values(path)["GEMINI_API_KEY"] == "SECRET_SENTINEL_G"
    assert call({"vision_backend": "flash_grid"})[1]["gemini_key_configured"]
    assert call({"airplay_name": "SECRET_SENTINEL_G"})[1]["airplay_name"] == ""


@pytest.mark.parametrize("api", ["0.0.0.0"], indirect=True)
def test_remote_bind(api):
    for body in (None, {"vision_backend": "live"}):
        assert api[2](body)[0] == 403


def test_rejected_requests(api):
    hub, path, call = api
    for body in (None, {"vision_backend": "live"}):
        assert call(body, auth=False)[0] == 401
        assert call(body, remote=True)[0] == 403
        assert call(body, [("Host", "localhost"), ("Host", "localhost")])[0] == 403
        for header in ("Host", "Origin", "Sec-Fetch-Site"):
            assert call(body, [(header, "evil.example")])[0] == 403
    assert call({}, media="text/plain")[0] == 415
    assert call({"vision_backend": "SECRET_SENTINEL"})[0] == 400
    hub.lease.update({"operation": "acquire", "control_epoch": hub.manual.epoch})
    assert call({"vision_backend": "live"})[0] == 409
    assert not path.exists()


def test_failed_replace(api):
    hub, path, call = api
    path.write_text("KEEP=1")
    before = os.getenv("VISION_BACKEND")
    with patch("iphone_hub.settings_store.os.replace", side_effect=OSError("SECRET_SENTINEL")):
        assert call({"vision_backend": "live"})[0] == 503
    assert path.read_text() == "KEEP=1"
    assert hub.cfg.vision_backend == "openai_ocr" and os.getenv("VISION_BACKEND") == before
    assert list(path.parent.iterdir()) == [path]


def test_grid_settings(api):
    hub, path, call = api
    assert not call()[1]["openai_grid_key_configured"]
    url = "http://127.0.0.1:11434/v1"
    status, result = call({"vision_backend": "openai_grid", "openai_grid_base_url": url})
    assert status == 200 and result["openai_grid_base_url"] == url
    assert result["openai_grid_key_configured"] and not result["openai_key_configured"]
    assert call({"openai_grid_base_url": "http://user@localhost/v1"})[0] == 400
    assert call() == (200, result)
    key = "SECRET_SENTINEL_GRID"
    status, result = call({"openai_grid_base_url": "https://vision.invalid/v1", "openai_grid_api_key": key})
    assert status == 200 and result["openai_grid_key_configured"] and not result["openai_key_configured"]
    assert "openai_grid_api_key" not in result and call() == (200, result)
    assert hub.cfg.openai_grid_api_key == dotenv_values(path)["OPENAI_GRID_API_KEY"] == key
    assert call({"airplay_name": "copied-" + key})[1]["airplay_name"] == ""


def test_provider_settings(api):
    hub, path, call = api
    values = {"jev_api_key": "SECRET_SENTINEL_J", "gemini_thinking_level": "low",
              "gemini_fast_model": "flash", "gemini_plan_model": "plan", "gemini_decisions_model": "decision",
              "jev_model": "~typesafe/jev-latest", "openai_grid_model": "vendor/model:free",
              "gemini_base_url": "http://localhost:8123", "jev_base_url": "https://openrouter.ai/api/v1/decisions"}
    status, result = call(values)
    assert status == 200 and result["jev_key_configured"] and "jev_api_key" not in result
    assert result["gemini_thinking_level"] == "LOW"
    assert hub.cfg.jev_api_key == dotenv_values(path)["JEV_API_KEY"] == "SECRET_SENTINEL_J"
    assert call() == (200, result)
    assert call({"airplay_name": "SECRET_SENTINEL_J"})[1]["airplay_name"] == ""
    for backend, provider in zip(("gemini_ocr", "openai_grid", "live", "flash_grid", "openai_ocr"),
                                 ("gemini", "jev", "none", "auto", "openai")):
        status, result = call({"vision_backend": backend, "decisions_provider": provider})
        assert status == 200 and (result["vision_backend"], result["decisions_provider"]) == (backend, provider)
    for bad in ({"gemini_thinking_level": "huge"}, {"decisions_provider": "other"}, {"jev_model": "a b"},
                {"jev_base_url": "file:///tmp"}, {"gemini_base_url": "http://user@host"},
                {"gemini_fast_model": "../path"}, {"openai_grid_model": "a" + "$" + "{KEY}"}):
        assert call(bad)[0] == 400
