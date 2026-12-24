"""Offline Step A receiver and HID admission checks, without an OCR engine or a phone."""

import base64
import json
import os
import time
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from iphone_hub import manual_control, screen
from iphone_hub.config import Config
from iphone_hub.controller import HubController
from iphone_hub.hid import HIDResult, MockHID
from iphone_hub.manual_control import ControlDenied
from iphone_hub.screen import UxPlayScreen, encode_jpeg


@pytest.fixture
def rig(tmp_path, monkeypatch):
    # Producer timestamps and settle/lease deadlines can advance independently
    # of the pytest process. This still uses real UxPlay JPEG reads and fencing.
    clock = SimpleNamespace(elapsed=0.0)
    start = time.time_ns()
    clock.sleep = lambda s: setattr(clock, "elapsed", clock.elapsed + s)
    clock.time_ns = lambda: start + round(clock.elapsed * 1e9)
    clock.perf_counter = lambda: clock.elapsed
    clock.monotonic_ns = lambda: round(clock.elapsed * 1e9)
    monkeypatch.setattr(manual_control, "time", clock)
    monkeypatch.setattr(screen, "time", clock)
    source = UxPlayScreen.__new__(UxPlayScreen)
    source._proc, source._owns_proc = None, False
    source.shm_dir, source.frame_glob, source.airplay_name = tmp_path, "frame_*.jpg", "mock"
    source._airplay_connected = Mock(return_value=True)
    source._external_running = Mock(return_value=True)
    path = tmp_path / "frame_000001.jpg"

    def publish(value, *, age=0, shape=(512, 256), top=None, size=None):
        pixels = np.full((*shape, 3), value, dtype=np.uint8)
        if top is not None:
            pixels[:16] = top
        raw = encode_jpeg(pixels)
        if size is not None:
            # Add valid COM segments without altering the decoded page.
            n = size - len(raw)
            while n:
                block = min(n, 60000)
                assert block >= 4
                raw = raw[:2] + b"\xff\xfe" + (block - 2).to_bytes(2, "big") + bytes(block - 4) + raw[2:]
                n -= block
        clock.sleep(0.002)
        path.write_bytes(raw)
        stamp = clock.time_ns() - round(age * 1e9)
        os.utime(path, ns=(stamp, stamp))
        return raw

    publish(30)
    hub = HubController(Config(runs_dir=tmp_path), screen=source, hid=MockHID(), mock=True)
    hub._get_tree_builder = Mock(side_effect=AssertionError("OCR is not part of observation"))
    yield hub, publish, clock
    hub._get_tree_builder.assert_not_called()
    hub.close()


def ids(hub):
    _, headers = hub.manual.frame()
    return {"frame_id": headers["X-Frame-Id"], "control_epoch": headers["X-Control-Epoch"]}


def after(hub, callback, *, method="swipe"):
    original = getattr(hub._hid, method)

    def dispatch(*args):
        res = original(*args)
        callback()
        return res

    setattr(hub._hid, method, dispatch)


@pytest.mark.parametrize(("action", "kwargs"), [
    ("tap", {"x": 110, "y": 555}),
    ("swipe", {"x1": 500, "x2": 500, "y1": 750, "y2": 250}),
    ("pinch", {"cx": 500, "cy": 500, "r1": 20, "r2": 40}),
    ("type", {"text": "你好😀"}),
    ("home", {}),
])
def test_settled_native_jpeg_and_single_use_ticket(rig, action, kwargs):
    hub, publish, clock = rig
    command = {"action": action, "return_screen": True, **ids(hub), **kwargs}
    if action == "home":
        del command["frame_id"]
        publish(0)  # Home remains legal when the screen is initially dark.
    captured = []

    def update():
        # The producer may redraw immediately, before the serial ACK arrives.
        captured.append((publish(140), clock.time_ns()))

    after(hub, update, method="type_text" if action == "type" else action)
    reply = hub.manual.execute(command)
    obs = reply["screen"]
    assert reply["ok"] and not reply["outcome_unknown"] and obs["status"] == "ready"
    assert len(captured) == 1 and obs["captured_ns"] == captured[0][1]
    assert base64.b64decode(obs["jpeg_base64"]) == captured[0][0]
    assert (obs["width"], obs["height"]) == (256, 512)
    assert 320 <= obs["age_ms"] <= 500  # One new VFR frame, not two.
    assert obs["frame_id"] != command.get("frame_id")
    assert set(hub.manual._tickets) == {obs["frame_id"]}
    clock.sleep(12)
    publish(140)
    tap = dict(action="tap", x=10, y=100, control_epoch=obs["control_epoch"], frame_id=obs["frame_id"])
    ack = hub.manual.execute(tap)
    assert ack["ok"] and ack["action"] == "tap" and not ack["outcome_unknown"]
    assert ack["outcome"] == "sent" and ack["observation"] == "not_attempted"
    with pytest.raises(ControlDenied):
        hub.manual.execute(tap)


@pytest.mark.parametrize("fault", [
    "black", "stale", "future", "rotation", "lost", "reconnect", "stopped", "no_new_vfr", "animated", "oversize",
])
def test_screen_failure_cannot_undo_or_repeat_an_ack(rig, fault):
    hub, publish, _ = rig
    command = dict(**ids(hub), action="tap", x=200, y=550, return_screen=True)

    def fault_after_dispatch():
        if fault == "black":
            publish(0)
        elif fault == "stale":
            publish(140, age=3.01)
        elif fault == "future":
            publish(140, age=-0.1)
        elif fault == "rotation":
            publish(140, shape=(256, 512))
        elif fault in ("lost", "reconnect"):
            hub._screen._airplay_connected.return_value = False
            if fault == "reconnect":
                hub._screen.status()
                hub._screen._airplay_connected.return_value = True
                publish(140)
        elif fault == "stopped":
            hub.manual.stop()
            publish(140)
        elif fault == "animated":
            ticks = iter([120, 80] * 30)
            hub._screen._airplay_connected.side_effect = lambda *_: bool(publish(next(ticks)))
        elif fault == "oversize":
            publish(160, size=manual_control._MAX_RAW_BYTES + 1)

    after(hub, fault_after_dispatch, method="tap")
    reply = hub.manual.execute(command)
    assert reply["ok"] and not reply["outcome_unknown"]
    assert reply["screen"].keys() == {"status"} and reply["screen"]["status"] != "ready"
    assert reply["outcome"] == "sent" and reply["observation"] == reply["screen"]["status"]
    if fault in ("no_new_vfr", "animated"):
        assert reply["screen"]["status"] == "timeout"
    assert not hub.manual._tickets and len(hub._hid.history) == 1


@pytest.mark.parametrize("result", [
    HIDResult(False, "secret", "secret", 12),
    HIDResult(True, "secret", "secret", 12, outcome_unknown=True),
    TimeoutError("secret"),
])
@pytest.mark.parametrize("list_request", [False, True])
def test_rejected_or_ambiguous_never_observed_or_retried(rig, result, list_request):
    hub, _, _ = rig
    hub._hid.swipe = Mock(side_effect=[result])
    if list_request:
        reply = hub.manual.read_list(ids(hub))
        assert not reply["swipes"] and reply["final"] is None and reply["pages"] == 1
    else:
        reply = hub.manual.execute(dict(**ids(hub), action="swipe", x1=500, y1=750, x2=500, y2=250,
                                        return_screen=True))
        assert reply["screen"] == {"status": "not_attempted"}
    assert reply["outcome_unknown"] is (isinstance(result, TimeoutError) or result.outcome_unknown)
    assert not reply["ok"] and "secret" not in str(reply)
    assert not hub.manual._tickets and hub._hid.swipe.call_count == 1


@pytest.mark.parametrize(("values", "reason", "pages", "index"), [
    ([80, 140, 220], "max_pages", 4, 3),
    ([80, 80], "unchanged", 2, 1),
    ([80, 140, 30], "duplicate", 3, 0),
    ([30], "unchanged", 1, 0),
])
def test_list_keeps_first_seen_order_but_tickets_exact_last_sample(rig, values, reason, pages, index):
    hub, publish, _ = rig
    seq = iter(values)
    captures = [hub.manual.frame()[0]]
    after(hub, lambda: captures.append(publish(next(seq), top=220)))
    response = hub.manual.read_list({**ids(hub), "direction": "down"})
    assert response["ok"] and response["reason"] == reason and response["pages"] == pages
    assert response["swipes"] == len(values)
    assert hub._hid.history == ["swipe 500 250 500 750 260"] * len(values)
    actual = [base64.b64decode(f["jpeg_base64"]) for f in response["frames"]]
    expected = captures[:pages]
    expected[index] = captures[-1]
    assert actual == expected
    final = response["final"]
    assert final["index"] == index and final["captured_ns"] == response["frames"][index]["captured_ns"]
    assert set(hub.manual._tickets) == {final["frame_id"]}
    assert all("frame_id" not in f for f in response["frames"])


@pytest.mark.parametrize(("size", "pages", "reason"), [
    (350 * 1024, 4, "max_pages"), (350 * 1024 + 1, 3, "byte_limit"), (700 * 1024, 2, "byte_limit"),
])
def test_list_encoded_response_budget(rig, size, pages, reason):
    hub, publish, _ = rig
    publish(30, size=size)
    values = iter([80, 140, 220])
    after(hub, lambda: publish(next(values), size=size))
    reply = hub.manual.read_list(ids(hub))
    assert reply["pages"] == pages and reply["reason"] == reason
    assert len(json.dumps(reply).encode()) < 2 * 1024**2
    assert reply["swipes"] == len(hub._hid.history) == (1 if pages == 2 else 3)
    if reason == "byte_limit":
        assert not reply["ok"] and reply["final"] is None and not hub.manual._tickets


@pytest.mark.parametrize("fault", ["stop", "deadline", "lease_release", "cancelled", "black", "disconnect",
                                   "ble", "orientation", "changed", "expired"])
def test_no_tail_swipe_or_stale_ticket_after_a_partial_list(rig, fault):
    hub, publish, clock = rig
    lease = hub.lease.update(dict(operation="acquire", control_epoch=hub.manual.epoch, allow_list=True))
    command = dict(**ids(hub), lease_id=lease["lease_id"])
    original = hub._hid.status_info

    def probe():
        if hub._hid.history:
            if fault == "deadline":
                clock.sleep(8.0)
            elif fault == "ble":
                hub._hid.ble_connected = False
            elif fault == "orientation":
                hub._hid.orient = 1
            elif fault == "changed":
                publish(225)
        return original()

    hub._hid.status_info = probe

    def change():
        assert hub.manual.status()["busy"]  # Status cannot wait behind a batch.
        publish(80)
        if fault == "stop":
            hub.manual.stop()
        elif fault == "lease_release":
            hub.lease.update(dict(operation="release", control_epoch=command["control_epoch"],
                                  lease_id=command["lease_id"]))
        elif fault == "expired":
            hub.lease._deadline_ns = 0
        elif fault == "black":
            publish(0)
        elif fault == "disconnect":
            hub._screen._airplay_connected.return_value = False

    after(hub, change)
    reply = hub.manual.read_list(command, cancelled=lambda: fault == "cancelled" and bool(hub._hid.history))
    assert reply["swipes"] == len(hub._hid.history) == 1
    assert not reply["ok"] and not reply["outcome_unknown"] and reply["final"] is None
    assert not hub.manual._tickets


@pytest.mark.parametrize("bad", [
    {"max_pages": True}, {"max_pages": 0}, {"max_pages": 5}, {"max_pages": 1.0}, {"direction": "left"},
    {"direction": None}, {"allow_list": True}, {"x": 500}, {"frame_id": None}, {"lease_id": 1},
])
def test_no_arbitrary_swipe_or_inline_authorization(rig, bad):
    hub, _, _ = rig
    with pytest.raises(ValueError):
        hub.manual.read_list({**ids(hub), **bad})
    assert not hub._hid.history


def test_generation_jump_at_last_cancellation_check(rig):
    hub, publish, _ = rig
    body = ids(hub)
    before = hub._hid.status_info
    probed = False

    def probe():
        nonlocal probed
        probed = True
        return before()

    def interrupt():
        if probed:
            hub._screen._airplay_connected.return_value = False
            hub._screen.status()
            hub._screen._airplay_connected.return_value = True
            publish(30)
        return False

    hub._hid.status_info = probe
    reply = hub.manual.read_list(body, cancelled=interrupt)
    assert reply["reason"] == "interrupted" and reply["final"] is None and not hub._hid.history


def test_list_deadline_checked_before_ticket_publication(rig, monkeypatch):
    hub, _, clock = rig
    original = hub.manual._image

    def slow_encode(frame):
        clock.sleep(8.1)
        return original(frame)

    monkeypatch.setattr(hub.manual, "_image", slow_encode)
    result = hub.manual.read_list(dict(**ids(hub), max_pages=1))
    assert result["reason"] == "deadline" and not result["ok"] and result["final"] is None
    assert not hub.manual._tickets and not hub._hid.history
