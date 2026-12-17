"""Offline wire contracts and provider selection. No external requests or hardware."""

import base64
import json
import os
from unittest.mock import Mock, patch

import pytest

from iphone_hub import cli
from iphone_hub.backends import make_backends, model_status
from iphone_hub.brain import ACTOR_SYSTEM_PROMPT, VISION_SYSTEM_PROMPT, GeminiOCRBrain
from iphone_hub.config import Config, JEV_URL
from iphone_hub.decisions import (
    JEV_SYSTEM_PROMPT, GeminiDecisionJev, JevOfficialDecisionClient, LunaDecisionJev, make_decisions_client,
)
from iphone_hub.live_brain import GeminiFlashGridBrain, OpenAIGridBrain, make_vision_brain
from iphone_hub.loop_decisions import LoopDecisions
from iphone_hub.screen import MockScreen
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
    (ROUTER.replace(".ai", ".ai.invalid"), "auto", "", ""), (JEV_URL, "jev", "", "router-key"),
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
        assert base64.b64decode(image.split(",")[1]) == reply.sent_jpeg != raw
        assert brain.grid_ms > 0 and reply.actions[0].kind == "tap"
        call.function.arguments = '{"action":"tap","x":1001,"y":2,"label":"bad"}'
        with pytest.raises(ValueError, match="coordinate"):
            brain.decide(goal="read", history=[], jpeg_bytes=raw)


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
