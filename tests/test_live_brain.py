import json
from unittest.mock import MagicMock
import pytest
from iphone_hub import text_live
from iphone_hub.config import Config
from iphone_hub.live_brain import GeminiLiveBrain, GeminiFlashGridBrain, LiveRetry, actions
from iphone_hub.screen import MockScreen


def test_current_image_and_reset(monkeypatch):
    ws = MagicMock()
    call = {"toolCall": {"functionCalls": [{"name": "propose", "id": "a", "args": {"action": "home"}}]},
            "serverContent": {"turnComplete": True}}
    ws.recv.side_effect = map(json.dumps, [{"setupComplete": {}}, call, call, {"setupComplete": {}}, call])
    connect = MagicMock(return_value=ws)
    monkeypatch.setattr(text_live, "connect", connect)
    brain = GeminiLiveBrain(Config(gemini_api_key="fake"))
    for i in range(3):
        if i == 2:
            brain.close()
        assert brain.decide(goal="任务", history=[], jpeg_bytes=bytes([i])).actions[0].kind == "home"
    brain.close()
    assert connect.call_count == ws.close.call_count == 2
    sent = [json.loads(c.args[0]) for c in ws.send.call_args_list]
    assert sent[0]["setup"]["generationConfig"]["mediaResolution"] == "MEDIA_RESOLUTION_MEDIUM"
    parts = [m["clientContent"]["turns"][0]["parts"] for m in sent if "clientContent" in m]
    assert [p[0]["inlineData"]["data"] for p in parts] == ["AA==", "AQ==", "Ag=="]
    assert all("任务" in p[1]["text"] for p in parts)
    assert "scheduling" not in str(sent) and "realtimeInput" not in str(sent)


def test_timeout_never_falls_back(monkeypatch):
    monkeypatch.setattr(text_live, "connect", MagicMock(side_effect=TimeoutError))
    brain = GeminiLiveBrain(Config(gemini_api_key="fake"))
    with pytest.raises(LiveRetry) as err:
        brain.decide(goal="返回", history=[], jpeg_bytes=b"image")
    assert err.value.details["phase"] == "setup"
    assert err.value.details["reason"] == "TimeoutError"
    assert not brain.degraded and not hasattr(brain, "fallback")


def test_explicit_grid():
    brain = GeminiFlashGridBrain(Config(gemini_api_key="fake"))
    http = brain.http = MagicMock()
    response = http.getresponse.return_value
    response.status = 200
    call = {"name": "propose", "args": {"action": "back"}}
    response.read.return_value = json.dumps({"candidates": [{"content": {"parts": [{"functionCall": call}]}}]})
    reply = brain.decide(goal="返回", history=[], jpeg_bytes=MockScreen().live_jpeg().raw)
    assert reply.model == "gemini-3.1-flash-lite" and reply.actions[0].kind == "back"
    assert "MINIMAL" in http.request.call_args.args[2]
    assert brain.grid_ms > 0
    brain.close()


@pytest.mark.parametrize("proposal", [{"action": "tap", "x": 1001, "y": 0, "label": "x"},
                                     {"action": "sequence", "steps": [{"action": "home"}]*2},
                                     {"action": "key", "text": "untrusted"}])
def test_invalid(proposal):
    with pytest.raises(ValueError):
        actions(proposal)


def test_early_tap_then_drain_before_next_image(monkeypatch):
    ws = MagicMock()
    monkeypatch.setattr(text_live, "connect", lambda *a, **kw: ws)
    def event(x):
        return {"toolCall": {"functionCalls": [{"name": "propose", "id": str(x), "args": {
            "action": "tap", "label": "Settings", "x": x, "y": 500}}]}}
    end = {"serverContent": {"turnComplete": True}}
    ws.recv.side_effect = map(json.dumps, [{"setupComplete": {}}, event(100), end, event(200), end])
    brain = GeminiLiveBrain(Config(gemini_api_key="fake"))
    def decide():
        return brain.decide(goal="设置", history=[], jpeg_bytes=b"demo").actions[0].args["x"]
    assert decide() == 100 and brain.early and ws.recv.call_count == 2
    assert brain.drain_ms == 0.0
    assert decide() == 200 and ws.recv.call_count == 4
    assert brain.drain_ms == brain.client.last_drain_ms > 0
    assert brain.drain_pending() == brain.drain_ms == brain.client.last_drain_ms > 0
    assert brain.drain_pending() == brain.drain_ms == brain.client.last_drain_ms == 0.0
    brain.close()


def test_drain_timeout_closes_client():
    brain = GeminiLiveBrain(Config(gemini_api_key="fake"))
    assert brain.drain_pending() == 0.0
    client = brain.client = MagicMock(phase="drain")
    client.drain.side_effect = TimeoutError()
    with pytest.raises(LiveRetry) as err:
        brain.drain_pending()
    assert err.value.details["phase"] == "drain"
    assert err.value.details["reason"] == "TimeoutError"
    assert brain.client is None
    client.ws.close.assert_called_once()


@pytest.mark.parametrize("late", [True, False])
def test_cancelled_tool_never_falls_back_or_replays(monkeypatch, late):
    ws = MagicMock()
    monkeypatch.setattr(text_live, "connect", lambda *a, **kw: ws)
    call = {"toolCall": {"functionCalls": [{"name": "propose", "id": "1", "args": {"action": "home"}}]}}
    stop = {"toolCallCancellation": {"ids": ["1"]}}
    ws.recv.side_effect = map(json.dumps, [{"setupComplete": {}}, *([call, stop] if late else [dict(call, **stop)])])
    brain = GeminiLiveBrain(Config(gemini_api_key="fake"))
    if late:
        brain.decide(goal="home", history=[], jpeg_bytes=b"one")
    with pytest.raises(ValueError):
        brain.decide(goal="home", history=[], jpeg_bytes=b"two")
    assert not brain.degraded
    assert sum("clientContent" in str(c) for c in ws.send.call_args_list) == 1
    brain.close()


def test_done_does_not_wait_for_audio(monkeypatch):
    ws = MagicMock()
    monkeypatch.setattr(text_live, "connect", lambda *a, **kw: ws)
    event = {"toolCall": {"functionCalls": [{"name": "propose", "id": "x",
                                            "args": {"action": "done", "text": "OK"}}]}}
    ws.recv.side_effect = map(json.dumps, [{"setupComplete": {}}, event])
    brain = GeminiLiveBrain(Config(gemini_api_key="fake"))
    reply = brain.decide(goal="verify", history=[], jpeg_bytes=b"demo")
    assert reply.actions[0].kind == "done" and brain.early
    assert not any("toolResponse" in str(c) for c in ws.send.call_args_list)
    brain.close()


def test_stationary_swipe_rejected():
    with pytest.raises(ValueError, match="no movement"):
        actions(dict(action="swipe", x1=500, y1=700, x2=500, y2=700))
