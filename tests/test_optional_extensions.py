"""Core admission must never depend on provider setup or an active phone call."""

from unittest.mock import patch

from iphone_hub.config import Config, extension_error
from iphone_hub.controller import HubController
from iphone_hub.settings_store import SettingsStore


def test_old_or_invalid_extension_values_leave_kvm_available(monkeypatch, tmp_path):
    monkeypatch.setenv("VISION_BACKEND", "old-unsupported")
    monkeypatch.setenv("AUDIO_MODE", "invalid")
    monkeypatch.setenv("DECISIONS_THRESHOLD", "not a number")
    monkeypatch.setenv("OPENAI_GRID_BASE_URL", "https://[malformed")
    cfg = Config.load(tmp_path / "missing")
    hub = HubController(cfg, mock=True)
    try:
        assert hub.manual.status()["ready"]
        status = hub.get_status()
        assert status["ready"]
        assert not any(e["enabled"] for e in status["extensions"].values())
        assert "VISION_BACKEND" in hub.start_run("not a valid model")["error"]
        assert hub.audio is None
        assert not hub.writers.active and not hub._job_thread
    finally:
        hub.close()


def test_dependencies_report_a_specific_install_without_switching(monkeypatch, tmp_path):
    monkeypatch.setattr("iphone_hub.config.find_spec", lambda _: None)
    for backend in ("openai_grid", "flash_grid", "live"):
        cfg = Config(vision_backend=backend, audio_mode="bluetooth", runs_dir=tmp_path)
        with patch("subprocess.run", side_effect=AssertionError("No HFP commands in bare core")):
            hub = HubController(cfg, mock=True)
            try:
                status = hub.get_status()
                assert hub.audio is None and status["ready"]
                assert "[vision]" in hub.start_run("missing extras")["error"]
                assert "[voice]" in hub.start_call(brief="missing extras")["error"]
                assert hub.cfg.vision_backend == backend
                assert hub.writers.active is None
                assert not hub._job_thread
            finally:
                hub.close()


def test_voice_requires_explicit_configuration():
    assert "AUDIO_MODE" in extension_error(Config(), "voice")


def test_bad_extension_models_do_not_break_core_settings(tmp_path):
    cfg = Config(openai_grid_base_url="bad://[malformed", vision_backend="unsupported")
    status = SettingsStore(cfg, tmp_path / ".env").read()
    assert status["openai_grid_key_configured"] is False
    assert status["ok"]

def test_vision_settle_is_explicit_without_changing_existing_default(monkeypatch, tmp_path):
    monkeypatch.delenv("FAST_SETTLE_ENABLED", raising=False)
    assert Config.load(tmp_path / "missing").fast_settle_enabled
    monkeypatch.setenv("FAST_SETTLE_ENABLED", "0")
    assert not Config.load(tmp_path / "missing").fast_settle_enabled


def test_missing_vision_credential_never_claims_device_or_picks_another_model(monkeypatch, tmp_path):
    monkeypatch.setattr("iphone_hub.config.find_spec", lambda _: object())
    cfg = Config(vision_backend="flash_grid", openai_api_key="voice-only", runs_dir=tmp_path)
    hub = HubController(cfg, mock=True)
    try:
        before = hub.manual.epoch
        with patch.object(hub.writers, "claim_locked", side_effect=AssertionError("should not claim")), \
                patch("iphone_hub.controller.make_backends", side_effect=AssertionError("no client")):
            vision = hub.get_status()["extensions"]["vision"]
            assert vision["available"] and not vision["enabled"]
            assert "GEMINI_API_KEY" in vision["error"]
            assert not hub.start_run("no credentials")["ok"] and hub.manual.epoch == before
        cfg.gemini_api_key = "offline"
        assert hub.get_status()["extensions"]["vision"]["enabled"]
    finally:
        hub.close()


def test_selected_provider_readiness_respects_loopback_and_credential_origin():
    cfg = Config(vision_backend="openai_grid", openai_grid_base_url="http://127.0.0.1:18001/v1")
    with patch("iphone_hub.config.find_spec", return_value=object()):
        assert not extension_error(cfg, "vision", require_provider=True)
        cfg.openai_grid_base_url = "https://other.invalid/v1"
        cfg.openai_api_key = "only-for-main"
        assert "OPENAI_GRID_API_KEY" in extension_error(cfg, "vision", require_provider=True)
        cfg.openai_grid_api_key = "offline"
        assert not extension_error(cfg, "vision", require_provider=True)
        cfg.vision_backend = "live"
        cfg.gemini_base_url = "https://rest-only.invalid"
        cfg.gemini_api_key = "rest-only"
        assert "official endpoint" in extension_error(cfg, "vision", require_provider=True)
        cfg.audio_mode, cfg.openai_api_key = "bluetooth", ""
        assert not extension_error(cfg, "voice")  # Bluetooth diagnostics still available.
        assert "OPENAI_API_KEY" in extension_error(cfg, "voice", require_provider=True)
