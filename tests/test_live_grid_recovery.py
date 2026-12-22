from unittest.mock import Mock

import pytest

from iphone_hub import live_recovery as mod
from iphone_hub.backends import make_backends
from iphone_hub.config import Config
from iphone_hub.live_brain import GeminiLiveBrain, LiveRetry, make_vision_brain


def test_default_live_keeps_non_recovering_brain():
    brain = make_vision_brain(Config(vision_backend="live", gemini_api_key="test"))
    assert type(brain) is GeminiLiveBrain


def test_grid_once_after_connection_failure(monkeypatch):
    brain = make_vision_brain(Config(vision_backend="live", gemini_api_key="test", live_grid_recovery=True))
    monkeypatch.setattr(mod, "Gemini", Mock(side_effect=TimeoutError()))
    with pytest.raises(LiveRetry):
        brain.drain_pending()
    assert brain.grid_due
    grid = Mock()
    grid.grid_ms = 3.5
    grid.decide.return_value.actions = [Mock(kind="tap")]
    monkeypatch.setattr(mod, "GeminiFlashGridBrain", Mock(return_value=grid))
    brain.drain_pending()
    brain.decide(goal="test", history=[], jpeg_bytes=b"fresh")
    assert brain.degraded and not brain.grid_due
    assert grid.decide.call_args.kwargs["jpeg_bytes"] == b"fresh"
    grid.close.assert_called_once()
    brain.close()
    assert not brain.degraded


def test_no_custom_endpoint_or_replay(monkeypatch):
    brain = mod.RecoveringLive(Config(gemini_api_key="test", gemini_base_url="https://example.org"))
    monkeypatch.setattr(mod, "Gemini", Mock(side_effect=ConnectionError()))
    with pytest.raises(LiveRetry):
        brain.warmup()
    assert not brain.grid_due
    brain.cfg.gemini_base_url = ""
    brain.grid_due = True
    grid = Mock()
    grid.grid_ms = 1.0
    grid.decide.return_value.actions = [Mock(kind="type")]
    monkeypatch.setattr(mod, "GeminiFlashGridBrain", Mock(return_value=grid))
    with pytest.raises(ValueError):
        brain.decide(goal="test", history=[], jpeg_bytes=b"fresh")


def test_no_preconnect_history(monkeypatch):
    factory = Mock()
    monkeypatch.setattr(mod, "Gemini", factory)
    brain = mod.RecoveringLive(Config(gemini_api_key="test"))
    brain.warmup()
    brain.warmup()
    factory.assert_called_once()
    factory.return_value.turn.assert_not_called()
    brain.close()
    brain.warmup()
    assert factory.call_count == 2


def test_make_backends_via_mcp_preserves_tool_restrictions():
    cfg = Config(vision_backend="live", gemini_api_key="test", live_grid_recovery=True)
    brain, jev, use_ocr = make_backends(cfg, via_mcp=True)
    assert isinstance(brain, mod.RecoveringLive)
    assert jev is None and use_ocr is False
    allowed = brain.tool["parameters"]["properties"]["action"]["enum"]
    assert "key" not in allowed and "sequence" not in allowed
