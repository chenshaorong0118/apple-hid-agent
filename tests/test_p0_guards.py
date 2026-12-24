import asyncio
import errno
import json
import threading
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from iphone_hub.audio_pipewire import PipeWireAudioStream
from iphone_hub.brain import BrainReply, parse_do_line
from iphone_hub.config import Config
from iphone_hub.server import HubController, create_server
from iphone_hub.telemetry import RunLogger
from iphone_hub.voice import VoiceCallConfig, VoiceCallSession


def test_call_metadata_only(tmp_path, monkeypatch):
    events = []
    cfg = VoiceCallConfig(brief="private brief", target="private target", api_key="fake", runs_dir=tmp_path)
    call = VoiceCallSession(cfg, on_event=events.append)

    async def main():
        call.transcript.append({"text": "private speech"})
        call.summary_text = "private summary"
        call.searches.append({"query": "private query", "answer": "private answer"})
        call._emit("transcript", text="private speech")
        raise RuntimeError("private failure")

    monkeypatch.setattr(call, "_main", main)
    call._run_thread()
    snap = call.snapshot()
    assert snap["transcript"][0]["text"] == events[0]["text"] == "private speech"
    assert snap["summary"] == "private summary" and snap["end_reason"] == "private failure"
    assert snap["searches"][0]["answer"] == "private answer"
    assert {p.name for p in call.run_dir.iterdir()} == {"events.jsonl", "call_summary.json"}
    assert all("private" not in p.read_text() for p in call.run_dir.iterdir())
    meta = json.loads((call.run_dir / "call_summary.json").read_text())
    assert meta["transcript_count"] == meta["search_count"] == 1
    assert meta["end_reason"] == "error"
    assert HubController(Config(runs_dir=tmp_path), mock=True).list_runs()[0]["rounds"] == 1


@pytest.mark.parametrize("failure", ["initial", "mid", "summary", "none"])
def test_run_storage_recovery(tmp_path, monkeypatch, failure):
    hub = HubController(Config(runs_dir=tmp_path), mock=True)
    initial = {t for t in threading.enumerate() if t.name == "resource-monitor"}
    original = Path.open
    writes = 0

    def disk(path, mode="r", *args, **kwargs):
        nonlocal writes
        if path.name == "events.jsonl" and mode == "a":
            writes += 1
            if failure == "initial" or (failure == "mid" and writes > 1):
                raise OSError(errno.ENOSPC, "No space left on device")
        if failure == "summary" and path.name == "summary.json" and mode == "w":
            raise OSError(errno.ENOSPC, "No space left on device")
        return original(path, mode, *args, **kwargs)

    def start():
        brain = Mock(grid_ms=0)
        brain.decide.side_effect = [
            BrainReply("test", "", "private thought", None, [parse_do_line(cmd)], 1)
            for cmd in ("type private-input", "done private-answer")
        ]
        monkeypatch.setattr("iphone_hub.controller.make_backends", lambda *a, **kw: (brain, None, False))
        assert hub.start_run("private-goal", safety_confirm=False)["ok"]
        hub._job_thread.join(5)
        assert not hub._job_thread.is_alive()

    def check(status):
        assert hub._job_state["running"] is False and hub._job_state["status"] == status
        assert {t for t in threading.enumerate() if t.name == "resource-monitor"} <= initial

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", disk)
        if failure == "initial":
            with pytest.raises(OSError) as exc:
                start()
            assert exc.value.errno == errno.ENOSPC
        else:
            start()
        check("done" if failure == "none" else "error")
    if failure != "none":
        start()
        check("done")
    summary = hub._job_state["summary"]
    assert summary["goal"] == "private-goal" and summary["answer"] == "private-answer"
    assert any("private-input" in cmd for cmd in hub._hid.history)
    for path in tmp_path.rglob("*"):
        assert path.name != "steps"
        if path.is_file():
            assert path.name in {"events.jsonl", "summary.json"} and "private" not in path.read_text()
    hub.close()


def test_finalize_only_once(tmp_path):
    logger = RunLogger(tmp_path)
    logger.log("guard", action="type private-input", error="private error")
    assert logger.finalize("done") is logger.finalize("error")
    events = logger.events_path.read_text()
    assert events.count("run_end") == 1 and "private" not in events
    assert json.loads(events.splitlines()[1])["action"] == "type"


@pytest.mark.parametrize("mode,nsrc,nsink", [
    ("usb", 0, 0), ("usb", 1, 0), ("usb", 0, 1), ("usb", 2, 1), ("usb", 1, 2),
    ("usb", 2, 2), ("usb", 1, 1), ("local", 0, 0), ("unknown", 0, 0),
])
def test_audio_targets(monkeypatch, mode, nsrc, nsink):
    bridge = Mock()
    bridge.inspect_hfp.return_value = {"usb_sources": [{"name": "mic", "device.id": 9}] * nsrc,
                                       "usb_sinks": [{"name": "speaker", "device.id": 9}] * nsink}
    spawn = AsyncMock()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr("iphone_hub.audio_pipewire.bt_audio._run", Mock(return_value=(0, "")))
    stream = PipeWireAudioStream(mode, bridge)
    if mode == "unknown" or (mode == "usb" and (nsrc, nsink) != (1, 1)):
        with pytest.raises(ValueError if mode == "unknown" else RuntimeError):
            asyncio.run(stream.start())
        spawn.assert_not_called()
        return
    asyncio.run(stream.start())
    assert spawn.await_count == 2
    for call, target in zip(spawn.await_args_list, ("mic", "speaker")):
        if mode == "local":
            assert "--target" not in call.args
        else:
            assert call.args[call.args.index("--target") + 1] == target


@pytest.mark.parametrize("token", ["", "test-token"])
def test_web_host_boundary(tmp_path, token):
    hub = Mock(cfg=Config(runs_dir=tmp_path, web_api_token=token))
    hub.get_status.return_value = hub.execute_hid.return_value = hub.start_run.return_value = {"ok": True}
    hub.latest_jpeg.return_value = None
    server = create_server(hub, port=0)
    thread = threading.Thread(target=server.serve_forever, args=(.01,))
    thread.start()
    port = server.server_port
    local, custom = f"127.0.0.1:{port}", f"evil.example:{port}"

    def request(path, hosts, origins):
        conn = HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            conn.putrequest("POST" if path in ("hid", "run") else "GET", "/api/" + path, skip_host=True)
            for host in hosts:
                conn.putheader("Host", host)
            for origin in origins:
                conn.putheader("Origin", origin)
            if token:
                conn.putheader("Authorization", "Bearer " + token)
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Connection", "close")
            body = {"hid": b'{"action":"status"}', "run": b'{"goal":"offline"}'}.get(path)
            if body is not None:
                conn.putheader("Content-Length", str(len(body)))
            conn.endheaders(body)
            with conn.getresponse() as response:
                return response.status
        finally:
            conn.close()

    try:
        paths = ("status", "hid", "run", "stream.mjpg")
        if not token:
            hub.reset_mock()
            for path in paths:
                for hosts, origins in [
                    ([], []), ([custom], []), ([local, local], []), ([local], ["http://" + custom]),
                    ([local], ["http://" + local] * 2),
                ]:
                    assert request(path, hosts, origins) == 403
            assert not hub.method_calls
        for path in paths:
            assert request(path, [local], ["https://" + local]) == 200
            if token and path in ("hid", "run"):
                assert request(path, [custom], ["https://" + custom]) == 403
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
