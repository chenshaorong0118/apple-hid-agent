"""Lifecycle boundaries with synthetic frames and simulated serial I/O only."""

import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

import numpy as np
import pytest

from iphone_hub.brain import BrainReply, parse_do_line
from iphone_hub.config import Config
from iphone_hub.controller import HubController
from iphone_hub.hid import HIDResult, MockHID, SerialHID
from iphone_hub.manual_control import ControlDenied
from iphone_hub.screen import MockScreen


@pytest.fixture
def hub(tmp_path):
    screen = MockScreen.__new__(MockScreen)
    screen._full = np.full((80, 48, 3), 144, dtype=np.uint8)
    ctrl = HubController(Config(runs_dir=tmp_path), hid=MockHID(), screen=screen, mock=True)
    try:
        yield ctrl
    finally:
        ctrl.close()


def command(hub, action="enter"):
    _, headers = hub.manual.frame()
    return dict(action=action, control_epoch=headers["X-Control-Epoch"], frame_id=headers["X-Frame-Id"])


def test_closed_handle_cannot_reconnect():
    with patch("iphone_hub.hid.serial.Serial") as factory, patch("iphone_hub.hid.time.sleep"):
        device = SerialHID("fake")
        device.close()
        device.close()
        assert not device.home().ok
        assert not device.status().ok
        factory.assert_called_once()
        factory.return_value.write.assert_not_called()


def test_stop_while_waiting_for_serial_retires_pending_write(hub):
    entered = threading.Event()

    class BlockedLock:
        def __enter__(self):
            entered.set()
            assert release.wait(3)

        def __exit__(self, *args):
            pass

    release = threading.Event()
    with patch.object(hub.manual, "_serial", BlockedLock()), ThreadPoolExecutor(1) as pool:
        pending = pool.submit(hub.manual.execute, command(hub))
        try:
            assert entered.wait(2)
            hub.manual.stop()
        finally:
            release.set()
        with pytest.raises(ControlDenied):
            pending.result()
    assert not hub._hid.history


def test_stop_after_serial_probe_prevents_first_mutation(hub):
    with patch("iphone_hub.hid.serial.Serial"), patch("iphone_hub.hid.time.sleep"):
        driver = SerialHID("fake")
        driver.bind_inhibit(hub.manual.inhibited)

        def probe(cmd, prefixes):
            assert cmd == "s"
            hub.manual.stop()
            return HIDResult(True, "s", "[STATUS] conn=0", 1)

        with patch.object(driver, "_send_once", side_effect=probe) as send:
            assert not driver.tap(1, 2).ok
            send.assert_called_once_with("s", ("[STATUS]",))
        driver.close()


def test_closed_controller_cannot_be_rearmed(hub):
    hub.close()
    with pytest.raises(ControlDenied):
        hub.manual.rearm(hub.manual.epoch)


def test_close_retires_prepared_write(hub):
    ready, resume = threading.Event(), threading.Event()
    prepare, hid = hub.manual._prepare, hub._hid

    def paused(*args):
        checked = prepare(*args)
        ready.set()
        assert resume.wait(5)
        return checked

    with patch.object(hub.manual, "_prepare", paused), ThreadPoolExecutor(1) as pool:
        pending = pool.submit(hub.manual.execute, command(hub))
        try:
            assert ready.wait(2)
            hub.close()
        finally:
            resume.set()
        with pytest.raises(ControlDenied):
            pending.result()
    assert not hid.history
    with pytest.raises(ControlDenied):
        hub.manual.frame()


def test_stop_latches_across_observation_and_recovery_rotates_epoch(hub):
    old = command(hub)
    stop = hub.manual.stop()
    status = hub.manual.status()
    assert status["stopped"] and not status["ready"] and status["abort_inflight"] is False
    assert hub.get_status()["stopped"] and not hub.get_status()["ready"]
    while_stopped = command(hub)
    with pytest.raises(ControlDenied):
        hub.manual.execute(while_stopped)
    assert not hub.execute_hid({"action": "home", "control_epoch": hub.manual.epoch})["ok"]
    assert not hub.start_run("offline")["ok"]
    assert not hub.start_call(brief="offline", auto_dial=False)["ok"]
    with pytest.raises(ControlDenied):
        hub.lease.update(dict(operation="acquire", control_epoch=stop["control_epoch"]))
    second = hub.manual.stop()
    with pytest.raises(ControlDenied):
        hub.manual.rearm(stop["control_epoch"])
    epoch = hub.manual.rearm(second["control_epoch"])["control_epoch"]
    assert epoch != second["control_epoch"]
    for stale in (old, while_stopped):
        with pytest.raises(ControlDenied):
            hub.manual.execute({**stale, "control_epoch": epoch})
    with pytest.raises(ControlDenied):
        hub.manual.rearm(epoch)
    assert hub.manual.execute(command(hub))["ok"]
    assert hub._hid.history == ["key enter"]


def test_rearm_cannot_overtake_a_reserved_write(hub):
    with hub.manual.reserve():
        epoch = hub.manual.stop()["control_epoch"]
        with pytest.raises(ControlDenied):
            hub.manual.rearm(epoch)
    assert hub.manual.rearm(epoch)["ok"]


@pytest.mark.parametrize("legacy", [False, True])
def test_clear_stops_between_keys(hub, legacy):
    original = hub._hid.key

    def key(combo):
        result = original(combo)
        hub.manual.stop()
        return result

    with patch.object(hub._hid, "key", key):
        result = hub.execute_hid(command(hub, "clear")) if legacy else hub.manual.execute(command(hub, "clear"))
    assert not result["ok"] and result["partial"] and not result["outcome_unknown"]
    assert [step["outcome"] for step in result["steps"]] == ["sent", "rejected"]
    assert result["outcome"] == "partial"
    assert hub._hid.history == ["key cmd+a"]


def test_legacy_enter_exception_is_partial_unknown_and_redacted(hub):
    with patch.object(hub._hid, "key", side_effect=TimeoutError("private")) as enter:
        result = hub.execute_hid({**command(hub, "type"), "text": "private", "enter": True})
    assert not result["ok"] and result["partial"] and result["outcome_unknown"]
    assert [step["outcome"] for step in result["steps"]] == ["sent", "outcome_unknown"]
    assert "private" not in str(result)
    enter.assert_called_once_with("enter")
    assert not hub.execute_hid({"action": "home"})["ok"]


def test_old_route_cannot_hide_unknown_or_reuse_previous_frame(hub):
    sample = hub._screen.live_jpeg()
    with patch.object(hub._screen, "live_jpeg", return_value=sample), patch.object(
        hub._hid, "tap", return_value=HIDResult(False, "tap", "timeout", 12, True)
    ) as tap:
        result = hub.execute_hid({**command(hub, "tap"), "x": 55, "y": 99})
        assert result["outcome_unknown"] and not result["ok"]
        with pytest.raises(ControlDenied):
            hub.manual.frame()
        assert not hub.execute_hid({"action": "home"})["ok"]
        with pytest.raises(ControlDenied):
            hub.manual.execute({"action": "home", "control_epoch": hub.manual.epoch})
        tap.assert_called_once()
    assert not hub._hid.history
    assert hub.manual.execute(command(hub))["ok"]


@pytest.mark.parametrize("method", ["tap", "set_orient"])
def test_run_transport_failure_fences_manual_and_legacy_entry_points(hub, method):
    brain = Mock(grid_ms=0, early=False)
    brain.decide.return_value = BrainReply("offline", "", "", None, [parse_do_line("tap 80 300")], 1)
    hub.cfg.auto_orient = True
    hub._hid.orient = int(method == "set_orient")
    previous = command(hub)
    frame = hub._screen.grab()
    stamp = frame.source
    with patch("iphone_hub.controller.make_backends", return_value=(brain, None, False)), \
            patch.object(hub._screen, "grab", return_value=frame), \
            patch.object(hub._screen, "live_jpeg", return_value=stamp), \
            patch.object(hub._hid, method, side_effect=TimeoutError("sensitive")) as send:
        assert hub.start_run("offline", use_jev=False, safety_confirm=False)["ok"]
        hub._job_thread.join(5)
        result = hub._job_state["summary"]
        assert result["status"] == "interrupted" and result["outcome_unknown"]
        assert result["outcome"] == "outcome_unknown" and "sensitive" not in str(result)
        send.assert_called_once()
        assert not hub.start_run("offline")["ok"]
        assert not hub.execute_hid({"action": "home", "control_epoch": hub.manual.epoch})["ok"]
        with pytest.raises(ControlDenied):
            hub.manual.execute(previous)
        with pytest.raises(ControlDenied):
            hub.manual.frame()
    assert hub.manual.execute(command(hub))["ok"]
    assert hub._hid.history == ["key enter"]


@pytest.mark.parametrize("case", ["same", "reconnect", "revoked", "stop", "expired"])
def test_final_serial_check_covers_reconnect_and_ownership_changes(hub, case):
    # The driver is real. Both serial endpoints and every exchange are synthetic.
    from iphone_hub.task_device import TaskDevice

    with patch("iphone_hub.hid.serial.Serial", side_effect=[Mock(), Mock()]), patch("iphone_hub.hid.time.sleep"):
        driver = SerialHID("inert")
        ctrl = HubController(Config(), hid=driver, screen=hub._screen, mock=True)
        with ctrl._job_lock:
            owner = ctrl.writers.claim_locked("run")
        client = TaskDevice(ctrl, owner)
        current = client.grab()
        observed = []

        def exchange(line, _):
            observed.append(line)
            return HIDResult(True, line, "[STATUS] conn=1 enc=1 orient=0" if line == "s" else "[OK]", 1)

        def enter_driver(*args):
            if case == "reconnect":
                driver.ser.is_open = False
            elif case == "stop":
                ctrl.manual.stop()
            elif case == "revoked":
                with ctrl._job_lock:
                    ctrl.writers.release_locked(owner)
            elif case == "expired":
                owner.deadline = 0
            return SerialHID.tap(driver, *args)

        try:
            with patch.object(driver, "_send_once", side_effect=exchange), patch.object(driver, "tap", enter_driver):
                assert not driver.home().ok  # no submission outside the gate
                result = client.submit("tap", (10, 20), current, lambda: None)
            assert result["outcome"] == ("sent" if case == "same" else "rejected")
            assert len([line for line in observed if line != "s"]) == int(case == "same")
            if case == "reconnect":
                assert observed == ["s", "s"] and owner.revoked.is_set()
        finally:
            ctrl.close()


def test_unknown_rotates_even_the_unframed_wake_permission(hub):
    before = hub.manual.epoch
    with patch.object(hub._hid, "tap", side_effect=TimeoutError):
        result = hub.manual.execute({**command(hub, "tap"), "x": 3, "y": 4})
    assert result["outcome_unknown"] and hub.manual.epoch != before
    hub.manual.frame()  # A different observer may clear the fence, never restore old Home.
    with pytest.raises(ControlDenied):
        hub.manual.execute(dict(action="home", control_epoch=before))
    assert not hub._hid.history
