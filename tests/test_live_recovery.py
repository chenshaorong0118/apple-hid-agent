import base64
import json
import time
import threading
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from iphone_hub import text_live
from iphone_hub.config import Config
from iphone_hub.hid import MockHID
from iphone_hub.live_brain import GeminiLiveBrain
from iphone_hub.loop import AgentLoop, LoopConfig
from iphone_hub.screen import MockScreen, ScreenUnavailable
from iphone_hub.telemetry import RunLogger


def call(action, **args):
    return json.dumps({"serverContent": {"turnComplete": True}, "toolCall": {
        "functionCalls": [{"name": "propose", "args": dict(args, action=action)}]}})


setup = '{"setupComplete":{}}'
done = call("done", text="已完成")
submit = call("tap", label="提交评价", x=400, y=800)


def run(tmp_path, monkeypatch, events):
    screen = MockScreen()
    screen._full = np.full((400, 200, 3), 80, np.uint8)
    ws = MagicMock()
    ws.recv.side_effect = events
    monkeypatch.setattr(text_live, "connect", lambda *a, **k: ws)
    brain = GeminiLiveBrain(Config(gemini_api_key="test"), via_mcp=True)
    hid = MockHID()
    logger = RunLogger(tmp_path, persist_sensitive=True)
    result = AgentLoop(screen, hid, brain, None, logger, LoopConfig(
        use_ocr=False, auto_orient=False, max_steps=3)).run("评价已购买物品，禁止付款")
    logs = [json.loads(s) for s in (logger.root / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert all(e["model"] == "gemini-4-live" for e in logs if e["kind"] == "decision")
    return result["status"], hid.history, [e for e in logs if e["kind"] == "live_retry"]


def test_one_run_reconnect_and_no_duplicate(tmp_path, monkeypatch):
    status, sent, retries = run(tmp_path, monkeypatch, [
        setup, call("swipe", x1=200, y1=400, x2=200, y2=800, steps=[]),
        submit, TimeoutError(), setup, submit, done])
    assert status == "done" and len(sent) == 2
    assert retries[0]["phase"] == "receive" and retries[0]["reason"] == "TimeoutError"
    assert retries[1]["cause"] == "Submission already acknowledged"


def test_invalid_then_replan(tmp_path, monkeypatch):
    status, sent, retries = run(tmp_path, monkeypatch, [
        setup, call("home", steps=[{"action": "home"}]), setup, call("done"), setup, done])
    assert status == "done" and not sent
    assert [r["phase"] for r in retries] == ["validate", "validate"]


def test_bounded(tmp_path, monkeypatch):
    status, sent, retries = run(tmp_path, monkeypatch, [TimeoutError()] * 4)
    assert status == "interrupted" and not sent and len(retries) == 4


def test_transition(tmp_path, monkeypatch):
    original = MockScreen.grab
    count = 0

    def change(self, *args, **kw):
        nonlocal count
        count += 1
        if count == 2:
            self._full[:] = 210
        return original(self, *args, **kw)

    monkeypatch.setattr(MockScreen, "grab", change)
    status, sent, retries = run(tmp_path, monkeypatch, [setup, submit, done])
    assert status == "done" and not sent and retries[0]["cause"] == "Page changed"


@pytest.fixture
def remote(tmp_path):
    from iphone_hub.controller import HubController
    from iphone_hub.live_device import LiveDevice
    from iphone_hub.screen import UxPlayScreen
    from iphone_hub.server import create_server

    cfg = Config(vision_backend="live", web_api_token="offline", runs_dir=tmp_path)
    screen = MockScreen.__new__(MockScreen)
    screen._full = np.full((300, 150, 3), 123, np.uint8)
    hub = HubController(cfg, mock=True, screen=screen, hid=MockHID())
    with create_server(hub, port=0) as server, patch.object(UxPlayScreen, "__init__", side_effect=AssertionError):
        cfg.web_port = server.server_port
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            device = LiveDevice(cfg)
            assert not isinstance(device, UxPlayScreen)
            try:
                yield device, hub
            finally:
                device.close()
                assert hub.writers.active is None
        finally:
            server.shutdown()
            thread.join(2)
            hub.close()


def test_drift_check_preserves_model_ticket(remote):
    device, hub = remote
    loop = AgentLoop(device, device, MagicMock(), None, MagicMock(), LoopConfig(use_ocr=False))
    frame = device.grab()
    loop._check_input(frame)
    assert len(hub.manual._tickets) == 2
    assert device.ticket == frame.source.frame_id
    assert not hub.execute_hid({"action": "home", "control_epoch": device.epoch})["ok"]
    with patch.object(hub.manual, "execute", wraps=hub.manual.execute) as execute:
        assert loop._write("tap", (100, 200), frame)
        assert execute.call_args.args[0]["frame_id"] == frame.source.frame_id
    with pytest.raises(ScreenUnavailable, match="Missing checked frame"):
        device.tap(100, 200)
    assert hub._hid.history == ["tap 100 200 45"]


def test_device_ticket(remote):
    device, hub = remote
    frame = device.grab()
    assert device.tap(100, 200).ok
    with pytest.raises(ScreenUnavailable):
        device.tap(100, 200)
    assert not device.submit("tap", (10, 10), frame, lambda: None)["ok"]
    with patch.object(hub._hid, "home", side_effect=TimeoutError("private")) as home:
        device.grab()
        result = device.home()
        assert not result.ok and result.outcome_unknown
        home.assert_called_once()
    with pytest.raises(ScreenUnavailable):
        device.grab()
    assert hub.manual._needs_observation


def test_remote_lost_response_never_replays_even_if_server_saw_ack(remote):
    device, hub = remote
    device.grab()
    request = device._request

    def lost(path, payload):
        assert request(path, payload)["ok"]
        return {}

    with patch.object(device, "_request", side_effect=lost):
        assert device.tap(10, 20).outcome_unknown
        with pytest.raises(ScreenUnavailable):
            device.grab()
    assert hub._hid.history == ["tap 10 20 45"]


def test_remote_fast_settle_uses_original_producer_stamp_and_no_local_screen(remote):
    device, hub = remote
    first = device.grab()
    after = device.wait_fast(timeout_s=1, target_width=120, after_ns=first.source.mtime_ns)
    assert after.source.mtime_ns > first.source.mtime_ns
    assert after.source.frame_id != first.source.frame_id
    assert device.submit("tap", (22, 55), after, lambda: None)["ok"]
    assert hub._hid.history == ["tap 22 55 45"]


def test_no_repeated_text_after_reconnect(tmp_path, monkeypatch):
    typing = call("type", text="好评")
    status, sent, retries = run(tmp_path, monkeypatch, [
        setup, typing, TimeoutError(), setup, typing, done])
    assert status == "done" and len(sent) == 1 and len(retries) == 2


def test_cli_live_uses_device_only(tmp_path, monkeypatch):
    from iphone_hub import cli, live_device
    cfg = Config(vision_backend="live", gemini_api_key="test", runs_dir=tmp_path)
    device = MockScreen()
    device.status_info = lambda: {"ble_connected": True}
    factory = MagicMock(return_value=device)
    monkeypatch.setattr(live_device, "LiveDevice", factory)
    monkeypatch.setattr(cli, "_run_via_daemon", lambda *args: pytest.fail("legacy run"))
    monkeypatch.setattr(cli, "SerialHID", lambda **kw: pytest.fail("second serial owner"))
    ws = MagicMock()
    ws.recv.side_effect = [setup, TimeoutError(), setup, done]
    monkeypatch.setattr(text_live, "connect", lambda *a, **k: ws)
    assert cli.cmd_run(cli.build_parser().parse_args(["run", "核验", "--precise-scroll"]), cfg) == 0
    factory.assert_called_once_with(cfg, precise_scroll=True)
    assert len(list(tmp_path.glob("*/summary.json"))) == 1


@pytest.mark.parametrize("age,expected", [(0.125, 125.0), (-1, 0.0)])
def test_drain_before_capture_and_live_metrics(tmp_path, monkeypatch, age, expected):
    screen = MockScreen()
    original = screen.grab
    order = []

    def grab(**kwargs):
        order.append("grab")
        frame = original(**kwargs)
        frame.captured_at = time.time() - age
        frame.jpeg = b"fresh" if order[0] == "drain" else b"stale"
        return frame

    def finish():
        order.append("drain")
        client.pending_end = None

    monkeypatch.setattr(screen, "grab", grab)
    ws = MagicMock()
    ws.recv.side_effect = [setup, done]
    monkeypatch.setattr(text_live, "connect", lambda *a, **kw: ws)
    brain = GeminiLiveBrain(Config(gemini_api_key="test"))
    client = brain.client = text_live.Gemini("fake", key="test", prompt="", tool={}, resolution="test")
    client.pending_end = time.monotonic() + 12
    monkeypatch.setattr(client, "_finish_previous", finish)
    monkeypatch.setattr(text_live, "time", MagicMock(monotonic=time.monotonic,
                                                   perf_counter=MagicMock(side_effect=[1, 1.25])))
    monkeypatch.setattr(time, "time", lambda: 1000.0)
    logger = RunLogger(tmp_path)
    result = AgentLoop(screen, MockHID(), brain, None, logger, LoopConfig(
        use_ocr=False, auto_orient=False)).run("verify")
    assert result["status"] == "done" and order[:2] == ["drain", "grab"]
    parts = json.loads(ws.send.call_args_list[1].args[0])["clientContent"]["turns"][0]["parts"]
    assert base64.b64decode(parts[0]["inlineData"]["data"]) == b"fresh"
    assert logger.stage_ms["live_drain_ms"] == [250.0]
    assert logger.stage_ms["live_frame_age_ms"] == [expected]


@pytest.mark.parametrize("cancel", [True, False])
def test_drain_cancellation_prevents_capture(tmp_path, cancel):
    screen, stop = MockScreen(), MagicMock()
    screen.grab = MagicMock()
    stop.is_set.return_value = False
    brain = GeminiLiveBrain(Config(gemini_api_key="test"))
    client = brain.client = MagicMock()

    def drain():
        if cancel:
            raise ValueError("conflicting calls")
        stop.is_set.return_value = True
        return 0.0

    client.drain.side_effect = drain
    result = AgentLoop(screen, MockHID(), brain, None, RunLogger(tmp_path), LoopConfig(
        use_ocr=False, auto_orient=False), stop_event=stop).run("verify")
    assert result["status"] == ("interrupted" if cancel else "cancelled")
    client.drain.assert_called_once()
    screen.grab.assert_not_called()
    client.turn.assert_not_called()


def test_drain_go_away(tmp_path, monkeypatch):
    early = json.loads(submit)
    del early["serverContent"]
    status, sent, retries = run(tmp_path, monkeypatch, [
        setup, json.dumps(early), '{"goAway":{}}', setup, done])
    assert status == "done" and len(sent) == 1 and retries[0]["phase"] == "drain_go_away"


def test_uncertain_hid_does_not_retry(tmp_path, monkeypatch):
    from iphone_hub.hid import HIDResult
    tap = MagicMock(return_value=HIDResult(False, "tap", "", 10, True))
    monkeypatch.setattr(MockHID, "tap", tap)
    status, _, retries = run(tmp_path, monkeypatch, [setup, submit, done])
    assert status == "interrupted" and not retries
    tap.assert_called_once()


def test_settle_timeout_after_ack(tmp_path, monkeypatch):
    from iphone_hub.screen import FrameTimeout
    monkeypatch.setattr(MockScreen, "wait_settled", MagicMock(side_effect=FrameTimeout()))
    status, sent, _ = run(tmp_path, monkeypatch, [setup, submit, done])
    assert status == "done" and len(sent) == 1


@pytest.mark.parametrize("claimed_focus", [True, False])
def test_search_focus_before_input(tmp_path, monkeypatch, claimed_focus):
    query = call("type", text="London", label="Search field", empty_focused_search=claimed_focus)
    tap = call("tap", label="Search bar", x=350, y=940)
    status, sent, retries = run(tmp_path, monkeypatch, [setup, query, tap, query, done])
    assert status == "done" and len(sent) == 2
    assert len(retries) == 1 and "Tap the Search" in retries[0]["cause"]


@pytest.mark.parametrize("empty", [False, True])
def test_repeated_query_requires_empty_focused_search(tmp_path, monkeypatch, empty):
    tap = call("tap", label="Search bar", x=350, y=940)
    first = call("type", text="London")
    again = call("type", text="London", label="Search field", empty_focused_search=empty)
    _, sent, retries = run(tmp_path, monkeypatch, [setup, first, tap, again, done])
    assert len(sent) == (3 if empty else 2)
    assert len(retries) == (0 if empty else 1)


@pytest.mark.parametrize("label", ["Search list icon", "Blue Search key", "Search result", "搜索按钮"])
def test_search_controls_are_not_input_fields(tmp_path, monkeypatch, label):
    control = call("tap", label=label, x=800, y=940)
    query = call("type", label="Search field", text="London", empty_focused_search=True)
    status, sent, retries = run(tmp_path, monkeypatch, [setup, control, query, done])
    assert status == "done" and len(sent) == 1
    assert len(retries) == 1 and "Tap the Search" in retries[0]["cause"]


def test_receive_timeout_records_progress_and_bounds_wait(tmp_path, monkeypatch):
    ws = MagicMock()
    ws.recv.side_effect = [setup, '{"serverContent":{"modelTurn":{}}}', TimeoutError(), setup, done]
    monkeypatch.setattr(text_live, "connect", lambda *a, **k: ws)
    brain = GeminiLiveBrain(Config(gemini_api_key="test"), via_mcp=True)
    logger = RunLogger(tmp_path, persist_sensitive=True)
    result = AgentLoop(MockScreen(), MockHID(), brain, None, logger, LoopConfig(
        use_ocr=False, auto_orient=False)).run("verify")
    assert result["status"] == "done"
    assert 0 < ws.recv.call_args_list[2].kwargs["timeout"] <= 4
    events = map(json.loads, (logger.root / "events.jsonl").read_text(encoding="utf-8").splitlines())
    retry, = [e for e in events if e["kind"] == "live_retry"]
    assert retry["events_seen"] == retry["content_events"] == 1
    assert retry["budget_ms"] == 4000 and not retry["proposal_seen"]
    assert retry["first_event_ms"] is not None


@pytest.mark.parametrize("dy,expected", [(-600, -245), (400, 245), (-100, -100)])
def test_precise_list_scroll(dy, expected):
    from iphone_hub.live_device import LiveDevice
    device = LiveDevice.__new__(LiveDevice)
    device.precise_scroll = True
    args = dict(x1=500, y1=600, x2=500, y2=600+dy)
    device._limit_scroll(args)
    assert args["y2"] - args["y1"] == expected
    assert args["ms"] == max(280, abs(expected)*2)
    args = dict(x1=120, y1=500, x2=900, y2=500)
    device._limit_scroll(args)
    assert args["x2"] == 900


def test_audio_grace_is_bounded_and_reconnects_on_new_image(monkeypatch):
    audio = json.dumps({"serverContent": {"modelTurn": {"parts": [
        {"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": "AA=="}}]}}})
    ws = MagicMock()
    ws.recv.side_effect = [setup, audio, audio, TimeoutError(), setup, audio, done]
    monkeypatch.setattr(text_live, "connect", lambda *a, **k: ws)
    brain = GeminiLiveBrain(Config(gemini_api_key="test"), via_mcp=True)
    from iphone_hub.live_brain import LiveRetry
    with pytest.raises(LiveRetry) as err:
        brain.decide(goal="check", history=[], jpeg_bytes=b"old", search_tapped=False)
    assert err.value.details["audio_grace_ms"] == 1500
    assert 0 < ws.recv.call_args_list[3].kwargs["timeout"] <= ws.recv.call_args_list[2].kwargs["timeout"] <= 1.5
    assert brain.client is None
    answer = brain.decide(goal="check", history=[], jpeg_bytes=b"new", search_tapped=True)
    assert answer.actions[0].kind == "done"
    requests = [json.loads(c.args[0])["clientContent"]["turns"][0]["parts"]
                for c in ws.send.call_args_list if "clientContent" in c.args[0]]
    assert len(requests) == 2 and requests[0][0] != requests[1][0]
    assert "No search field tap" in requests[0][1]["text"]
    assert "Search field tapped" in requests[1][1]["text"]
    brain.close()


def test_precise_scroll_rejects_unsupported_route():
    from iphone_hub import cli
    args = cli.build_parser().parse_args(["run", "check", "--precise-scroll", "--direct"])
    assert cli.cmd_run(args, Config(vision_backend="live")) == 2
