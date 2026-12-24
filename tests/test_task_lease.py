"""Daemon lease admission and revocation; no physical input or voice service."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

import numpy as np
import pytest

from iphone_hub.writer_lease import as_writer
from iphone_hub.config import Config
from iphone_hub.controller import HubController
from iphone_hub.hid import MockHID
from iphone_hub.manual_control import ControlDenied
from iphone_hub.screen import MockScreen


@pytest.fixture
def hub(tmp_path):
    screen = MockScreen.__new__(MockScreen)
    screen._full = np.full((80, 48, 3), 144, np.uint8)
    controller = HubController(Config(runs_dir=tmp_path, audio_mode="bluetooth"), hid=MockHID(), screen=screen, mock=True)
    yield controller
    controller.close()


def acquire(hub, **kwargs):
    return hub.lease.update({"operation": "acquire", "control_epoch": hub.manual.epoch, **kwargs})


def release(hub, token):
    return hub.lease.update({"operation": "release", "control_epoch": hub.manual.epoch, "lease_id": token})


def ticket(hub):
    _, headers = hub.manual.frame()
    return {"control_epoch": headers["X-Control-Epoch"], "frame_id": headers["X-Frame-Id"]}


@pytest.mark.parametrize("bad", [
    {"allow_list": 1}, {"allow_list": "true"}, {"lease_id": "f" * 32}, {"label": " "},
    {"label": "a" * 65}, {"label": "one\ntwo"}, {"label": "密碼"}, {"label": "ＡＰＩ ＫＥＹ"},
    {"label": "otp 012345"}, {"label": "123-456-789"}, {"label": "secret=token"},
    {"read_only": False}, {"operation": "release"}, {"control_epoch": None}, {"operation": "upgrade"},
])
def test_invalid_lease_payload_never_takes_control(hub, bad):
    epoch = hub.manual.epoch
    with pytest.raises(ValueError):
        acquire(hub, **bad)
    assert hub.manual.epoch == epoch and "lease" not in hub.manual.status()


@pytest.mark.parametrize("key", ["web_api_token", "mcp_bearer_token", "openai_api_key"])
def test_configured_keys_cannot_be_reflected_in_public_task_labels(hub, key):
    setattr(hub.cfg, key, "z9x")
    with pytest.raises(ValueError) as error:
        acquire(hub, label="检查 z9x")
    assert "z9x" not in str(error.value)
    assert "lease" not in hub.get_status() and "lease" not in hub.manual.status()


@pytest.mark.parametrize("allowed", [False, True])
def test_lease_requires_explicit_authorization_and_opaque_capability(hub, allowed):
    before = ticket(hub)
    grant = acquire(hub, label="核对菜单", **({"allow_list": True} if allowed else {}))
    token = grant["lease_id"]
    assert grant["allow_list"] is allowed and grant["ttl_s"] == 120
    assert before["control_epoch"] != grant["control_epoch"] != token
    for status in (hub.manual.status(), hub.get_status()):
        assert status["lease"] == {"read_only": True, "label": "核对菜单"} and token not in str(status)
    with pytest.raises(ControlDenied):
        acquire(hub, allow_list=True)
    with pytest.raises(ControlDenied):
        release(hub, grant["control_epoch"])
    current = ticket(hub)
    for offered in ({}, {"lease_id": grant["control_epoch"]}):
        with pytest.raises(ControlDenied):
            hub.manual.read_list({**current, **offered})
    if not allowed:
        with pytest.raises(ControlDenied):
            hub.manual.read_list({**current, "lease_id": token})
    else:
        assert hub.manual.read_list({**current, "lease_id": token, "max_pages": 1})["ok"]
    leased = ticket(hub)
    assert release(hub, token)["control_epoch"] not in {before["control_epoch"], current["control_epoch"]}
    for stale in (before, leased):
        with pytest.raises(ControlDenied):
            hub.manual.execute({**stale, "action": "tap", "x": 10, "y": 20})
    with pytest.raises(ControlDenied):
        hub.manual.read_list({**ticket(hub), "lease_id": token})
    assert not hub._hid.history


def test_read_only_rejects_voice_before_stopping_ai_or_hanging_up(hub):
    started = hub.start_call(brief="test", auto_dial=False)
    assert started["ok"]
    epoch = hub.manual.epoch
    with pytest.raises(ControlDenied):
        acquire(hub)
    assert hub.manual.epoch == epoch  # Must not lose an active voice session's callback fence.
    with as_writer(started["writer_token"]):
        assert hub.stop_call()["ok"]
    acquire(hub)
    with patch.object(hub._call, "request_stop") as stop, patch.object(hub, "_hangup") as tap:
        for response in (hub.stop_call(), hub.stop_call(hangup_device=True),
                         hub.nudge_call("hi"), hub.open_call_gate(), hub.dtmf_call("5"),
                         hub.start_call(brief="test", auto_dial=False)):
            assert response["ok"] is False and response["read_only"] is True
        assert hub.hangup_call_on_device()["hung_up"] is None
        stop.assert_not_called()
        result = hub.manual.stop()
        assert result["ok"] and not result["device_hangup_requested"]
        stop.assert_called_once_with("manual_stop")
        tap.assert_not_called()
    assert not hub._hid.history and "lease" not in hub.manual.status()


@pytest.mark.parametrize("interrupt", ["stop", "release", "expire"])
def test_revoke_during_ble_probe_fences_next_swipe_and_pending_ticket(hub, monkeypatch, interrupt):
    now = time.monotonic_ns()
    monkeypatch.setattr(time, "monotonic_ns", lambda: now)
    grant = acquire(hub, allow_list=True)
    token = grant["lease_id"]
    now += 119 * 10**9
    command = {**ticket(hub), "lease_id": token}
    ble = hub._hid.status_info

    def interrupt_before_write():
        nonlocal now
        if interrupt == "stop":
            hub.manual.stop()
        elif interrupt == "release":
            release(hub, token)
        else:
            now += 10**9  # The 15 s ticket is valid; only the lease expired.
        return ble()

    with patch.object(hub._hid, "status_info", interrupt_before_write):
        result = hub.manual.read_list(command)
    assert not result["ok"] and not result["swipes"] and result["final"] is None
    assert not hub._hid.history and "lease" not in hub.manual.status()
    assert hub.manual.epoch != command["control_epoch"]


def test_expiry_does_not_convert_a_leased_ticket_into_write_authority(hub, monkeypatch):
    now = time.monotonic_ns()
    monkeypatch.setattr(time, "monotonic_ns", lambda: now)
    grant = acquire(hub)
    now += 119 * 10**9
    old = ticket(hub)
    now += 10**9  # Ticket still young but authorization expires exactly on this boundary.
    with pytest.raises(ControlDenied):
        hub.manual.execute({**old, "action": "tap", "x": 5, "y": 10})
    assert hub.manual.epoch != grant["control_epoch"] and not hub._hid.history
    assert hub.manual.execute({**ticket(hub), "action": "tap", "x": 5, "y": 10})["ok"]


def test_lease_cannot_overlap_a_run_a_pending_input_or_daemon_write(hub):
    entered = threading.Event()
    resume = threading.Event()

    def write():
        with hub.lease.mutation():
            entered.set()
            assert resume.wait(3)
            raise OSError("synthetic failure")

    hub._job_state["running"] = True
    with pytest.raises(ControlDenied):
        acquire(hub)
    hub._job_state["running"] = False
    with hub.manual.reserve(), pytest.raises(ControlDenied):
        acquire(hub)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(write)
        try:
            assert entered.wait(2)
            with pytest.raises(ControlDenied):
                acquire(hub)
        finally:
            resume.set()
        with pytest.raises(OSError):
            pending.result()
    acquire(hub)
    with pytest.raises(ControlDenied), hub.lease.mutation():
        pytest.fail("write admitted during read-only lease")
    assert not hub.start_run("blocked", brain=Mock())["ok"]
    assert not hub._job_state["running"]
