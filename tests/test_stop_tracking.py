"""Offline ownership, emergency stop and rolling-window regression tests."""

import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from iphone_hub import cli, cmd_agent, cmd_call, server
from iphone_hub.config import Config
from iphone_hub.controller import HubController
from iphone_hub.telemetry import RunLogger
from iphone_hub.voice import VoiceCallConfig, VoiceCallSession


def test_ids_with_frozen_clock_and_legacy_directory(tmp_path):
    stamp = "20261218-120000"
    legacy = tmp_path / stamp
    legacy.mkdir()
    (legacy / "summary.json").write_text('{"status":"done"}')
    with patch("iphone_hub.telemetry.datetime") as clock, patch("iphone_hub.telemetry.ResourceMonitor"), \
            patch("iphone_hub.voice.time.strftime", return_value=stamp):
        clock.now.return_value.isoformat.return_value = stamp
        clock.now.return_value.strftime.return_value = stamp
        runs = {RunLogger(tmp_path).run_id for _ in range(5)}
        cfg = VoiceCallConfig(brief="test", api_key="fake", runs_dir=tmp_path)
        calls = {VoiceCallSession(cfg).call_id for _ in range(5)}
    assert len(runs) == len(calls) == 5
    assert all(key.startswith(stamp + "-") for key in runs)
    assert all(key.startswith("call-" + stamp + "-") for key in calls)
    assert HubController(Config(runs_dir=tmp_path), mock=True).list_runs()[0]["run_id"] == stamp


@pytest.mark.parametrize("stage", ["constructor", "start", "dial", "stop"])
def test_stop_does_not_wait_for_voice_or_publish_stale_owner(stage, tmp_path, monkeypatch):
    hub = HubController(Config(openai_api_key="fake", runs_dir=tmp_path), mock=True)
    hub.mock = False
    entered, release, stopped = threading.Event(), threading.Event(), threading.Event()

    def block(where):
        if stage == where:
            entered.set()
            assert release.wait(5)

    class Session:
        call_id = "test"

        def __init__(self, *args, **kwargs):
            block("constructor")

        def start(self):
            block("start")

        def stop(self, reason):
            stopped.set()
            block("stop")

        def snapshot(self):
            return {"active": True, "call_id": self.call_id}

    def dial(*args, **kwargs):
        block("dial")
        return {"ok": True, "run_id": "dial"}

    monkeypatch.setattr(server, "VoiceCallSession", Session)
    # Isolate cancellation during an already-authorized dial from the pairing preflight.
    monkeypatch.setattr(hub.links, "require_locked", Mock())
    monkeypatch.setattr(hub, "start_run", dial)
    monkeypatch.setattr(hub, "stop_run", Mock(return_value={"ok": True}))
    epoch = hub.manual.epoch
    with ThreadPoolExecutor(3) as pool:
        try:
            start = pool.submit(hub.start_call, brief="test", target="123" if stage == "dial" else "")
            if stage == "stop":
                assert start.result(1)["ok"]
            else:
                assert entered.wait(1)
            result = pool.submit(hub.manual.stop).result(1)
            assert result["stop_state"] == "requested" and result["control_epoch"] != epoch
            assert not result["device_hangup_requested"]
            if stage == "stop":
                assert entered.wait(1)
            else:
                assert hub._call is None
        finally:
            release.set()
        if stage != "stop":
            assert start.result(1) == {"ok": False, "error": "Control stopped"}
            assert hub._call is None
        assert stopped.wait(1)
        if stage == "dial":
            hub.stop_run.assert_called_with(owner=("test", "dial"))


def test_stop_during_dial_logger_setup(tmp_path, monkeypatch):
    hub = HubController(Config(runs_dir=tmp_path), mock=True)
    entered, release = threading.Event(), threading.Event()

    def logger(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return Mock(run_id="dial")

    monkeypatch.setattr(server, "RunLogger", logger)
    with ThreadPoolExecutor(2) as pool:
        start = pool.submit(hub.start_call, brief="test", target="123")
        try:
            assert entered.wait(2)
            session = hub._call
            result = pool.submit(hub.manual.stop).result(1)
            assert result["run_stop_requested"] and session._stop_req.is_set()
            assert hub._call is None
        finally:
            release.set()
        assert start.result(1) == {"ok": False, "error": "Control stopped"}
    assert hub._job_thread is None and not hub._job_state["running"]


def test_http_ownership_and_finished_snapshots_without_sockets(tmp_path):
    hub = HubController(Config(runs_dir=tmp_path), mock=True)
    with patch.object(server.ThreadingHTTPServer, "__init__", return_value=None) as init:
        server.create_server(hub)
    handler = init.call_args.args[-1]

    def request(path, payload=None, writer=None):
        req = Mock(path=path, headers={"X-Writer-Token": writer})
        req._read_json.return_value = payload
        (handler.do_GET if payload is None else handler.do_POST)(req)
        return req._send_json.call_args.args[0]

    with patch("iphone_hub.server.RunLogger", side_effect=[Mock(run_id="a b"), Mock(run_id="new")]), \
            patch("threading.Thread.start"):
        hub.start_run("first")
        for n in range(250):
            hub._append_event_locked({"n": n})
        with hub._job_lock:
            hub._job_state.update(running=False, status="done", summary={"answer": "first"})
            hub.writers.release_locked(hub._run_owner)
        hub.start_run("second")
    old = request("/api/status?run_id=a%20b")
    assert old["job"]["summary"] == {"answer": "first"}
    assert old["event_seq"] == 250 and old["events_dropped"] == 210
    assert [ev["seq"] for ev in old["events"]] == list(range(211, 251))
    assert not request("/api/stop", {"run_id": "a b"})["ok"] and not hub._stop_event.is_set()
    assert request("/api/stop", {})["ok"] and hub._stop_event.is_set()
    assert request("/api/status")["events"][0]["seq"] == 251
    hub._job_state["running"] = False
    grant = hub.start_call(brief="first")
    first = grant["call_id"]
    hub._call.transcript.extend({"text": str(i)} for i in range(100))
    assert request("/api/call/stop", {"call_id": first}, grant["writer_token"])["ok"]
    grant = hub.start_call(brief="second")
    second = grant["call_id"]
    assert not request("/api/call/stop", {"call_id": first}, grant["writer_token"])["ok"]
    call = request("/api/audio/status?call_id=" + first)["call"]
    assert call["call_id"] == first and not call["active"]
    assert [item["seq"] for item in call["transcript"]] == list(range(21, 101))
    assert hub._call.call_id == second and not hub._call._stop_req.is_set()
    assert request("/api/call/stop", {}, grant["writer_token"])["ok"]


@pytest.mark.parametrize("voice", [False, True])
@pytest.mark.parametrize("case", ["window", "legacy", "replaced", "disconnect", "interrupt"])
def test_bound_cli(voice, case, capsys, monkeypatch):
    key = "call_id" if voice else "run_id"
    identity = "call-1" if voice else "run-1"
    start = {"ok": True, key: identity, "voice_model": "fake", "audio_mode": "local", "web_search": False}
    args = SimpleNamespace(brief="test", target="", channel="manual", audio="local", voice="fake",
                           no_search=True, no_wait=True, detach=False, goal="test", max_steps=2,
                           no_jev=True, auto_confirm=True)
    polls = []

    def request(cfg, path, payload=None, **kwargs):
        if path in ("/api/run", "/api/call/start"):
            return start
        if path.endswith("/stop"):
            assert path == ("/api/call/stop" if voice else "/api/stop")
            assert payload == {key: identity}
            polls.append("stop")
            return {"ok": True}
        assert path == ("/api/audio/status?call_id=call-1" if voice else "/api/status?run_id=run-1")
        polls.append(path)
        assert len(polls) <= 4
        if case == "interrupt":
            raise KeyboardInterrupt
        if case == "disconnect":
            return None
        active = len(polls) == 1
        if case == "replaced":
            return {"call" if voice else "job": {key: identity.replace("1", "2"), "active": True,
                    "running": True, "transcript": [{"text": "foreign"}]}, "events": [{"text": "foreign"}]}
        end = (2 if active else 3) if case == "legacy" else (40 if active else 65)
        rows = [{"text": f"line-{n}", **({} if case == "legacy" else {"seq": n})}
                for n in range(max(1, end - 39), end + 1)]
        if voice:
            return {"call": {key: identity, "active": active, "transcript": rows, "state": "ended"}}
        return {"job": {key: identity, "running": active, "status": "done"}, "events": rows}

    monkeypatch.setattr(cli, "_daemon_request", request)
    module = cmd_call if voice else cmd_agent
    monkeypatch.setattr(module, "time", Mock(monotonic=Mock(side_effect=range(0, 100, 8))))
    rc = (cmd_call.cmd_call if voice else cmd_agent._run_via_daemon)(args, Config())
    out, err = capsys.readouterr()
    if case == "interrupt":
        assert rc == 130 and polls[-1] == "stop"
    elif case == "disconnect":
        assert rc and "disconnected" in err
    elif case == "replaced":
        assert len(polls) == 1 and "foreign" not in out
    else:
        assert rc == 0
        lines = [line for line in out.splitlines() if line.startswith("  [" if voice else "  {")]
        assert len(lines) == (3 if case == "legacy" else 65)
        for n, line in enumerate(lines, 1):
            assert f"line-{n}" in line
