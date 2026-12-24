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

from iphone_hub.writer_lease import as_writer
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
    assert hub.cfg.vision_backend == "flash_grid" and os.getenv("VISION_BACKEND") == before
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
    values = {"gemini_api_key": "SECRET_SENTINEL_G", "gemini_thinking_level": "low",
              "flash_grid_model": "flash", "openai_grid_model": "vendor/model:free",
              "gemini_base_url": "http://localhost:8123"}
    status, result = call(values)
    assert status == 200 and result["gemini_key_configured"] and "gemini_api_key" not in result
    assert result["gemini_thinking_level"] == "LOW"
    assert hub.cfg.gemini_api_key == dotenv_values(path)["GEMINI_API_KEY"] == "SECRET_SENTINEL_G"
    assert call() == (200, result)
    assert call({"airplay_name": "SECRET_SENTINEL_G"})[1]["airplay_name"] == ""
    for backend in ("flash_grid", "live", "openai_grid"):
        status, result = call({"vision_backend": backend})
        assert status == 200 and result["vision_backend"] == backend
    for bad in ({"gemini_thinking_level": "huge"}, {"decisions_provider": "jev"}, {"jev_api_key": "test"},
                {"vision_backend": "openai_ocr"}, {"gemini_base_url": "http://user@host"},
                {"flash_grid_model": "../path"}, {"openai_grid_model": "a" + "$" + "{KEY}"}):
        assert call(bad)[0] == 400


@pytest.mark.parametrize("provider", ["openai_grid", "openai", "gemini"])
def test_change_origin_clears_only_paired_key(tmp_path, provider):
    path = tmp_path / ".env"
    cfg = Config()
    store = SettingsStore(cfg, path)
    keys = {name + "_api_key": name + "-secret" for name in ("openai_grid", "openai", "gemini")}
    url, key = provider + "_base_url", provider + "_api_key"
    store.save({**keys, "openai_grid_base_url": "https://grid.invalid/v1", url: "https://old.invalid/v1"})
    assert store.save({url: "https://OLD.invalid:443/path"})["cleared_keys"] == []
    assert getattr(cfg, key) == keys[key]
    assert store.save({url: "https://new.invalid"})["cleared_keys"] == [key]
    keys[key] = ""
    saved = dotenv_values(path)
    for name, value in keys.items():
        assert getattr(cfg, name) == os.environ[name.upper()] == saved[name.upper()] == value
    if provider == "gemini":
        with patch.dict(os.environ, {"GOOGLE_API_KEY": "alias"}, clear=True):
            assert not Config.load(path).gemini_api_key
    assert store.save({url: "https://other.invalid", key: "replacement"})["cleared_keys"] == []
    assert getattr(cfg, key) == "replacement"
    assert store.save({url: "", key: "  "})["cleared_keys"] == [key]
    assert not getattr(cfg, key)


def test_run_snapshots_before_worker_starts(tmp_path):
    cfg = Config(vision_backend="openai_grid", openai_api_key="before", runs_dir=tmp_path)
    hub = HubController(cfg, mock=True)
    store = SettingsStore(cfg, tmp_path / ".env")
    with patch("iphone_hub.controller.RunLogger"), patch("threading.Thread.start"), \
            patch("iphone_hub.controller.make_backends", return_value=Mock()) as factory, \
            patch("iphone_hub.controller.AgentLoop") as loop:
        loop.return_value.run.return_value = {"status": "done"}
        for expected in ("before", "after"):
            assert hub.start_run("test")["ok"]
            store.save({"openai_api_key": "after", "openai_base_url": "https://new.invalid"})
            hub._job_thread.run()
            run = factory.call_args.args[0]
            assert run is not cfg and run.openai_api_key == expected
            assert run.openai_base_url == ("" if expected == "before" else "https://new.invalid")


def test_voice_call_uses_main_credentials_at_start(tmp_path):
    cfg = Config(audio_mode="bluetooth", openai_api_key="before", openai_base_url="https://old.invalid", runs_dir=tmp_path,
                 openai_grid_api_key="grid", openai_grid_base_url="https://grid.invalid")
    hub = HubController(cfg, mock=True)
    store = SettingsStore(cfg, tmp_path / ".env")
    grant = hub.start_call(brief="test")
    assert grant["ok"]
    first = hub._call.cfg
    store.save({"openai_api_key": "after", "openai_base_url": "https://new.invalid",
                "openai_grid_base_url": "https://other.invalid", "openai_grid_api_key": "other"})
    assert (first.api_key, first.base_url) == ("before", "https://old.invalid")
    with as_writer(grant["writer_token"]):
        assert hub.stop_call()["ok"]
    grant = hub.start_call(brief="test")
    assert grant["ok"]
    second = hub._call.cfg
    assert (second.api_key, second.base_url) == ("after", "https://new.invalid")
    with as_writer(grant["writer_token"]):
        hub.stop_call()

def test_inherited_grid_endpoint_does_not_rebind_private_key(tmp_path):
    cfg = Config(openai_base_url="https://old.invalid", openai_grid_api_key="private-grid")
    store = SettingsStore(cfg, tmp_path / ".env")
    assert store.save({"openai_base_url": "https://OLD.invalid:443/v1"})["cleared_keys"] == []
    assert cfg.openai_grid_api_key == "private-grid"
    assert store.save({"openai_base_url": "https://new.invalid"})["cleared_keys"] == ["openai_grid_api_key"]
    assert cfg.openai_grid_api_key == os.environ["OPENAI_GRID_API_KEY"] == ""


def test_retired_credential_in_old_environment_is_never_published(monkeypatch, tmp_path):
    monkeypatch.setenv("JEV_API_KEY", "old-private-credential")
    store = SettingsStore(Config(airplay_name="Label: old-private-credential"), tmp_path / ".env")
    assert store.read()["airplay_name"] == ""
    assert "old-private-credential" not in str(store.read())
