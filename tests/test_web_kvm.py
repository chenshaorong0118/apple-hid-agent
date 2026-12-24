"""Offline loopback Web KVM, shared admission and interruption tests. No hardware or model."""

import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.client import HTTPConnection
from unittest.mock import Mock, patch

import numpy as np
import pytest

from iphone_hub import manual_control
from iphone_hub.config import Config
from iphone_hub.controller import HubController
from iphone_hub.hid import HIDResult, MockHID
from iphone_hub.manual_control import ControlDenied
from iphone_hub.screen import MockScreen, UxPlayScreen, encode_jpeg, jpeg_dimensions
from iphone_hub.server import create_server


@pytest.fixture
def hub():
    screen = MockScreen.__new__(MockScreen)
    screen._full = np.full((80, 48, 3), 144, dtype=np.uint8)
    controller = HubController(Config(audio_mode="bluetooth"), hid=MockHID(), screen=screen, mock=True)
    yield controller
    controller.close()


@contextmanager
def serving(hub, *, operator=False):
    with create_server(hub, port=0) as server:
        worker = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        worker.start()

        def request(path, body=None, **headers):
            conn = HTTPConnection(*server.server_address, timeout=3)
            try:
                if isinstance(body, dict):
                    body = json.dumps(body)
                conn.request("GET" if body is None else "POST", path, body,
                             {"Content-Type": "application/json", **headers})
                res = conn.getresponse()
                raw = res.read()
                data = json.loads(raw) if res.headers.get_content_type() == "application/json" else raw
                return res.status, res.headers, data
            finally:
                conn.close()

        try:
            yield (request, server.rearm_token.decode("ascii")) if operator else request
        finally:
            server.shutdown()
            worker.join(2)


def ticket(headers):
    return {"control_epoch": headers["X-Control-Epoch"], "frame_id": headers["X-Frame-Id"]}


def tap(hub):
    _, headers = hub.manual.frame()
    return {**ticket(headers), "action": "tap", "x": 400, "y": 500}


def receiver(hub, tmp_path):
    screen = UxPlayScreen.__new__(UxPlayScreen)
    screen.shm_dir = tmp_path
    screen.frame_glob = "frame_*.jpg"
    screen.airplay_name = "Mock"
    screen._proc = None
    screen._owns_proc = False
    screen._external_running = Mock(return_value=True)
    screen._airplay_connected = Mock(return_value=True)
    hub._screen = screen
    jpg = encode_jpeg(np.full((80, 48, 3), 144, dtype=np.uint8))
    path = tmp_path / "frame_000001.jpg"

    def publish(age_s=0, *, raw=None):
        path.write_bytes(jpg if raw is None else raw)
        mt = time.time_ns() - int(age_s * 1e9)
        os.utime(path, ns=(mt, mt))

    publish()
    return screen, publish


def test_only_operator_can_rearm_current_stop(hub):
    from iphone_hub.daemon_client import MCPDaemon

    hub.cfg.web_api_token = "web-only"
    auth = {"Authorization": "Bearer web-only"}
    with serving(hub, operator=True) as (request, expected_secret):
        # Local loopback GET / delivers the per-process operator token; remote Host does not.
        st_html, hdrs, raw_html = request("/", **auth)
        assert st_html == 200 and hdrs["Cache-Control"] == "no-store"
        match = re.search(r'<meta id="hub-operator-token" name="hub-operator-token" content="([^"]+)"', raw_html.decode("utf-8"))
        assert match and match.group(1) == expected_secret
        secret = match.group(1)
        st_lan, _, lan_html = request("/", **auth, Host="lan.example:8765")
        assert st_lan == 200 and secret.encode("ascii") not in lan_html
        stop = request("/api/kvm/stop", {}, **auth)[2]
        assert stop["stopped"] and not stop["abort_inflight"]
        assert secret not in str(stop)
        path = "/api/kvm/rearm"
        current = {"control_epoch": stop["control_epoch"]}
        payload = {**current, "operator_token": secret}
        with pytest.raises(ValueError):
            MCPDaemon(hub.cfg).request(path, payload)
        assert request(path, current, **auth)[0] == 403
        assert request(path, {**current, "operator_token": "web-only"}, **auth)[0] == 403
        assert request(path, payload, **auth, Origin="https://invalid.example")[0] == 403
        assert request(path, payload, **auth, Host="invalid.example")[0] == 403
        assert request(path, {**payload, "control_epoch": "f" * 32}, **auth)[0] == 409
        for route in ("/api/status", "/api/kvm/status"):
            data = request(route, **auth)[2]
            assert data["stopped"] and not data["ready"] and secret not in str(data)
        headers = request("/api/kvm/frame", **auth)[1]
        old = {**ticket(headers), "action": "enter"}
        assert request("/api/kvm/input", old, **auth)[0] == 409
        code, _, armed = request(path, payload, **auth)
        assert code == 200 and armed["ok"] and not armed["stopped"]
        assert secret not in str(armed) and armed["control_epoch"] != current["control_epoch"]
        assert request(path, payload, **auth)[0] == 409
        assert request("/api/kvm/input", {**old, "control_epoch": armed["control_epoch"]}, **auth)[0] == 409
        assert not hub._hid.history
        assert request("/api/kvm/input", tap(hub), **auth)[0] == 200


def test_web_kvm_without_model_key(hub):
    assert not hub.cfg.openai_api_key
    with serving(hub) as request, patch.object(hub, "start_run", side_effect=AssertionError), \
            patch.object(hub, "get_audio_status", side_effect=AssertionError):
        status, _, data = request("/api/kvm/status")
        assert status == 200 and data["ready"] and data["ble_connected"]
        assert set(data) == {"ok", "screen", "busy", "ready", "ble_connected", "control_epoch",
                             "stopped", "abort_inflight", "needs_observation", "control_capabilities"}
        assert data["stopped"] is False and data["abort_inflight"] is False
        assert set(data["screen"]) == {"ready", "connected", "age_ms", "generation", "state"}
        for action in [
            dict(action="tap", x=0, y=1000),
            dict(action="swipe", x1=100, y1=300, x2=900, y2=500, ms=350),
            dict(action="pinch", cx=500, cy=30, r1=100, r2=500),
            dict(action="type", text=" 中文🎉 "),
        ]:
            status, headers, raw = request("/api/kvm/frame")
            assert status == 200 and headers["Cache-Control"] == "no-store"
            assert headers.get_content_type() == "image/jpeg"
            assert jpeg_dimensions(raw) == (int(headers["X-Frame-Width"]), int(headers["X-Frame-Height"]))
            assert 0 <= int(headers["X-Frame-Age-Ms"]) <= 3000 and headers["X-Frame-Generation"] == "0"
            status, _, result = request("/api/kvm/input", {**action, **ticket(headers)})
            assert status == 200 and result["ok"] and result["action"] == action["action"]
            assert result["outcome"] == "sent" and not result["outcome_unknown"]
            assert result["goal_verification"] == "unverified" and "cmd" not in result
        hub._screen._full.fill(0)
        assert request("/api/kvm/frame")[0] == 409
        assert request("/api/kvm/input", dict(action="home", control_epoch=data["control_epoch"]))[2]["ok"]
    assert hub._hid.history == ["tap 0 1000 45", "swipe 100 300 900 500 350",
                                "pinch 500 30 100 500 360", "w: 中文🎉 ", "home"]


def test_kvm_web_auth_host_origin_and_body(hub):
    with serving(hub) as request:
        assert request("/api/kvm/status", Host="other.invalid")[0] == 403
        assert request("/api/kvm/status", Origin="https://other.invalid")[0] == 403
        assert request("/api/kvm/stop", {}, **{"Sec-Fetch-Site": "cross-site"})[0] == 403
    hub.cfg.web_api_token = "test-only"
    auth = {"Authorization": "Bearer test-only"}
    with serving(hub) as request:
        assert request("/api/kvm/frame")[0] == 401
        assert request("/api/kvm/status?token=test-only")[0] == 403
        assert request("/api/kvm/status", **auth)[0] == 200
        cookie = request("/", **auth)[1]["Set-Cookie"].split(";")[0]
        assert request("/api/kvm/frame", Cookie=cookie)[0] == 200
        assert request("/api/kvm/stop", {}, Cookie=cookie, Origin="null")[0] == 403
        assert request("/api/kvm/input", {}, **auth, **{"Content-Type": "text/plain"})[0] == 415
        assert request("/api/kvm/stop", **auth)[0] == 404
        for body in (b"", b"[]", b'{"x":0,"x":1}', b"{", b" " * 4096 + b"{}", {"extra": 1}):
            assert request("/api/kvm/stop", body, **auth)[0] == 400
    assert not hub._hid.history


@pytest.mark.parametrize("fields", [
    {"x": -1}, {"y": 1001}, {"x": True}, {"x": 1.0}, {"x": "1"}, {"hold_ms": 1001},
    {"frame_id": None}, {"control_epoch": ""}, {"enter": False}, {"action": "key"},
])
def test_strict_tap_schema(hub, fields):
    with pytest.raises(ValueError):
        hub.manual.execute({**tap(hub), **fields})
    assert not hub._hid.history


@pytest.mark.parametrize("bad", [
    dict(action="pinch", cx=90, cy=1, r1=10, r2=91),
    dict(action="pinch", cx=900, cy=200, r1=101, r2=5),
    dict(action="pinch", cx=500, cy=200, r1=0, r2=5),
    dict(action="pinch", cx=500, cy=200, r1=10, r2=5, fingers=5),
    dict(action="swipe", x1=0, y1=0, x2=1000, y2=1000, ms=2001),
    dict(action="swipe", x1=0, y1=0, x2=1000, y2=1000, ms=49),
    dict(action="type", text="abc", enter=True),
])
def test_reject_clipping_extra_actions_or_overrun(hub, bad):
    with pytest.raises(ValueError):
        hub.manual.execute({**ticket(hub.manual.frame()[1]), **bad})
    assert not hub._hid.history


def test_utf16_budget_and_literal_text_no_enter(hub):
    with serving(hub) as request:
        payload = {**ticket(hub.manual.frame()[1]), "action": "type"}
        for text in ["", "a\r", "\n", "x\0y", "\x18", "\x7f", "\t", "\u0085", "\u2028", "\u2029",
                     "\ud800", "😀" * 64 + "a", "中" * 129, None]:
            status, _, result = request("/api/kvm/input", {**payload, "text": text})
            assert status == 400 and not result["ok"]
        assert request("/api/kvm/input", {**payload, "text": "😀" * 64})[2]["ok"]
    assert hub._hid.history == ["w:" + "😀" * 64]


@pytest.fixture
def advance_clock(monkeypatch):
    wall, monotonic = time.time_ns(), time.monotonic_ns()
    elapsed = 0

    def advance(seconds):
        nonlocal elapsed
        elapsed += int(seconds * 1e9)

    monkeypatch.setattr(time, "time_ns", lambda: wall + elapsed)
    monkeypatch.setattr(time, "monotonic_ns", lambda: monotonic + elapsed)
    return advance


def test_read_is_atomic_and_same_fresh_static_file_is_valid(hub, tmp_path):
    screen, publish = receiver(hub, tmp_path)
    screen.latest_jpeg = screen.status = Mock(side_effect=AssertionError("second read"))
    publish(1.5)
    _, headers = hub.manual.frame()
    assert 1500 <= int(headers["X-Frame-Age-Ms"]) < 3000
    command = dict(**ticket(headers), action="tap", x=5, y=10)
    assert hub.manual.execute(command)["ok"]
    assert hub._hid.history == ["tap 5 10 45"]


@pytest.mark.parametrize(("elapsed", "frame_age", "admitted"), [
    (4, 0.8, True),       # VFR refresh of the same page after MCP thinking time.
    (15, 0.8, True),      # The 15 s limit is inclusive.
    (15.001, 0.8, False), # New producer timestamp cannot renew an expired ticket.
    (4, 3, True),         # 1A still permits a live frame up to and including 3 s.
    (4, 3.001, False),    # Recent ticket cannot authorize a stale screenshot.
])
def test_ticket_and_current_producer_frame_have_separate_clocks(
    hub, tmp_path, advance_clock, elapsed, frame_age, admitted,
):
    _, publish = receiver(hub, tmp_path)
    publish(1.5)  # Issued from a fresh but not brand-new frame.
    with serving(hub) as request:
        code, headers, _ = request("/api/kvm/frame")
        assert code == 200 and headers["X-Frame-Age-Ms"] == "1500"
        advance_clock(elapsed)
        publish(frame_age)
        payload = {**ticket(headers), "action": "tap", "x": 400, "y": 500}
        code, _, body = request("/api/kvm/input", payload)
    assert (code, body["ok"]) == ((200, True) if admitted else (409, False))
    assert hub._hid.history == (["tap 400 500 45"] if admitted else [])


@pytest.mark.parametrize(("change", "admitted"), [
    ("status-bar", True), ("caret", True), ("jpeg-reencode", True),
    ("navigation", False), ("app-switch", False), ("large-popup", False),
])
def test_visual_ticket_with_real_jpegs(hub, tmp_path, advance_clock, change, admitted):
    _, publish = receiver(hub, tmp_path)
    y, x = np.indices((640, 288))
    gray = ((y // 12 * 5 + x // 10 * 7) % 120 + 96).astype(np.uint8)
    pixels = np.repeat(gray[:, :, None], 3, axis=2)
    original = encode_jpeg(pixels)
    publish(raw=original)
    payload = dict(**ticket(hub.manual.frame()[1]), action="type", text="中文😀")
    edited = pixels.copy()
    quality = 80
    if change == "status-bar":
        edited[:32, :96] = 240
        edited[:32, 196:] = 32
    elif change == "caret":
        edited[360:391, 126:128] = 20
    elif change == "jpeg-reencode":
        quality = 36
    elif change == "navigation":
        edited[100:] = 40
    elif change == "app-switch":
        edited[:] = 245
    else:
        edited[187:459, 30:258] = 24
    current = encode_jpeg(edited, quality=quality)
    assert current != original
    if change == "status-bar":
        assert np.array_equal(manual_control._visual_thumbnail(original), manual_control._visual_thumbnail(current))
    advance_clock(0.5)
    publish(raw=current)
    if admitted:
        assert hub.manual.execute(payload)["ok"]
        assert hub._hid.history == ["w:中文😀"]
    else:
        with pytest.raises(ControlDenied, match="expired or changed"):
            hub.manual.execute(payload)
        assert not hub._hid.history


@pytest.mark.parametrize(("elapsed", "age"), [(14.8, 0.1), (4, 2.8)])
def test_visual_decode_cannot_cross_the_ticket_or_frame_deadline(hub, tmp_path, advance_clock, monkeypatch, elapsed, age):
    _, publish = receiver(hub, tmp_path)
    command = tap(hub)
    advance_clock(elapsed)
    publish(age)
    thumbnail = manual_control._visual_thumbnail

    def late_verdict(raw):
        advance_clock(0.3)
        return thumbnail(raw)

    monkeypatch.setattr(manual_control, "_visual_thumbnail", late_verdict)
    with pytest.raises(ControlDenied, match="expired or changed"):
        hub.manual.execute(command)
    assert not hub._hid.history


@pytest.mark.parametrize("reason", ["black", "stale", "future", "unknown", "disconnect", "generation"])
def test_invalid_frame_or_new_generation_after_ble_probe(hub, tmp_path, reason):
    screen, publish = receiver(hub, tmp_path)
    command = tap(hub)
    status = hub._hid.status_info

    def slow_ble():
        if reason == "black":
            (tmp_path / "frame_000001.jpg").write_bytes(encode_jpeg(np.zeros((80, 48, 3), dtype=np.uint8)))
        elif reason in {"stale", "future"}:
            publish(4 if reason == "stale" else -1)
        elif reason == "unknown":
            screen._airplay_connected.side_effect = OSError("private")
        else:
            screen._airplay_connected.return_value = False
            if reason == "generation":
                assert not screen.latest_jpeg()
                screen._airplay_connected.return_value = True
                publish()
        return status()

    with patch.object(hub._hid, "status_info", slow_ble), pytest.raises(ControlDenied):
        hub.manual.execute(command)
    if reason != "generation":
        with pytest.raises(ControlDenied):
            hub.manual.frame()
    assert not hub._hid.history


def test_rotation_ble_and_consumed_tickets(hub):
    command = tap(hub)
    hub._screen._full = np.rot90(hub._screen._full)
    with pytest.raises(ControlDenied):
        hub.manual.execute(command)
    with pytest.raises(ControlDenied, match="orientation"):
        hub.manual.execute(tap(hub))
    hub._hid.orient = 1
    old, current = tap(hub), tap(hub)
    assert hub.manual.execute(current)["ok"]
    for item in [old, current]:
        with pytest.raises(ControlDenied):
            hub.manual.execute(item)
    hub._hid.ble_connected = False
    with pytest.raises(ControlDenied, match="BLE"):
        hub.manual.execute(dict(action="home", control_epoch=hub.manual.epoch))
    assert hub._hid.history == ["tap 400 500 45"]


def test_unknown_write_redacted_never_replayed_wait_for_new_sample(hub, tmp_path):
    _, publish = receiver(hub, tmp_path)
    cmd = dict(**ticket(hub.manual.frame()[1]), action="type", text="private")
    result = HIDResult(False, "w:private", "private", 999, outcome_unknown=True)
    with serving(hub) as request, patch.object(hub._hid, "type_text", return_value=result) as write:
        status, _, body = request("/api/kvm/input", cmd)
        assert status == 503 and not body["ok"] and body["outcome_unknown"]
        assert "private" not in str(body)
        assert request("/api/kvm/input", cmd)[0] == 409
        assert request("/api/kvm/frame")[0] == 409
        publish()
        assert request("/api/kvm/frame")[0] == 200
        write.assert_called_once_with("private")


def test_stop_during_probe_prevents_pending_write_and_invalidates_reads(hub):
    entered, release = threading.Event(), threading.Event()
    cmd, older = tap(hub), tap(hub)
    original = hub._hid.status_info

    def delayed():
        entered.set()
        assert release.wait(3)
        return original()

    with ThreadPoolExecutor(1) as pool, patch.object(hub._hid, "status_info", delayed), serving(hub) as request:
        pending = pool.submit(request, "/api/kvm/input", cmd)
        assert entered.wait(2)
        try:
            assert request("/api/kvm/input", older)[0] == 409
            assert not hub.start_run("busy")["ok"]
            assert not hub.execute_hid({"action": "home"})["ok"]
            status, _, stop = request("/api/kvm/stop", {})
            assert status == 200 and stop["control_epoch"] != cmd["control_epoch"]
        finally:
            release.set()
        assert pending.result()[0] == 409
        assert request("/api/kvm/input", older)[0] == 409
        assert request("/api/kvm/input", dict(action="home", control_epoch=cmd["control_epoch"]))[0] == 409
    assert not hub._hid.history


def test_agent_busy_stop_run_and_voice_never_hangs_up(hub):
    call = Mock(call_id="stub")
    hub._call = call
    command = tap(hub)
    hub._job_state["running"] = True
    hub._stop_event = threading.Event()
    with pytest.raises(ControlDenied, match="busy"):
        hub.manual.execute(command)
    with patch.object(hub, "hangup_call_on_device") as hangup:
        result = hub.manual.stop()
        hangup.assert_not_called()
    assert result["run_stop_requested"] and result["voice_stop_requested"] and not result["device_hangup_requested"]
    assert hub._stop_event.is_set()
    call.stop.assert_called_once_with(reason="manual_stop")


def test_stop_fences_old_auto_hangup_and_interrupts_visual_lookup(hub):
    with patch("iphone_hub.server.VoiceCallSession") as session:
        assert hub.start_call(brief="mock", auto_dial=False)["ok"]
        callback = session.call_args.kwargs["on_end_call"]
    hub.manual.stop()
    hub.mock = False
    with patch.object(hub, "_hangup", side_effect=AssertionError):
        callback("late")
    hub.mock = True

    def delayed_target(_frame):
        hub.manual.stop()
        return 500, 840

    with patch("iphone_hub.server.find_red_hangup_button", delayed_target):
        result = hub.hangup_call_on_device()
    assert not result["ok"] and result["hung_up"] is None and not hub._hid.history


def test_known_rejection_is_distinct_from_unknown_and_redacted(hub):
    reply = HIDResult(False, "private", "private", 5)
    with serving(hub) as request, patch.object(hub._hid, "tap", return_value=reply):
        status, _, body = request("/api/kvm/input", tap(hub))
        assert status == 409 and not body["ok"] and not body["outcome_unknown"]
        assert "private" not in str(body)


def test_bounded_tickets_legacy_interlock_and_inflight_preview_retirement(hub):
    first = tap(hub)
    for _ in range(64):
        recent = tap(hub)
    with pytest.raises(ControlDenied):
        hub.manual.execute(first)
    assert hub.execute_hid({"action": "home", "control_epoch": hub.manual.epoch})["ok"]
    with pytest.raises(ControlDenied):
        hub.manual.execute(recent)

    def finish_after_stop():
        hub.manual.stop()
        return old_frame

    old_frame = hub._screen.live_jpeg()
    with patch.object(hub._screen, "live_jpeg", finish_after_stop), pytest.raises(ControlDenied):
        hub.manual.frame()
    assert hub._hid.history == ["home"]


def test_observed_generation_fence_after_same_sample_before_write(hub, tmp_path):
    screen, _ = receiver(hub, tmp_path)
    command = tap(hub)
    old_frame = screen.live_jpeg()

    def another_reader_observed_disconnect():
        screen._airplay_connected.return_value = False
        assert not screen.latest_jpeg()
        return old_frame

    with patch.object(screen, "live_jpeg", another_reader_observed_disconnect), pytest.raises(ControlDenied):
        hub.manual.execute(command)
    assert not hub._hid.history


def test_read_only_lease_blocks_legacy_routes_and_unrestricted_input(hub):
    with serving(hub) as request:
        epoch = request("/api/kvm/status")[2]["control_epoch"]
        code, _, lease = request("/api/kvm/lease", {
            "operation": "acquire", "control_epoch": epoch, "label": "检查菜单", "allow_list": True,
        })
        assert code == 200
        for route in ("/api/status", "/api/kvm/status"):
            code, _, data = request(route)
            assert code == 200 and data["lease"] == {"read_only": True, "label": "检查菜单"}
            assert lease["lease_id"] not in str(data)
        assert request("/api/hid", {"action": "status"})[2]["ok"]
        code, headers, _ = request("/api/kvm/frame")
        assert code == 200
        for action in [
            dict(action="tap", x=100, y=500), dict(action="type", text="input"),
            dict(action="swipe", x1=500, y1=750, x2=500, y2=250),
            dict(action="pinch", cx=500, cy=500, r1=20, r2=200),
        ]:
            assert request("/api/kvm/input", {**action, **ticket(headers)})[0] == 409
        assert request("/api/kvm/input", {"action": "home", "control_epoch": lease["control_epoch"]})[0] == 409
        assert request("/api/hid", {"action": "home"})[2]["ok"] is False
        assert request("/api/hid", {"action": "auto_orient"})[2]["ok"] is False
        assert request("/api/run", {"goal": "blocked"})[0] == 409
        with patch.object(hub, "audio") as audio, patch.object(hub, "test_web_search") as search:
            for endpoint in ("bt-pair", "bt-route", "search-test"):
                assert request("/api/audio/" + endpoint, {"query": "x"} if endpoint == "search-test" else {})[0] == 409
            audio.enable_pairing.assert_not_called()
            audio.ensure_route.assert_not_called()
            search.assert_not_called()
        for endpoint in ("start", "nudge", "dtmf", "open-gate", "stop", "hangup"):
            payload = {"start": {"brief": "blocked"}, "nudge": {"text": "blocked"}, "dtmf": {"digits": "1"},
                       "stop": {"hangup_device": True}}.get(endpoint, {})
            result = request("/api/call/" + endpoint, payload)[2]
            assert not result["ok"] and result["read_only"] is True
        assert not hub._hid.history
        assert request("/api/kvm/stop", {})[2]["device_hangup_requested"] is False
        assert "lease" not in request("/api/status")[2]


@pytest.mark.parametrize("text", ["hello\nworld", "\r", "a\0b", "\t", "\x85", "\u2028", "\u2029",
                                  "\ud800", "😀" * 65, "中" * 400, None])
def test_legacy_type_rejects_invalid_text_before_writing(hub, text):
    with serving(hub) as request, patch.object(hub._hid, "type_text") as write, patch.object(hub._hid, "key") as key:
        result = request("/api/hid", {**ticket(request("/api/kvm/frame")[1]), "action": "type", "text": text, "enter": True})[2]
        assert not result["ok"] and "single-line" in result["error"]
        write.assert_not_called()
        key.assert_not_called()


@pytest.mark.parametrize("interrupt", [None, "generation", "stop"])
def test_legacy_type_separate_enter(hub, interrupt):
    write = hub._hid.type_text

    def type_text(text):
        result = write(text)
        if interrupt == "stop":
            hub.manual.stop()
        elif interrupt == "generation":
            hub._screen.status = Mock(return_value={**hub._screen.status(), "frame_generation": "1"})
        return result

    with serving(hub) as request, patch.object(hub._hid, "type_text", type_text):
        result = request("/api/hid", {**ticket(request("/api/kvm/frame")[1]), "action": "type", "text": "hello", "enter": True})[2]
        assert result["ok"] is (interrupt is None)
        assert hub._hid.history == (["w:hello"] if interrupt else ["w:hello", "key enter"])


def test_preview_pool_is_bounded_and_cannot_evict_control(hub):
    with serving(hub) as request:
        def observe(**headers):
            return ticket(request("/api/kvm/frame", **headers)[1])

        control = observe()
        previews = [observe(**{"X-Ticket-Pool": "web"}) for _ in range(72)]
        with pytest.raises(ControlDenied):
            hub.manual.execute({**previews[0], "action": "enter"})
        assert hub.manual.execute({**control, "action": "enter"})["ok"]
        with pytest.raises(ControlDenied):
            hub.manual.execute({**previews[-1], "action": "enter"})
        for stop in (False, True):
            pair = [observe(), observe(**{"X-Ticket-Pool": "web"})]
            if stop:
                hub.manual.stop()
            else:
                assert hub.manual.execute({**pair[1], "action": "hold", "x": 10, "y": 20, "ms": 2000})["ok"]
            for old in pair:
                with pytest.raises(ControlDenied, match="consumed"):
                    hub.manual.execute({**old, "control_epoch": hub.manual.epoch, "action": "enter"})


@pytest.mark.parametrize("bad", [
    {"action": "hold", "x": 1, "y": 1, "ms": ms} for ms in (9, 2001, True, 10.0, None)
] + [{"action": "enter", "combo": "tab"}, {"action": "key", "combo": "tab"},
     {"action": "orient", "value": 4}, {"action": "spotlight", "combo": "other"}])
def test_strict_console_commands(hub, bad):
    with pytest.raises(ValueError):
        hub.manual.execute({**ticket(hub.manual.frame()[1]), **bad})
    assert not hub._hid.history


def test_console_shortcuts_require_a_fresh_displayed_frame(hub):
    with serving(hub) as request:
        epoch = request("/api/status")[2]["control_epoch"]
        for command in [
            {"action": "home"}, {"action": "back"}, {"action": "spotlight"}, {"action": "enter"},
            {"action": "backspace"}, {"action": "clear"}, {"action": "orient", "value": 1},
            {"action": "auto_orient"}, {"action": "hold", "x": 0, "y": 1000, "ms": 10},
        ]:
            headers = request("/api/kvm/frame", **{"X-Ticket-Pool": "web"})[1]
            assert headers["X-Control-Epoch"] == epoch
            payload = {**ticket(headers), **command}
            assert request("/api/kvm/input", payload)[2]["ok"]
            assert request("/api/kvm/input", payload)[0] == 409
        assert hub._hid.orient == 0
        assert len(hub._hid.history) == 10
        assert hub._hid.history[2:7] == ["key cmd+space", "key enter", "key backspace", "key cmd+a", "key backspace"]


@pytest.mark.parametrize("operation", [
    {"action": "tap", "x": 20, "y": 400}, {"action": "type", "text": "private"},
    {"action": "hold", "x": 20, "y": 400, "ms": 100}, {"action": "key", "combo": "enter"},
    {"action": "clear"}, {"action": "back"}, {"action": "orient", "value": 0}, {"action": "auto_orient"},
    {"action": "home"},
])
def test_legacy_migration_no_hidden_frame_capture_or_replay(hub, operation):
    with serving(hub) as request:
        with patch.object(hub._screen, "live_jpeg", side_effect=AssertionError) as grab:
            status, _, reply = request("/api/hid", operation)
            assert status == 400 and reply["code"] == "observation_required"
            assert reply["outcome"] == "rejected" and "private" not in str(reply)
            grab.assert_not_called()
            assert not hub._hid.history
        ids = ticket(request("/api/kvm/frame")[1])
        payload = {**operation, **ids}
        if operation["action"] != "home":
            assert request("/api/hid", {**operation, "control_epoch": ids["control_epoch"]})[2]["code"] == "observation_required"
        assert request("/api/hid", payload)[2]["outcome"] == "sent"
        history = list(hub._hid.history)
        assert request("/api/hid", payload)[2]["outcome"] == "rejected"
        assert request("/api/kvm/input", {**ids, "action": "back"})[0] == 409
        assert hub._hid.history == history


def test_all_post_routes_check_origin_auth_and_types(hub):
    hub.cfg.web_api_token = "offline"
    auth = {"Authorization": "Bearer offline"}
    with serving(hub) as request:
        for endpoint, data in (
            ("/api/hid", {"action": "home", "control_epoch": hub.manual.epoch, "extra": True}),
            ("/api/run", {"goal": "go", "max_steps": True}),
            ("/api/stop", {"run_id": 1}), ("/api/audio/bt-pair", {"timeout_s": -1}),
            ("/api/call/start", {"brief": "x", "auto_dial": "false"}),
            ("/api/call/stop", {"hangup_device": 1}), ("/api/call/hangup", {"force": True}),
            ("/api/call/dtmf", {"digits": "a\n!"}), ("/api/call/nudge", {"text": None}),
        ):
            assert request(endpoint + "?token=offline", b"")[0] == 403
            assert request(endpoint, b"", Host="other.invalid", **auth)[0] == 403
            assert request(endpoint, b"", **auth, **{"Sec-Fetch-Site": "cross-site"})[0] == 403
            for body in (b'{"a":1,"a":1}', b'{"a":NaN}', b'[]', data):
                assert request(endpoint, body, **auth)[0] == 400
            assert request(endpoint, b"", **auth, **{"Content-Length": "17000"})[0] == 400
        assert not hub._hid.history and not hub._job_state["running"] and hub._call is None


def test_operator_confirms_only_the_live_displayed_set_of_connections(hub):
    from iphone_hub.daemon_client import MCPDaemon

    phone = {"pipewire_ok": True, "hfp_link_ready": True, "selected_address": "phone"}
    hub.cfg.web_api_token = "web-only"
    auth = {"Authorization": "Bearer web-only"}
    path = "/api/kvm/confirm-device"
    with serving(hub, operator=True) as (request, secret), patch.object(hub.audio, "inspect_hfp", return_value=phone):
        for endpoint in ("/api/status", "/api/kvm/status"):
            assert request(endpoint, **auth)[2]["control_capabilities"]["operator_device_confirmation"] is True
        original = ticket(request("/api/kvm/frame", **auth)[1])
        payload = {**original, "operator_token": secret}
        assert not request("/api/status", **auth)[2]["device_association"]["operator_confirmed"]
        assert request(path, {**original, "operator_token": "web-only"}, **auth)[0] == 403
        assert request(path, original, **auth)[0] == 403
        with pytest.raises(ValueError):
            MCPDaemon(hub.cfg).request(path, payload)
        with pytest.raises(ValueError):
            MCPDaemon(hub.cfg).request("/api/kvm/writer", {})
        hub._screen._full.fill(67)
        assert request(path, payload, **auth)[0] == 409
        payload.update(ticket(request("/api/kvm/frame", **auth)[1]))
        status, _, answer = request(path, payload, **auth)
        assert status == 200 and answer["device_association"]["operator_confirmed"]
        assert secret not in str(answer) and not hub._hid.history
        assert request(path, payload, **auth)[0] == 409  # spent observation
        assert request("/api/status", **auth)[2]["device_association"]["operator_confirmed"]
        stopped = request("/api/kvm/stop", {}, **auth)[2]
        assert not request("/api/status", **auth)[2]["device_association"]["operator_confirmed"]
        assert request("/api/kvm/rearm", {"control_epoch": stopped["control_epoch"],
                                         "operator_token": secret}, **auth)[0] == 200
        assert not request("/api/status", **auth)[2]["device_association"]["operator_confirmed"]
        assert not hub._hid.history


def test_observer_gets_jpeg_without_permission_or_writer_interference(hub):
    with serving(hub) as request:
        epoch = hub.manual.epoch
        grant = request("/api/kvm/writer", {"operation": "acquire", "control_epoch": epoch})[2]
        auth = {"X-Writer-Token": grant["writer_token"]}
        holder = ticket(request("/api/kvm/frame", **auth)[1])
        assert request("/api/kvm/frame")[0] == 409
        status, headers, jpeg = request("/api/kvm/frame", **{"X-Ticket-Pool": "observer"})
        assert status == 200 and jpeg_dimensions(jpeg) == (48, 80)
        assert headers["X-Frame-Read-Only"] == "true" and "X-Frame-Id" not in headers
        assert request("/api/status")[2]["writer"] == {"scope": "screen", "held_by_client": False}
        assert request("/api/settings", {"voice_name": "changed"}, **auth)[0] == 409
        with patch.object(hub.audio, "ensure_route") as route:
            assert request("/api/audio/bt-route", {}, **auth)[0] == 409
            route.assert_not_called()
        assert request("/api/call/start", {"brief": "other"}, **auth)[0] == 409
        assert request("/api/kvm/input", {**holder, "action": "enter"})[0] == 409
        assert request("/api/kvm/input", {**holder, "action": "enter"}, **auth)[0] == 200
        assert hub._hid.history == ["key enter"]


def test_hfp_changed_during_operator_confirmation_requires_another_review(hub):
    route = dict(hfp_link_ready=True, pipewire_ok=True, selected_address="first")
    hub.links.hfp(route)
    with patch.object(hub.audio, "inspect_hfp", return_value={**route, "selected_address": "second"}):
        _, headers = hub.manual.frame()
        with pytest.raises(ControlDenied, match="changed"):
            hub.manual.confirm_device(headers["X-Control-Epoch"], headers["X-Frame-Id"])
        assert not hub.get_status()["device_association"]["operator_confirmed"]
        _, headers = hub.manual.frame()
        assert hub.manual.confirm_device(headers["X-Control-Epoch"], headers["X-Frame-Id"])["ok"]
    assert not hub._hid.history


@pytest.mark.parametrize("lost", ["grant", "input", "other", "observer"])
def test_broken_response_retires_only_its_own_writer(hub, lost):
    from iphone_hub.writer_lease import as_writer

    grant = hub.writers.update({"operation": "acquire", "control_epoch": hub.manual.epoch})
    token = grant["writer_token"]
    with create_server(hub, port=0) as server:
        handler = object.__new__(server.RequestHandlerClass)
        handler.send_response = handler.send_header = handler.end_headers = Mock()
        handler.wfile = Mock()
        handler.wfile.write.side_effect = BrokenPipeError()
        handler.command = "GET" if lost == "observer" else "POST"
        handler.headers = {"X-Writer-Token": token if lost == "input" else "0" * 64}
        body = grant if lost == "grant" else {"ok": True}
        if lost == "input":
            with as_writer(token):
                body = hub.manual.execute(tap(hub))
            assert body["outcome"] == "sent"
        with pytest.raises(BrokenPipeError):
            handler._send_json(body)
    assert bool(hub.writers.active) == (lost in ("other", "observer"))
    if lost == "input":
        with as_writer(token), pytest.raises(ControlDenied):
            hub.manual.execute({"action": "home", "control_epoch": hub.manual.epoch})
        assert hub._hid.history == ["tap 400 500 45"]
