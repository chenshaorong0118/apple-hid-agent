"""Action shortcuts are an operator setting, not an API request option."""

from unittest.mock import Mock, patch

import pytest

from iphone_hub import cli
from iphone_hub.config import Config
from iphone_hub.controller import HubController
from iphone_hub.loop import LoopConfig


def test_action_cache_exact_opt_in(monkeypatch, tmp_path):
    key = "IPHONE_HUB_ACTION_CACHE_ENABLED"
    env_path = tmp_path / ".env"
    monkeypatch.delenv(key, raising=False)
    assert Config().action_cache_enabled is LoopConfig().action_cache_enabled is False
    assert Config.load(env_path).action_cache_enabled is False
    for value in ("", "0", "true", "yes", "01", " 1", "1 ", "bad"):
        monkeypatch.setenv(key, value)
        assert Config.load(env_path).action_cache_enabled is False
    monkeypatch.setenv(key, "1")
    assert Config.load(env_path).action_cache_enabled is True


@pytest.mark.parametrize("enabled", [False, True])
def test_action_cache_direct_run(enabled, tmp_path):
    cfg = Config(action_cache_enabled=enabled, runs_dir=tmp_path)
    args = cli.build_parser().parse_args(["run", "test", "--direct", "--mock", "--no-jev"])
    with patch.object(cli, "AgentLoop") as loop, patch.object(cli, "OpenAIBrain"), \
            patch.object(cli, "RunLogger"), patch.object(cli, "UITreeBuilder"):
        loop.return_value.run.return_value = {"status": "done"}
        assert cli.cmd_run(args, cfg) == 0
        assert loop.call_args.kwargs["cfg"].action_cache_enabled is enabled


def test_cli_does_not_override_daemon_opt_in():
    cfg = Config(action_cache_enabled=True)
    args = cli.build_parser().parse_args(["run", "test"])
    with patch.object(cli, "_daemon_request", return_value={"ok": False}) as request:
        assert cli.cmd_run(args, cfg) == 1
        assert "action_cache_enabled" not in request.call_args.kwargs["payload"]


@pytest.mark.parametrize("enabled, dial", [(False, False), (True, False), (True, True)])
def test_action_cache_daemon_run_but_never_auto_dial(enabled, dial, tmp_path):
    cfg = Config(action_cache_enabled=enabled, runs_dir=tmp_path)
    hub = HubController(cfg, screen=Mock(), mock=True)
    try:
        with patch("iphone_hub.controller.AgentLoop") as loop, patch("iphone_hub.controller.OpenAIBrain"), \
                patch("iphone_hub.controller.RunLogger"), patch("iphone_hub.controller.UITreeBuilder"):
            loop.return_value.run.return_value = {"status": "done"}
            if dial:
                assert hub.start_call(brief="test", target="example", auto_dial=True)["dial"]["ok"]
            else:
                assert hub.start_run("test")["ok"]
            hub._job_thread.join(2)
            assert hub._job_state["status"] == "done"
            assert loop.call_args.kwargs["cfg"].action_cache_enabled is (enabled and not dial)
    finally:
        hub.close()


def test_action_cache_does_not_bypass_read_only():
    hub = HubController(Config(action_cache_enabled=True), screen=Mock(), mock=True)
    try:
        hub.lease.update({"operation": "acquire", "control_epoch": hub.manual.epoch})
        assert not hub.start_run("blocked")["ok"]
        assert hub._job_thread is None and hub._hid is None
    finally:
        hub.close()
