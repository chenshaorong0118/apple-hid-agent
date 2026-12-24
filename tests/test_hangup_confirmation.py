"""Offline, non-mock controller path: synthetic UxPlay files, inert HID, no hardware."""
import os
import time
from unittest.mock import Mock

import cv2
import numpy as np
import pytest

from iphone_hub.config import Config
from iphone_hub.controller import HubController
from iphone_hub.hid import HIDResult, MockHID
from iphone_hub.screen import UxPlayScreen, encode_jpeg


@pytest.fixture
def rig(tmp_path):
    screen = UxPlayScreen.__new__(UxPlayScreen)
    screen._proc, screen._owns_proc = None, False
    screen.shm_dir, screen.frame_glob, screen.airplay_name = tmp_path, "frame_*.jpg", "synthetic"
    screen._external_running = Mock(return_value=True)
    screen._airplay_connected = Mock(return_value=True)
    path = tmp_path / "frame_000001.jpg"

    def publish(mode="clear"):
        image = np.full((400, 200, 3), 0 if mode == "black" else 162, np.uint8)
        if mode == "red":
            cv2.circle(image, (100, 340), 18, (0, 0, 255), -1)
        path.write_bytes(encode_jpeg(image))
        mt = time.time_ns() + {"stale": -4, "future": 4, "cached": -1}.get(mode, 0) * 10**9
        os.utime(path, ns=(mt, mt))

    publish("red")
    hub = HubController(Config(runs_dir=tmp_path), screen=screen, hid=MockHID(), audio=Mock())
    hub._call = Mock(call_id="test")
    hub.audio.inspect_hfp.return_value = _ACTIVE
    _, headers = hub.manual.frame()
    hub.manual.confirm_device(headers["X-Control-Epoch"], headers["X-Frame-Id"])
    hub.audio.inspect_hfp.reset_mock()
    return hub, publish


_ACTIVE = dict(pipewire_ok=True, hfp_link_ready=True, hfp_call_active=True, route_conflict=False, selected_address="02:00:00:00:00:01")
_RELEASED = {**_ACTIVE, "hfp_call_active": False, "transport_state": "idle",
             "from_phone_ready": False, "to_phone_ready": False, "hfp_inputs": [], "hfp_outputs": []}


@pytest.mark.parametrize("routed", [True, False])
def test_acked_tap_plus_released_audio_and_new_clear_frame(rig, routed):
    hub, publish = rig

    def inspect():
        if not hub._hid.history:
            return _ACTIVE if routed else _RELEASED
        publish()
        return _RELEASED

    hub.audio.inspect_hfp.side_effect = inspect
    result = hub.hangup_call_on_device(force=False)
    assert len(hub._hid.history) == 1  # Even an initially missing SCO must not skip a visible target.
    assert result["ok"] and result["hung_up"] is True
    assert result["stage"] == "red_button"


@pytest.mark.parametrize("case", [
    "black", "future", "stale", "cached", "red", "disconnected",
    "probe_error", "reconnected", "replaced", "stopped", "replaced_during_vision", "lost_during_vision", "sco_reopened",
    "invalid_audio", "unknown_audio", "disconnected_audio", "native_active", "partial",
    "pending", "retained_sco", "new_device", "conflict", "unknown_conflict", "incomplete_release",
])
def test_no_false_confirmation_or_second_tap(rig, case):
    hub, publish = rig
    screen = hub._screen

    live_jpeg = screen.live_jpeg
    def capture():
        sample = live_jpeg()
        if hub._hid.history:
            if case == "replaced_during_vision":
                hub._call = Mock(call_id="test")
            elif case == "lost_during_vision":
                screen._airplay_connected.return_value = False
        return sample

    screen.live_jpeg = capture

    def inspect():
        if not hub._hid.history:
            return _ACTIVE
        if case == "reconnected":
            screen._airplay_connected.return_value = False
            screen.status()
            screen._airplay_connected.return_value = True
        publish(case)
        if case == "disconnected":
            screen._airplay_connected.return_value = False
        if case == "probe_error":
            screen._airplay_connected.side_effect = TimeoutError("probe")
        if case == "replaced":
            hub._call = Mock(call_id="test")
        if case == "stopped":
            hub.manual.stop()
        if case == "incomplete_release":  # Duplex false does not prove the individual routes disappeared.
            return {**_ACTIVE, "hfp_call_active": False}
        if case == "sco_reopened" and hub.audio.inspect_hfp.call_count >= 4:
            return _ACTIVE
        overrides = {"invalid_audio": dict(pipewire_ok=False), "unknown_audio": dict(hfp_call_active=None),
                     "disconnected_audio": dict(hfp_link_ready=False), "native_active": dict(native_call_active=True),
                     "partial": dict(from_phone_ready=True, to_phone_ready=False),
                     "pending": dict(transport_state="pending"), "retained_sco": dict(hfp_inputs=[{}]),
                     "new_device": dict(selected_address="02:00:00:00:00:02"), "conflict": dict(route_conflict=True),
                     "unknown_conflict": dict(route_conflict=None)}
        return {**_RELEASED, **overrides.get(case, {})}

    hub.audio.inspect_hfp.side_effect = inspect
    response = hub.stop_call(hangup_device=True)
    assert response["ok"] and len(hub._hid.history) == 1
    assert not response["hangup"]["ok"] and response["hangup"]["hung_up"] is None


def test_fresh_receiver_frame_can_arrive_before_hid_ack(rig):
    hub, publish = rig
    tap = hub._hid.tap

    def accepted(*args):
        result = tap(*args)
        publish()
        return result

    hub._hid.tap = accepted
    hub.audio.inspect_hfp.side_effect = [_ACTIVE, _ACTIVE, _RELEASED, _RELEASED]
    result = hub.hangup_call_on_device()
    assert result["ok"] and result["hung_up"] is True
    assert len(hub._hid.history) == 1


def test_uncertain_hid_ack_is_never_verified_or_replayed(rig):
    hub, _ = rig
    hub.audio.inspect_hfp.return_value = _ACTIVE
    hub._hid.tap = Mock(return_value=HIDResult(False, "tap", "timeout", 1000, outcome_unknown=True))
    result = hub.hangup_call_on_device()
    assert not result["ok"] and result["hung_up"] is None
    hub._hid.tap.assert_called_once()
    assert hub.audio.inspect_hfp.call_count == 2
    assert result["outcome"] == "outcome_unknown" and result["goal_verification"] == "unverified"
    assert hub.manual._needs_observation
    assert not hub.execute_hid({"action": "home", "control_epoch": hub.manual.epoch})["ok"]


def test_no_sco_does_not_authorize_tapping_a_vanished_target(rig):
    hub, publish = rig

    def inspect():
        if hub.audio.inspect_hfp.call_count == 1:
            return _ACTIVE
        publish("clear")  # Even a missing small red control can be below global MAD 12.
        return _RELEASED

    hub.audio.inspect_hfp.side_effect = inspect
    result = hub.hangup_call_on_device()
    assert not hub._hid.history
    assert not result["ok"] and result["hung_up"] is None


@pytest.mark.parametrize("key", ["transport_state", "from_phone_ready", "to_phone_ready", "hfp_inputs", "hfp_outputs", "route_conflict"])
def test_missing_release_field_is_unknown_even_with_new_clear_frame(rig, key):
    hub, publish = rig

    def inspect():
        if not hub._hid.history:
            return _ACTIVE
        publish()
        return {k: v for k, v in _RELEASED.items() if k != key}

    hub.audio.inspect_hfp.side_effect = inspect
    result = hub.hangup_call_on_device()
    assert result["hung_up"] is None and not result["ok"]
    assert result["outcome"] == "sent" and result["goal_verification"] == "unverified"
    assert len(hub._hid.history) == 1


def test_mock_call_does_not_probe_real_host_or_guess(tmp_path):
    from unittest.mock import patch
    from iphone_hub.screen import MockScreen

    hub = HubController(Config(audio_mode="bluetooth", runs_dir=tmp_path), mock=True, screen=MockScreen(), hid=MockHID())
    with patch.object(hub.audio, "inspect_hfp") as probe:
        result = hub.hangup_call_on_device()
        assert result["hung_up"] is None and not result["ok"] and not hub._hid.history
        probe.assert_not_called()


def test_initial_hsv_failure_returns_unknown_without_a_write(rig, monkeypatch):
    from iphone_hub import controller

    hub, _ = rig
    monkeypatch.setattr(controller, "find_red_hangup_button", Mock(side_effect=ValueError("bad image")))
    result = hub.hangup_call_on_device()
    assert not result["ok"] and result["hung_up"] is None and result["attempts"] == []
    assert result["goal_verification"] == "unverified" and not hub._hid.history
