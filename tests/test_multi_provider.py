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
from iphone_hub.brain import ACTOR_SYSTEM_PROMPT, VISION_SYSTEM_PROMPT, GeminiOCRBrain
from iphone_hub.config import Config, JEV_URL
from iphone_hub.controller import HubController
from iphone_hub.decisions import (
    JEV_SYSTEM_PROMPT, GeminiDecisionJev, JevOfficialDecisionClient, LunaDecisionJev, make_decisions_client,
)
from iphone_hub.hid import MockHID
from iphone_hub.live_brain import GeminiFlashGridBrain, OpenAIGridBrain, make_vision_brain
from iphone_hub.loop import AgentLoop, LoopConfig
from iphone_hub.loop_decisions import LoopDecisions
from iphone_hub.screen import MockScreen
from iphone_hub.telemetry import RunLogger
from iphone_hub.uitree import UIElement, UITree

TREE = UITree(100, 100, [UIElement(1, "button", "Inbox", (0, 0, 10, 10), 50, 50)])
ROUTER = "https://openrouter.ai/api/v1/decisions"
IMAGE = "data:image/jpeg;base64,YWJj"


def fake_http(client, body):
    http = client.http = Mock()
    http.getresponse.return_value.status = 200
    http.getresponse.return_value.read.return_value = json.dumps(body).encode()
    return http


def request(http):
    method, path, data, headers = http.request.call_args.args
    assert method == "POST" and headers["Content-Type"] == "application/json"
    return path, json.loads(data), headers


@pytest.mark.parametrize("provider,url,path,answer,goal", [
    (GeminiDecisionJev, "", "/v1beta/decisions", "choice", "noul"),
    (GeminiDecisionJev, "http://localhost:8100/gateway/", "/gateway/v1beta/decisions", "selected", "probability"),
    (JevOfficialDecisionClient, JEV_URL, "/v1/systemone", "selected", "noul"),
    (JevOfficialDecisionClient, "https://jev-agent.com/api/v1/systemone", "/api/v1/systemone", "choice", "noul"),
    (JevOfficialDecisionClient, ROUTER, "/api/v1/decisions", "selected", "noul"),
])
def test_wire_contract(provider, url, path, answer, goal):
    client = provider("secret", base_url=url)
    if not url:
        assert client.client.http.host == "generativelanguage.googleapis.com"
    http = fake_http(client.client, {
        "answers": {"goal_reached": {goal: 0.9512},
                    "next_action": {answer: "tap #1", "confidence": 0.8123,
                                    "probabilities": {"back": 0.1, "tap #1": 0.8123}}},
        "usage": {"input_tokens": 43},
    })
    result = client.decide_fast("Read", "Look", ["home"], TREE, b"abc")
    target, payload, headers = request(http)
    assert target == path
    questions = payload["questions"]
    assert questions["goal_reached"]["type"] == "noul"
    action = questions["next_action"]
    assert action["type"] == "choice" and action["instructions"]
    if provider is GeminiDecisionJev:
        assert payload["model"] == "gemini-decision-2" and headers["x-goog-api-key"] == "secret"
        text, image = payload["input"]
        assert image == {"type": "image", "uri": IMAGE, "mime_type": "image/jpeg"}
        assert all(x in text["text"] for x in (JEV_SYSTEM_PROMPT, "Read", "Look", "home", "Inbox"))
        choices = action["criteria"]
    else:
        assert headers["Authorization"] == "Bearer secret" and payload["model"] == "~typesafe/jev-latest"
        state = payload["state"]
        assert state["system"] == JEV_SYSTEM_PROMPT and state["screenshot_data_url"] == IMAGE
        assert (state["goal"], state["plan"], state["history"]) == ("Read", "Look", ["home"])
        choices = state["ui_elements"]
        assert action["options"] == list(choices)
    assert "Inbox" in choices["tap #1"] and "escalate" in choices
    assert result.top_probs == [("tap #1", 0.812), ("back", 0.1)]
    assert (result.goal_prob, result.confidence, result.input_tokens) == (0.951, 0.812, 43)
    assert client.to_action(result).kind == "done"
    assert client.to_action(result, allow_done=False).args == {"id": 1}
    result.confidence = 0.1
    assert client.to_action(result, allow_done=False) is None


@pytest.mark.parametrize("backend,provider,expected", [
    ("openai_ocr", "auto", LunaDecisionJev), ("gemini_ocr", "auto", GeminiDecisionJev),
    ("openai_ocr", "gemini", GeminiDecisionJev), ("gemini_ocr", "openai", LunaDecisionJev),
    ("openai_ocr", "jev", JevOfficialDecisionClient), ("gemini_ocr", "none", type(None)),
])
def test_routing(backend, provider, expected):
    cfg = Config(vision_backend=backend, decisions_provider=provider, openai_api_key="o",
                 gemini_api_key="g", jev_api_key="j", decisions_threshold=0.8)
    with patch("iphone_hub.decisions.OpenAI"):
        client = make_decisions_client(cfg)
        assert isinstance(client, expected)
        if client:
            assert client.confidence_threshold == 0.8
        cfg.decisions_enabled = False
        assert make_decisions_client(cfg) is None
    assert make_decisions_client(Config(decisions_provider=provider)) is None


def test_fallback_and_invalid_config():
    assert isinstance(make_decisions_client(Config(jev_api_key="j")), JevOfficialDecisionClient)
    with pytest.raises(ValueError):
        make_decisions_client(Config(decisions_provider="unknown"))
    with pytest.raises(ValueError):
        GeminiDecisionJev("key", "file:///tmp")
    with pytest.raises(ValueError):
        GeminiFlashGridBrain(Config(gemini_api_key="g", gemini_thinking_level="EXTREME"))
    with pytest.raises(ValueError):
        make_backends(Config(vision_backend="unknown"))


@pytest.mark.parametrize("url,provider,key,expected", [
    (JEV_URL, "auto", "", ""), (ROUTER, "auto", "", "router-key"),
    (ROUTER.replace(".ai", ".ai.invalid"), "auto", "", ""), (JEV_URL, "jev", "", ""),
    (ROUTER, "jev", "", "router-key"), ("https://sub.openrouter.ai", "jev", "", "router-key"),
    ("https://custom.invalid", "jev", "", ""),
    (ROUTER, "jev", "direct-key", "direct-key"),
])
def test_environment(tmp_path, url, provider, key, expected):
    with patch.dict(os.environ, {"JEV_BASE_URL": url, "JEV_API_KEY": key, "DECISIONS_PROVIDER": provider,
                                 "OPENROUTER_API_KEY": "router-key", "GEMINI_THINKING_LEVEL": "low"}, clear=True):
        cfg = Config.load(tmp_path / "empty")
    assert cfg.jev_api_key == expected and cfg.gemini_thinking_level == "LOW"
    assert "router-key" not in repr(cfg) and "direct-key" not in repr(cfg)
    assert cfg.vision_backend == "openai_ocr"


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


@pytest.mark.parametrize("planner", [False, True])
def test_gemini_only(planner):
    cfg = Config(vision_backend="gemini_ocr", gemini_api_key="g", gemini_fast_model="fast", gemini_plan_model="plan")
    brain, client, ocr = make_backends(cfg)
    assert ocr and isinstance(brain, GeminiOCRBrain) and isinstance(client, GeminiDecisionJev)
    parts = [{"thought": True, "text": "DO: home"}, {"text": "THINK: ready\nPLAN: read\nDO: tap #1"}]
    http = fake_http(brain, {"candidates": [{"content": {"parts": parts}}],
                             "usageMetadata": {"promptTokenCount": 11, "candidatesTokenCount": 8}})
    reply = brain.decide("Read", None, [], TREE.listing(), b"abc", planner)
    path, body, headers = request(http)
    assert reply.model == ("plan" if planner else "fast")
    assert path == f"/v1beta/models/{reply.model}:generateContent"
    assert headers["x-goog-api-key"] == "g" and body["systemInstruction"]["parts"][0]["text"] == ACTOR_SYSTEM_PROMPT
    assert "Inbox" in body["contents"][0]["parts"][1]["text"]
    assert (reply.think, reply.plan, reply.actions[0].kind) == ("ready", "read", "tap_id")
    assert (reply.prompt_tokens, reply.completion_tokens) == (11, 8)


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
        assert reply.model == args["model"] == (model or cfg.fast_model)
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
    with patch("iphone_hub.live_brain.OpenAI") as sdk, patch("iphone_hub.backends.make_decisions_client") as decisions, \
            patch("iphone_hub.live_brain.GeminiFlashGridBrain") as flash, patch("iphone_hub.live_brain.GeminiLiveBrain") as live:
        create = sdk.return_value.chat.completions.create
        create.side_effect = respond
        brain, jev, ocr = make_backends(cfg)
        assert isinstance(brain, OpenAIGridBrain) and jev is None and not ocr
        loop = AgentLoop(screen, hid, brain, None, RunLogger(tmp_path),
                         LoopConfig(max_steps=1, use_ocr=ocr, fast_settle=True), stop_event=stop)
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
        for other in (decisions, flash, live):
            other.assert_not_called()
    if case in {"left", "right"}:
        command, = hid.history
        kind, x, y, _ = command.split()
        assert kind == "tap"
        assert int(x) == pytest.approx(250 if case == "left" else 750, abs=10)
        assert int(y) == pytest.approx(500, abs=10)
    else:
        assert hid.history == []


@pytest.mark.parametrize("backend", ["live", "flash_grid", "openai_grid", "gemini_ocr", "openai_ocr"])
def test_cli_routing(backend, tmp_path):
    cfg = Config(vision_backend=backend, openai_api_key="o", gemini_api_key="g", jev_api_key="j", runs_dir=tmp_path)
    args = cli.build_parser().parse_args(["run", "test", "--direct", "--mock"])
    with patch.object(cli, "AgentLoop") as loop, patch.object(cli, "OpenAIBrain") as brain, \
            patch.object(cli, "LunaDecisionJev") as luna, patch.object(cli, "RunLogger"), \
            patch.object(cli, "UITreeBuilder") as tree, patch("iphone_hub.live_brain.OpenAI"):
        loop.return_value.run.return_value = {"status": "done"}
        assert cli.cmd_run(args, cfg) == 0
        kwargs = loop.call_args.kwargs
        ocr = backend.endswith("_ocr")
        assert kwargs["cfg"].use_ocr == tree.called == ocr
        assert kwargs["cfg"].fast_settle != ocr
        assert (kwargs["jev"] is not None) == ocr
        assert brain.called == luna.called == (backend == "openai_ocr")


def test_decision_error_uses_planner():
    loop = LoopDecisions()
    loop.logger = Mock()
    loop.jev = Mock()
    loop.jev.decide_fast.side_effect = TimeoutError()
    assert loop._decide_fast("go", "plan", [], TREE, Mock(), 1) == (None, True)


def test_model_status():
    cfg = Config(vision_backend="gemini_ocr", gemini_api_key="fake-gemini")
    status = model_status(cfg)
    assert status["decisions_model"] == cfg.gemini_decisions_model and status["plan_model"] == cfg.gemini_plan_model
    cfg.vision_backend = "openai_grid"
    cfg.openai_grid_model = "my-grid"
    status = model_status(cfg)
    assert not status["api_configured"] and not status["decisions_enabled"]
    assert status["plan_model"] == "my-grid"
    cfg.jev_api_key = "my-grid"
    assert "my-grid" not in str(model_status(cfg))
