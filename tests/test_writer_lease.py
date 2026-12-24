"""Writer handoff, no-queue admission, and run/call/observer separation."""

import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

import numpy as np
import pytest

from iphone_hub.brain import BrainReply, parse_do_line
from iphone_hub.config import Config
from iphone_hub.controller import HubController
from iphone_hub.hid import MockHID
from iphone_hub.manual_control import ControlDenied
from iphone_hub.screen import MockScreen
from iphone_hub.writer_lease import as_writer


@pytest.fixture
def hub(tmp_path):
    screen = MockScreen.__new__(MockScreen)
    screen._full = np.full((160, 80, 3), 144, np.uint8)
    ctrl = HubController(Config(runs_dir=tmp_path), hid=MockHID(), screen=screen, mock=True)
    try:
        yield ctrl
    finally:
        ctrl.close()


def ticket(hub):
    _, headers = hub.manual.frame()
    return dict(action="tap", x=30, y=40, frame_id=headers["X-Frame-Id"], control_epoch=headers["X-Control-Epoch"])


def acquire(hub):
    return hub.writers.update(dict(control_epoch=hub.manual.epoch, operation="acquire"))


def test_writer_is_server_issued_and_task_lease_and_writer_exclude_each_other(hub):
    before = ticket(hub)
    first = acquire(hub)
    token = first["writer_token"]
    assert first["control_epoch"] != before["control_epoch"]
    assert token not in str(hub.get_status()) and token not in str(hub.manual.status())
    assert hub.get_status()["screen"]["has_frame"]
    with pytest.raises(ControlDenied):
        acquire(hub)
    with pytest.raises(ControlDenied):
        hub.lease.update(dict(control_epoch=hub.manual.epoch, operation="acquire"))
    assert not hub.start_run("offline")["ok"]
    assert not hub.start_call(brief="offline")["ok"]
    with as_writer(token):
        with pytest.raises(ControlDenied):
            hub.manual.execute({**before, "control_epoch": hub.manual.epoch})
        current = ticket(hub)
        assert hub.manual.status()["writer"]["held_by_client"]
        assert not hub.start_call(brief="no expansion")["ok"]
    for forged in (None, "request-id", "0"*64):
        with as_writer(forged), pytest.raises(ControlDenied):
            hub.manual.execute(current)
    with as_writer(token):
        assert hub.manual.execute(current)["ok"]
        old = ticket(hub)
        hub.writers.update(dict(operation="release", control_epoch=hub.manual.epoch))
    second = acquire(hub)
    with as_writer(token), pytest.raises(ControlDenied):
        hub.manual.execute({"action": "home", "control_epoch": second["control_epoch"]})
    with as_writer(second["writer_token"]):
        with pytest.raises(ControlDenied):
            hub.manual.execute({**old, "control_epoch": second["control_epoch"]})
    assert hub._hid.history == ["tap 30 40 45"]


def test_expiry_and_operator_takeover_retire_every_ticket(hub):
    grant = acquire(hub)
    with as_writer(grant["writer_token"]):
        action = ticket(hub)
        hub.writers.active.deadline = 0
        with pytest.raises(ControlDenied):
            hub.manual.execute(action)
    second = acquire(hub)
    stop = hub.manual.stop()
    assert not hub.writers.active and stop["stopped"]
    with as_writer(second["writer_token"]), pytest.raises(ControlDenied):
        hub.manual.execute({"action": "home", "control_epoch": stop["control_epoch"]})
    hub.manual.rearm(stop["control_epoch"])
    with as_writer(second["writer_token"]), pytest.raises(ControlDenied):
        hub.manual.execute({"action": "home", "control_epoch": hub.manual.epoch})
    assert not hub._hid.history


def test_current_worker_can_act_while_run_id_and_another_client_cannot(hub):
    entered, release = threading.Event(), threading.Event()

    def decide(**kw):
        entered.set()
        assert release.wait(5)
        return BrainReply("offline", "", "", None, [parse_do_line("tap 9 17")], 1)

    brain = Mock(grid_ms=0, early=False, decide=decide)
    with patch("iphone_hub.controller.make_backends", return_value=(brain, None, False)):
        run = hub.start_run("offline", use_jev=False, max_steps=1)
        try:
            assert run["ok"] and entered.wait(3)
            assert hub.manual.status()["busy"]
            for token in (None, run["run_id"]):
                with as_writer(token), pytest.raises(ControlDenied):
                    hub.manual.execute(dict(action="home", control_epoch=hub.manual.epoch))
            assert not hub.start_call(brief="different task")["ok"]
            assert not hub.start_run("other")["ok"]
        finally:
            release.set()
        hub._job_thread.join(5)
    assert not hub.writers.active and hub._hid.history == ["tap 9 17 45"]
    assert hub.manual.execute(ticket(hub))["ok"]


def test_call_can_inject_and_tap_without_holding_the_serial_lock(hub):
    call = hub.start_call(brief="offline", auto_dial=False)
    assert call["ok"]
    token = call["writer_token"]
    assert token not in str(hub.get_audio_status()) and token not in str(hub.get_status())
    entered, resume = threading.Event(), threading.Event()

    def nudge(text):
        entered.set()
        return resume.wait(3)

    def send():
        with as_writer(token):
            return hub.nudge_call("hello")

    assert not hub.nudge_call("other")["ok"]
    with as_writer(call["call_id"]):
        assert not hub.dtmf_call("33")["ok"]
    with patch.object(hub._call, "nudge", nudge), ThreadPoolExecutor(1) as pool:
        pending = pool.submit(send)
        try:
            assert entered.wait(2)
            with pytest.raises(ControlDenied):
                hub.manual.execute(dict(action="home", control_epoch=hub.manual.epoch))
            with as_writer(token):
                assert hub.manual.execute(ticket(hub))["ok"]
        finally:
            resume.set()
        assert pending.result()["ok"]
    with as_writer(token):
        assert hub.stop_call(call_id=call["call_id"])["ok"]
    assert not hub.writers.active
    assert hub._hid.history == ["tap 30 40 45"]


def test_device_close_is_terminal_even_before_hub_close(hub):
    hub.device.close()
    with pytest.raises(RuntimeError, match="closed"):
        hub.device.actuator()
    with pytest.raises(RuntimeError, match="closed"):
        hub.device.claim()


def test_stop_does_not_wait_for_inflight_voice_control(hub):
    call = hub.start_call(brief="offline", auto_dial=False)
    entered, resume = threading.Event(), threading.Event()

    def delayed(_):
        entered.set()
        assert resume.wait(4)
        return True

    def nudge():
        with as_writer(call["writer_token"]):
            return hub.nudge_call("hint")

    owner = hub.writers.active
    with patch.object(hub._call, "nudge", delayed), ThreadPoolExecutor(2) as pool:
        pending = pool.submit(nudge)
        try:
            assert entered.wait(2)
            stop = pool.submit(hub.manual.stop)
            assert stop.result(timeout=1)["stopped"]
            assert owner.revoked.is_set() and not hub._call.writer_ready()
            with as_writer(call["writer_token"]):
                assert not hub.nudge_call("late")["ok"]
        finally:
            resume.set()
        pending.result()


def test_voice_replacement_retires_original_writer_and_blocks_already_observed_input(hub):
    call = hub.start_call(brief="offline", auto_dial=False)
    old = hub._call
    with as_writer(call["writer_token"]):
        proposed = ticket(hub)
        hub._call = Mock(call_id=old.call_id, state="ended")
        with pytest.raises(ControlDenied):
            hub.manual.execute(proposed)
        assert not hub.stop_call(call_id=old.call_id)["ok"]
        assert not old.writer_ready()
        hub._call.stop.assert_not_called()
        assert not hub._hid.history
    hub._call = old


def test_call_can_be_stopped_only_once_while_voice_drains(hub):
    call = hub.start_call(brief="offline", auto_dial=False)
    entered, resume = threading.Event(), threading.Event()

    def delayed(**_):
        entered.set()
        assert resume.wait(4)

    def stop():
        with as_writer(call["writer_token"]):
            return hub.stop_call(call_id=call["call_id"])

    with patch.object(hub._call, "stop", delayed), ThreadPoolExecutor(1) as pool:
        first = pool.submit(stop)
        try:
            assert entered.wait(2)
            assert not stop()["ok"] and hub.writers.active is not None
            with as_writer(call["writer_token"]), pytest.raises(ControlDenied):
                hub.manual.frame()
            assert not hub.start_run("not yet")["ok"]
        finally:
            resume.set()
        assert first.result()["ok"] and hub.writers.active is None


def test_admission_denies_overlapping_unowned_mutations(hub):
    with hub.lease.mutation():
        with pytest.raises(ControlDenied), hub.lease.mutation():
            pass
        with pytest.raises(ControlDenied):
            hub.manual.execute(ticket(hub))
    with hub.manual.reserve():
        with pytest.raises(ControlDenied), hub.lease.mutation():
            pass


@pytest.mark.parametrize("change", ["ble", "hfp", "airplay", "reconnect"])
def test_device_change_revokes_call_and_association(hub, change):
    phone = {"selected_address": "A", "hfp_link_ready": True, "pipewire_ok": True}
    with patch.object(hub.audio, "inspect_hfp", return_value=phone):
        seen = ticket(hub)
        hub.manual.confirm_device(seen["control_epoch"], seen["frame_id"])
    call = hub.start_call(brief="offline", auto_dial=False)
    owner = hub.writers.active
    with as_writer(call["writer_token"]):
        planned = ticket(hub)
        if change == "ble":
            hub.links.ble({**hub._hid.status_info(), "connection_id": 9})
        elif change == "hfp":
            hub.links.hfp({**phone, "selected_address": "B"})
        elif change == "airplay":
            hub.links.screen_status(dict(airplay_connected=True, has_frame=True, frame_generation="2"))
        else:
            hub._hid.ser = object()
            hub.manual.hid_status()
        assert owner.revoked.is_set() and not hub._call.writer_ready()
        assert hub.manual.epoch != planned["control_epoch"]
        with pytest.raises(ControlDenied):
            hub.manual.execute(planned)
        assert not hub._hid.history
        with hub._job_lock, pytest.raises(ControlDenied):
            hub.links.require_locked()


def test_unconfirmed_auto_dial_never_starts_audio_or_planner(hub):
    hub.mock = False
    hub.cfg.openai_api_key = "offline"
    with patch("iphone_hub.controller.VoiceCallSession") as session, patch.object(hub, "start_run") as run:
        result = hub.start_call(brief="offline", target="offline")
        assert not result["ok"] and "association" in result["error"]
        assert not hub.writers.active and not hub._hid.history
        session.assert_not_called()
        run.assert_not_called()
    hub.mock = True


def test_signed_frame_a_never_borrows_check_ticket_b(hub):
    from iphone_hub.task_device import TaskDevice

    grant = acquire(hub)
    owner = hub.writers.active
    device = TaskDevice(hub, owner)
    a = device.grab()
    b = device.grab()
    assert a.source.frame_id != b.source.frame_id
    assert not device.grab_for_check(80).source.frame_id
    with patch.object(hub.manual, "execute", wraps=hub.manual.execute) as execute:
        assert device.submit("tap", (1, 2), a, lambda: None)["ok"]
    assert execute.call_args.args[0]["frame_id"] == a.source.frame_id
    for frame in (a, b):
        with pytest.raises(ControlDenied):
            device.submit("tap", (3, 4), frame, lambda: None)
    saved = device.grab()
    with as_writer(grant["writer_token"]):
        hub.writers.update(dict(control_epoch=owner.epoch, operation="release"))
    acquire(hub)
    with pytest.raises(ControlDenied):
        device.submit("tap", (1, 2), saved, lambda: None)
    assert hub._hid.history == ["tap 1 2 45"]


def test_exact_cache_rechecks_all_bytes_after_final_status(hub):
    from iphone_hub.task_device import TaskDevice

    acquire(hub)
    device = TaskDevice(hub, hub.writers.active)
    scanned = device.live_jpeg()
    status = hub._hid.status_info

    def price_changed():
        hub._screen._full[101:103, 31:34] = 20  # too small to trip the global MAD threshold
        return status()

    with patch.object(hub._hid, "status_info", price_changed), pytest.raises(ControlDenied, match="JPEG"):
        device.submit("tap", (800, 930), scanned, lambda: None)
    assert not hub._hid.history
    assert device.submit("tap", (800, 930), device.live_jpeg(), lambda: None)["ok"]


@pytest.mark.parametrize("changed", [False, True])
def test_conditional_type_and_enter_require_distinct_observations(hub, changed):
    from iphone_hub.live_brain import actions

    def typed(text):
        if changed:
            hub._screen._full.fill(30)
        return MockHID.type_text(hub._hid, text)

    plan = actions({"action": "sequence", "steps": [
        {"action": "tap", "x": 20, "y": 20, "label": "Search field"}, {"action": "wait_keyboard"},
        {"action": "type", "text": "hello"}, {"action": "key", "text": "enter"},
    ]})
    brain = Mock(grid_ms=0, early=False)
    brain.decide.return_value = BrainReply("offline", "", "", None, plan, 1)
    original = hub._hid.tap

    def tap(*args):
        hub._screen._full[110:] = 250
        return original(*args)

    with patch("iphone_hub.controller.make_backends", return_value=(brain, None, False)), \
            patch.object(hub._hid, "tap", tap), patch.object(hub._hid, "type_text", typed), \
            patch.object(hub.manual, "execute", wraps=hub.manual.execute) as submit:
        assert hub.start_run("offline", use_jev=False, max_steps=3)["ok"]
        hub._job_thread.join(6)
        assert not hub._job_thread.is_alive()
    inputs = [c.args[0] for c in submit.call_args_list]
    assert [item["action"] for item in inputs] == ["tap", "type"] + ([] if changed else ["key"])
    assert len({item["frame_id"] for item in inputs}) == len(inputs)
    summary = hub._job_state["summary"]
    assert "hello" not in str(summary["writes"])
    assert summary["partial"] is changed
    if changed:
        assert summary["outcome"] == "partial" and summary["status"] == "interrupted"
        assert brain.decide.call_count > 1  # a repeated proposal, never a repeated action


def test_failed_grant_delivery_cannot_strand_or_cancel_a_new_writer(hub):
    first = acquire(hub)
    hub.writers.delivery_failed(first["writer_token"])
    assert not hub.writers.active
    second = acquire(hub)
    hub.writers.delivery_failed(first["writer_token"])
    with as_writer(second["writer_token"]):
        assert hub.manual.execute(ticket(hub))["ok"]
        hub.writers.update(dict(operation="release", control_epoch=hub.manual.epoch))
    call = hub.start_call(brief="offline", auto_dial=False)
    hub.writers.delivery_failed(call["writer_token"])
    assert not hub.writers.active and not hub._call.writer_ready()


@pytest.mark.parametrize("plan,first", [
    (["tap 500 500 twice"], "tap"),
    (["type hello", "key enter"], "type"),
    (["open Notes"], "home"),
])
def test_new_ticket_on_a_frozen_producer_sample_cannot_continue_a_batch(hub, plan, first):
    from iphone_hub.uitree import UITree

    frozen = hub._screen.grab()
    brain = Mock(early=False)
    brain.decide.return_value = BrainReply("offline", "", "", None, [parse_do_line(a) for a in plan], 1)
    builder = Mock()
    builder.build.return_value = UITree(80, 160)
    with patch.object(hub._screen, "grab", return_value=frozen), \
            patch.object(hub._screen, "live_jpeg", return_value=frozen.source), \
            patch.object(hub, "_get_tree_builder", return_value=builder), \
            patch("iphone_hub.controller.make_backends", return_value=(brain, None, True)):
        assert hub.start_run("offline", use_jev=False, max_steps=2)["ok"]
        hub._job_thread.join(5)
        assert not hub._job_thread.is_alive()
    result = hub._job_state["summary"]
    assert result["status"] == "interrupted" and result["partial"]
    assert result["outcome"] == "partial" and result["observation"] == "interrupted"
    assert [(w["action"], w["outcome"]) for w in result["writes"]] == [(first, "sent")]
    assert len(hub._hid.history) == 1 and brain.decide.call_count == 1


def test_task_status_waits_for_a_poll_while_observer_status_is_nonblocking(hub):
    from iphone_hub.task_device import TaskDevice

    acquire(hub)
    task = TaskDevice(hub, hub.writers.active)
    attempted = threading.Event()
    lock = threading.Lock()

    class Serial:
        def acquire(self, **kw):
            attempted.set()
            return lock.acquire(**kw)

        def release(self):
            lock.release()

    with patch.object(hub.manual, "_serial", Serial()), ThreadPoolExecutor(1) as pool:
        with lock:
            assert hub.manual.hid_status()["busy"]
            attempted.clear()
            status = pool.submit(task.status_info)
            assert attempted.wait(2)
        assert status.result(3)["ble_connected"]
    assert hub._hid.history == []


def test_frame_failure_on_disconnect_revokes_writer_without_a_status_poll(hub):
    grant = acquire(hub)
    with as_writer(grant["writer_token"]):
        ticket(hub)
        with patch.object(hub._screen, "status", return_value={"airplay_connected": False}), \
                pytest.raises(ControlDenied):
            hub.manual.frame()
        assert not hub.writers.active
        with pytest.raises(ControlDenied):
            hub.manual.execute({"action": "home", "control_epoch": hub.manual.epoch})
    assert not hub._hid.history


@pytest.mark.parametrize("failed", [False, True])
def test_late_observer_cannot_retire_replacement_writer_or_tickets(hub, failed):
    from dataclasses import replace

    entered, release = threading.Event(), threading.Event()
    original = hub._screen.live_jpeg

    def delayed():
        entered.set()
        assert release.wait(5)
        if failed:
            raise OSError("old stream")
        return replace(original(), generation="77")

    with ThreadPoolExecutor(1) as pool:
        try:
            with patch.object(hub._screen, "live_jpeg", side_effect=delayed):
                observer = pool.submit(hub.manual.frame, "observer")
                assert entered.wait(2)
            grant = acquire(hub)
            with as_writer(grant["writer_token"]):
                action = ticket(hub)
        finally:
            release.set()
        with pytest.raises(ControlDenied):
            observer.result(2)
    with as_writer(grant["writer_token"]):
        assert hub.manual.execute(action)["ok"]
    assert len(hub._hid.history) == 1
