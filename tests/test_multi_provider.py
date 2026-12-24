"""Offline wire contracts and provider selection. No external requests or hardware."""

import base64
import json
import os
import threading
from unittest.mock import Mock, patch

import cv2
import numpy as np
import pytest

from iphone_hub import cli
from iphone_hub.backends import make_backends, model_status
from iphone_hub.brain import VISION_SYSTEM_PROMPT
from iphone_hub.config import Config
from iphone_hub.controller import HubController
from iphone_hub.hid import MockHID
from iphone_hub.live_brain import GeminiFlashGridBrain, OpenAIGridBrain, make_vision_brain
from iphone_hub.loop import AgentLoop, LoopConfig
from iphone_hub.screen import MockScreen
from iphone_hub.telemetry import RunLogger


def fake_http(client, body):
    http = client.http = Mock()
    http.getresponse.return_value.status = 200
    http.getresponse.return_value.read.return_value = json.dumps(body).encode()
    return http


def request(http):
    method, path, data, headers = http.request.call_args.args
    assert method == "POST" and headers["Content-Type"] == "application/json"
    return path, json.loads(data), headers


@pytest.mark.parametrize("model,override,expected", [
    ("gemini-3.1-flash-lite", "", "MINIMAL"), ("gemini-3.8-flash", "", None),
    ("gemini-3.8-flash", "LOW", "LOW"), ("gemini-3.1-flash-lite", "HIGH", "HIGH"),
])
def test_flash(model, override, expected):
    brain = GeminiFlashGridBrain(Config(gemini_api_key="g", gemini_base_url="http://localhost:9123/x/",
                                        flash_grid_model=model, gemini_thinking_level=override))
    assert (brain.http.host, brain.http.port) == ("localhost", 9123)
    call = {"functionCall": {"name": "propose", "args": {"action": "home"}}}
    http = fake_http(brain, {"candidates": [{"content": {"parts": [call]}}]})
    reply = brain.decide(goal="go", history=[], jpeg_bytes=MockScreen().live_jpeg().raw)
    path, body, headers = request(http)
    assert path == f"/x/v1beta/models/{model}:generateContent" and headers["x-goog-api-key"] == "g"
    assert reply.sent_jpeg and reply.actions[0].kind == "home"
    if expected:
        assert body["generationConfig"]["thinkingConfig"] == {"thinkingLevel": expected}
    else:
        assert "thinkingConfig" not in body.get("generationConfig", {})


@pytest.mark.parametrize("model", ["", "vendor/vision"])
def test_openai_grid(model):
    cfg = Config(vision_backend="openai_grid", openai_api_key="test", openai_grid_model=model,
                 openai_base_url="https://gateway.invalid/v1")
    with patch("iphone_hub.live_brain.OpenAI") as sdk:
        brain = make_vision_brain(cfg)
        assert isinstance(brain, OpenAIGridBrain)
        assert sdk.call_args.kwargs["base_url"] == cfg.openai_base_url
        assert sdk.call_args.kwargs["api_key"] == cfg.openai_api_key
        create = sdk.return_value.chat.completions.create
        call = Mock()
        call.function.name = "propose"
        call.function.arguments = json.dumps({"action": "tap", "label": "Inbox", "x": 5, "y": 8})
        create.return_value.choices = [Mock()]
        create.return_value.choices[0].message.tool_calls = [call]
        create.return_value.usage = None
        raw = MockScreen().live_jpeg().raw
        reply = brain.decide(goal="read", history=[], jpeg_bytes=raw)
        args = create.call_args.kwargs
        assert reply.model == args["model"] == (model or "gpt-6-luna")
        assert args["tool_choice"] == {"type": "function", "function": {"name": "propose"}}
        assert args["tools"][0]["function"]["parameters"]["type"] == "object"
        assert args["messages"][0]["content"] == VISION_SYSTEM_PROMPT
        image = args["messages"][1]["content"][1]["image_url"]["url"]
        assert "detail" not in args["messages"][1]["content"][1]["image_url"]
        assert base64.b64decode(image.split(",")[1]) == reply.sent_jpeg != raw
        assert brain.grid_ms > 0 and reply.actions[0].kind == "tap"
        call.function.arguments = '{"action":"tap","x":1001,"y":2,"label":"bad"}'
        with pytest.raises(ValueError, match="coordinate"):
            brain.decide(goal="read", history=[], jpeg_bytes=raw)


def test_grid_endpoint_isolated_from_voice(tmp_path):
    env = {"OPENAI_BASE_URL": "https://voice.invalid/v1", "OPENAI_API_KEY": "voice-key",
           "OPENAI_GRID_BASE_URL": "https://vision.invalid/v1", "OPENAI_GRID_API_KEY": "grid-secret"}
    with patch.dict(os.environ, env, clear=True):
        cfg = Config.load(tmp_path / "empty")
    cfg.runs_dir = tmp_path
    cfg.audio_mode = "bluetooth"
    assert "grid-secret" not in repr(cfg)
    with patch("iphone_hub.live_brain.OpenAI") as sdk, patch("iphone_hub.controller.VoiceCallSession") as session:
        OpenAIGridBrain(cfg).close()
        assert sdk.call_args.kwargs["base_url"] == env["OPENAI_GRID_BASE_URL"]
        assert sdk.call_args.kwargs["api_key"] == env["OPENAI_GRID_API_KEY"]
        hub = HubController(cfg, screen=MockScreen(), hid=MockHID(), mock=True)
        try:
            assert hub.start_call(brief="test", audio_mode="bluetooth", auto_dial=False)["ok"]
            voice = session.call_args.args[0]
            assert (voice.base_url, voice.api_key) == (env["OPENAI_BASE_URL"], env["OPENAI_API_KEY"])
        finally:
            hub.close()


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "[::1]"])
@pytest.mark.parametrize("explicit", [True, False])
def test_grid_loopback_never_inherits_main_key(host, explicit):
    url = f"http://{host}:11434/v1"
    cfg = Config(vision_backend="openai_grid", openai_api_key="main",
                 openai_grid_base_url=url if explicit else "", openai_base_url="" if explicit else url)
    with patch("iphone_hub.live_brain.OpenAI") as sdk:
        for cfg.openai_grid_api_key in ("", "dedicated"):
            assert model_status(cfg)["api_configured"]
            OpenAIGridBrain(cfg).close()
            assert sdk.call_args.kwargs["api_key"] == (cfg.openai_grid_api_key or "local-no-key")
            assert sdk.call_args.kwargs["base_url"] == url


@pytest.mark.parametrize("url", ["https://localhost.invalid/v1", "http://api.openai.com", "https://api.openai.com:8443"])
def test_grid_custom_origin_requires_dedicated_key(url):
    cfg = Config(openai_api_key="main", openai_grid_base_url=url)
    with patch("iphone_hub.live_brain.OpenAI") as sdk:
        assert not cfg.openai_grid_key_configured
        with pytest.raises(RuntimeError, match="OPENAI_GRID_API_KEY is required for a custom OPENAI_GRID_BASE_URL"):
            OpenAIGridBrain(cfg)
        sdk.assert_not_called()
        cfg.openai_grid_api_key = "dedicated"
        assert cfg.openai_grid_key_configured
        OpenAIGridBrain(cfg).close()
        assert sdk.call_args.kwargs["api_key"] == "dedicated"


@pytest.mark.parametrize("base,grid", [("", ""), ("", "HTTPS://API.OPENAI.COM:443/other"),
                                       ("http://custom.invalid/v1", "http://CUSTOM.invalid:80/grid")])
def test_grid_same_origin(base, grid):
    cfg = Config(openai_base_url=base, openai_grid_base_url=grid)
    with patch("iphone_hub.live_brain.OpenAI") as sdk:
        assert not cfg.openai_grid_key_configured
        with pytest.raises(RuntimeError, match="OPENAI_GRID_API_KEY or OPENAI_API_KEY"):
            OpenAIGridBrain(cfg)
        cfg.openai_api_key = "main"
        assert cfg.openai_grid_key_configured
        OpenAIGridBrain(cfg).close()
        assert sdk.call_args.kwargs["api_key"] == "main"
        cfg.openai_grid_base_url = "file://localhost/v1"
        with pytest.raises(ValueError, match="endpoint"):
            OpenAIGridBrain(cfg)
        sdk.assert_called_once()


@pytest.mark.parametrize("case", ["left", "right", "malformed", "timeout", "transport", "changed", "stop"])
def test_grid_loop(tmp_path, case):
    screen, hid, stop = MockScreen(), MockHID(), threading.Event()
    screen._full = np.full((480, 320, 3), 60, np.uint8)
    red, blue = (0, 0, 255), (255, 0, 0)
    screen._full[180:300, 32:128] = blue if case == "right" else red
    screen._full[180:300, 192:288] = red if case == "right" else blue

    def respond(**request):
        if case == "timeout":
            raise TimeoutError
        if case == "transport":
            raise ConnectionError
        # Locate the red button using only the actual gridded request JPEG.
        image = request["messages"][1]["content"][1]["image_url"]
        assert set(image) == {"url"}
        data = base64.b64decode(image["url"].split(",")[1])
        frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        mask = cv2.inRange(frame, (0, 0, 160), (90, 90, 255))
        y, x = np.nonzero(mask)
        proposal = {"action": "tap", "label": "red", "x": round(x.mean()*1000/frame.shape[1]),
                    "y": round(y.mean()*1000/frame.shape[0])}
        if case == "changed":
            screen._full[:] = 220
        if case == "stop":
            stop.set()
        call = Mock()
        call.function.name = "propose"
        call.function.arguments = "{" if case == "malformed" else json.dumps(proposal)
        choice = Mock()
        choice.message.tool_calls = [call]
        return Mock(choices=[choice], usage=None)

    cfg = Config(vision_backend="openai_grid", openai_grid_base_url="http://127.0.0.1:11434/v1")
    with patch("iphone_hub.live_brain.OpenAI") as sdk, \
            patch("iphone_hub.live_brain.GeminiFlashGridBrain") as flash, patch("iphone_hub.live_brain.GeminiLiveBrain") as live:
        create = sdk.return_value.chat.completions.create
        create.side_effect = respond
        brain = make_backends(cfg)
        assert isinstance(brain, OpenAIGridBrain)
        loop = AgentLoop(screen, hid, brain, RunLogger(tmp_path),
                         LoopConfig(max_steps=1, fast_settle=True), stop_event=stop)
        error = {"malformed": json.JSONDecodeError, "timeout": TimeoutError, "transport": ConnectionError}.get(case)
        if error:
            with pytest.raises(error):
                loop.run("tap red")
        else:
            result = loop.run("tap red")
            if case in {"changed", "stop"}:
                assert result["status"] == ("cancelled" if case == "stop" else "interrupted")
        sdk.assert_called_once()
        create.assert_called_once()
        for other in (flash, live):
            other.assert_not_called()
    if case in {"left", "right"}:
        command, = hid.history
        kind, x, y, _ = command.split()
        assert kind == "tap"
        assert int(x) == pytest.approx(250 if case == "left" else 750, abs=10)
        assert int(y) == pytest.approx(500, abs=10)
    else:
        assert hid.history == []


@pytest.mark.parametrize("backend,expected", [("live", "GeminiLiveBrain"),
                                               ("flash_grid", "GeminiFlashGridBrain"),
                                               ("openai_grid", "OpenAIGridBrain")])
def test_cli_routing(backend, expected, tmp_path):
    from iphone_hub.loop import AgentLoop

    cfg = Config(vision_backend=backend, openai_api_key="o", gemini_api_key="g", runs_dir=tmp_path)
    args = cli.build_parser().parse_args(["run", "test", "--direct", "--mock"])
    with patch.object(AgentLoop, "run", autospec=True, return_value={"status": "done"}) as run, \
            patch("iphone_hub.live_brain.OpenAI"), patch.object(cli, "RunLogger"):
        assert cli.cmd_run(args, cfg) == 0
        worker, _ = run.call_args.args
        assert type(worker.brain).__name__ == expected
        assert worker.cfg.fast_settle


def test_model_status():
    cfg = Config(vision_backend="flash_grid", gemini_api_key="fake-gemini")
    assert model_status(cfg)["vision_model"] == cfg.flash_grid_model
    cfg.vision_backend = "openai_grid"
    cfg.openai_grid_model = "my-grid"
    status = model_status(cfg)
    assert not status["api_configured"]
    assert status["vision_model"] == "my-grid"
    cfg.openai_grid_api_key = "my-grid"
    assert "my-grid" not in str(model_status(cfg))


@pytest.mark.parametrize("port,allowed", [(None, False), ("/dev/ttyACM0", False), ("/dev/ttyACM0", True)])
def test_doctor_checks(monkeypatch, port, allowed):
    from iphone_hub import cmd_diagnostics

    monkeypatch.setenv("UXPLAY_BIN", "/opt/uxplay")
    monkeypatch.setattr(cli, "_cmd_exists", lambda cmd: cmd)
    monkeypatch.setattr(cli, "discover_serial_port", lambda _: port)
    monkeypatch.setattr(cli, "collect_audio_status", lambda: {"bt_audio_ready": False})
    probe = Mock(side_effect=lambda cmd: (int(cmd[-1] == "jpegenc"), ""))
    monkeypatch.setattr(cli, "_run_quick", probe)
    monkeypatch.setattr(cmd_diagnostics, "find_spec", lambda name: None)
    with patch.object(os, "access", return_value=allowed) as access:
        data = cli.collect_doctor(Config(vision_backend="live", gemini_api_key="secret"))
    checks = {item["id"]: item for item in data["checks"]}
    assert {item["status"] for item in checks.values()} == {"pass", "fail", "warn", "skip"}
    assert all(item["next_step"] for item in checks.values() if item["status"] in ("fail", "warn"))
    assert checks["uxplay"]["detail"] == "/opt/uxplay"
    assert checks["vision_key"]["status"] == "pass" and "secret" not in str(checks)
    assert "ocr" not in checks and "decisions_key" not in checks
    for name in ("videoconvert", "jpegenc", "multifilesink", "avdec_h264"):
        probe.assert_any_call(["gst-inspect-1.0", name])
        assert checks["gst_" + name]["status"] == ("fail" if name == "jpegenc" else "pass")
    if port:
        access.assert_any_call(port, os.R_OK | os.W_OK)
        assert checks["serial_rw"]["status"] == ("pass" if allowed else "fail")
    else:
        assert checks["serial_rw"]["status"] == "skip"


@pytest.mark.parametrize("airplay,ble,hfp,call", [
    ("no_frame", "no_board", "unavailable", "idle"),
    ("stale", "disconnected", "idle", "idle"),
    ("connected", "connected", "ringing_or_armed", "armed"),
    ("connected", "connected", "active", "live"),
])
def test_connection_states(tmp_path, airplay, ble, hfp, call):
    hub = HubController(Config(runs_dir=tmp_path, audio_mode="bluetooth"), screen=MockScreen(), hid=MockHID(), mock=True)
    try:
        screen = {"has_frame": airplay == "connected", "airplay_connected": airplay != "no_frame",
                  "frame_state": "stale" if airplay == "stale" else "live"}
        board = {"ok": ble != "no_board", "ble_connected": ble == "connected"}
        audio = {"bt_audio_ready": hfp != "unavailable", "call": {"state": call}}
        with patch("iphone_hub.controller.screen_status", return_value=screen), \
                patch.object(hub.manual, "hid_status", return_value=board), \
                patch.object(hub, "get_audio_status", return_value=audio):
            status = hub.get_status()
        assert status["connection_states"] == {"airplay": airplay, "ble": ble, "hfp": hfp}
        assert status["ready"] == (ble == "connected" and airplay == "connected")
    finally:
        hub.close()


def test_distribution_version_and_removed_helper():
    import tomllib
    from pathlib import Path

    from iphone_hub import __version__, bt_audio

    project = Path(__file__).resolve().parents[1] / "pyproject.toml"
    assert __version__ == tomllib.loads(project.read_text(encoding="utf8"))["project"]["version"]
    assert not hasattr(bt_audio, "trust_and_activate_hfp")
