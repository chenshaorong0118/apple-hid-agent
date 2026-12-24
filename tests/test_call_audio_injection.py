"""Controller-to-worker PCM integration. No device, provider, or audio subprocess."""

import asyncio
import base64
import json
import threading
from unittest.mock import Mock, patch

import pytest

from iphone_hub.writer_lease import as_writer
from iphone_hub.config import Config
from iphone_hub.controller import HubController
from iphone_hub.ports import AudioBridge
from iphone_hub.voice import FRAME_BYTES, VoiceCallConfig, VoiceCallSession

RX = b"\x01\x10" * (FRAME_BYTES // 2)
TX = b"\x02\x20" * (FRAME_BYTES // 2)


class Stream:
    def __init__(self, failure=None):
        self.failure = failure
        self.started = threading.Event()
        self.played = threading.Event()
        self.starts = self.closes = 0
        self.output = []

    async def start(self):
        self.starts += 1
        self.frames = asyncio.Queue()
        self.frames.put_nowait(RX)
        self.started.set()
        if self.failure == "start":
            raise OSError("start failed")
        if self.failure == "blocked":
            await asyncio.Event().wait()

    async def read_pcm(self, nbytes):
        assert nbytes == FRAME_BYTES
        return await self.frames.get()

    async def write_pcm(self, pcm):
        self.output.append(pcm)
        self.played.set()

    async def close(self):
        self.closes += 1
        await asyncio.sleep(0)


class Realtime:
    def __init__(self, *, fail=False):
        self.fail = fail
        self.recv_types = iter(["session.created", "session.updated"])
        self.tx = asyncio.Queue()
        self.input = []
        self.exited = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.exited = True

    async def recv(self):
        if self.fail:
            raise OSError("handshake failed")
        return json.dumps({"type": next(self.recv_types)})

    async def send(self, raw):
        event = json.loads(raw)
        if event["type"] == "input_audio_buffer.append":
            self.input.append(base64.b64decode(event["audio"]))
            self.tx.put_nowait(json.dumps({"type": "response.output_audio.delta",
                                           "delta": base64.b64encode(TX).decode()}))

    async def __aiter__(self):
        while (msg := await self.tx.get()) is not None:
            yield msg


@pytest.fixture(autouse=True)
def no_processes():
    with patch("iphone_hub.bt_audio._run", side_effect=AssertionError) as probe, \
            patch("subprocess.Popen", side_effect=AssertionError) as spawn, \
            patch("asyncio.create_subprocess_exec", side_effect=AssertionError) as aspawn:
        yield
        for call in (probe, spawn, aspawn):
            call.assert_not_called()


def controller(tmp_path, factory=None):
    bridge = Mock(spec=AudioBridge)
    bridge.ensure_route.return_value = {"hfp_call_active": True}
    return HubController(Config(openai_api_key="offline", runs_dir=tmp_path, audio_mode="bluetooth"),
                         screen=Mock(), hid=Mock(), audio=bridge, audio_stream_factory=factory)


def begin(hub, **options):
    # Test the asynchronously granted call path. An instantaneous fake provider can
    # finish before start_call publishes its grant; cover that ordering separately.
    # The real worker still runs with its actual loop, cleanup and adapters.
    release = threading.Event()
    run = VoiceCallSession._run_thread

    def after_grant(session):
        release.wait()
        run(session)

    with patch.object(VoiceCallSession, "_run_thread", after_grant):
        try:
            grant = hub.start_call(brief="offline", wait_for_answer=False, ai_speak_first=False, auto_dial=False, **options)
            assert grant["ok"]
            session = hub._call
            session._test_token = grant["writer_token"]
        finally:
            release.set()
    return session


def stop_owned(hub, session):
    with as_writer(session._test_token):
        hub.stop_call()


def joined(session, expected="ended"):
    session._thread.join(3)
    assert not session._thread.is_alive()
    assert session.state == expected, session.end_reason
    assert session._loop.is_closed()


def test_controller_injects_bridge_and_separate_streams_for_each_call(tmp_path):
    created = []
    available = threading.Event()

    def factory(mode, bridge):
        assert threading.current_thread() is hub._call._thread
        assert not hub._call_lock.locked()
        stream = Stream()
        created.append((mode, bridge, stream))
        available.set()
        return stream

    hub = controller(tmp_path, factory)
    with patch("iphone_hub.voice.websockets.connect") as connect:
        for mode in (None, "usb"):
            available.clear()
            ws = connect.return_value = Realtime()
            session = begin(hub, audio_mode=mode)
            try:
                assert session._audio_bridge is hub.audio
                assert available.wait(3)
                stream = created[-1][2]
                assert stream.played.wait(3)
                assert created[-1] == (mode or "bluetooth", hub.audio, stream)
                assert ws.input == [RX] and stream.output == [TX]
                assert not hub.start_call(brief="busy")["ok"]
            finally:
                stop_owned(hub, session)
                stop_owned(hub, session)
                joined(session)
            assert ws.exited and stream.starts == stream.closes == 1
    assert len(created) == 2 and created[0][2] is not created[1][2]
    hub.audio.ensure_route.assert_called()


def test_normal_remote_end_closes_owned_stream_once(tmp_path):
    stream, ws = Stream(), Realtime()
    ws.tx.put_nowait(None)
    hub = controller(tmp_path, lambda mode, bridge: stream)
    with patch("iphone_hub.voice.websockets.connect", return_value=ws):
        session = begin(hub)
        joined(session)
        hub.stop_call()
    assert session.end_reason == "completed" and ws.exited
    assert stream.starts == stream.closes == 1


@pytest.mark.parametrize("failure", ["factory", "empty", "start", "handshake", "blocked"])
def test_no_fallback_or_leak_on_setup_error_or_stop(tmp_path, failure):
    stream = Stream(failure)
    factory = Mock(return_value=stream)
    if failure == "factory":
        factory.side_effect = OSError("factory failed")
    elif failure == "empty":
        factory.return_value = None
    hub = controller(tmp_path, factory)
    with patch("iphone_hub.voice.websockets.connect", return_value=Realtime(fail=True)) as connect, \
            patch("iphone_hub.voice.PipeWireAudioStream", side_effect=AssertionError) as default:
        session = begin(hub)
        if failure == "blocked":
            assert stream.started.wait(3)
            stop_owned(hub, session)
        joined(session, "ended" if failure == "blocked" else "error")
        default.assert_not_called()
    factory.assert_called_once_with("bluetooth", hub.audio)
    assert stream.starts == stream.closes == (0 if failure in {"factory", "empty"} else 1)
    if failure == "handshake":
        assert connect.return_value.exited
    else:
        connect.assert_not_called()


@pytest.mark.parametrize("stage", ["created", "updated", "wrong_first"])
def test_setup_deadline_closes_both_transports(tmp_path, stage):
    stream, ws = Stream(), Realtime()
    hub = controller(tmp_path, lambda mode, bridge: stream)
    first = True

    async def recv():
        nonlocal first
        if stage == "wrong_first":
            return '{"type":"session.updated"}'
        if stage == "updated" and first:
            first = False
            return '{"type":"session.created"}'
        await asyncio.Event().wait()

    ws.recv = recv
    with patch("iphone_hub.voice.websockets.connect", return_value=ws), patch("iphone_hub.voice._SETUP_TIMEOUT_S", 0.1):
        session = begin(hub)
        joined(session, "error")
    assert ws.exited and stream.starts == stream.closes == 1
    assert ("session.created" if stage == "wrong_first" else "timed out") in session.end_reason


def test_setup_failure_before_grant_releases_writer_and_transports(tmp_path):
    stream, ws = Stream(), Realtime(fail=True)
    hub = controller(tmp_path, lambda _mode, _bridge: stream)
    actual_start = VoiceCallSession.start
    sessions = []

    def start_and_finish(session):
        sessions.append(session)
        actual_start(session)
        joined(session, "error")

    # Reproduce the opposite legal scheduling order: the worker has failed and
    # retired its writer before the controller can publish the start response.
    with patch("iphone_hub.voice.websockets.connect", return_value=ws), \
            patch.object(VoiceCallSession, "start", start_and_finish):
        response = hub.start_call(brief="offline", wait_for_answer=False, ai_speak_first=False)
    assert not response["ok"] and "writer_token" not in response
    assert len(sessions) == 1 and sessions[0].end_reason == "handshake failed"
    assert hub.writers.active is None and hub._call is None and hub._starting_call is None
    assert ws.exited and stream.starts == stream.closes == 1


def test_default_factory_uses_selected_bridge_and_mode(tmp_path):
    hub = controller(tmp_path)
    stream = Stream()
    with patch("iphone_hub.voice.PipeWireAudioStream", return_value=stream) as default, \
            patch("iphone_hub.voice.websockets.connect", return_value=Realtime(fail=True)):
        joined(begin(hub, audio_mode="local"), "error")
    default.assert_called_once_with("local", hub.audio)
    assert stream.starts == stream.closes == 1


def test_direct_stream_and_factory_are_mutually_exclusive(tmp_path):
    with pytest.raises(ValueError, match="audio_stream"):
        VoiceCallSession(VoiceCallConfig("test", "", runs_dir=tmp_path),
                         audio_stream=Stream(), audio_stream_factory=Mock())


def test_standalone_search_without_optional_sdk_is_actionable(tmp_path, monkeypatch, capsys):
    import argparse
    import sys

    from iphone_hub.cmd_call import cmd_search

    # Re-execute the optional module import, not an already-cached module from pytest collection.
    monkeypatch.delitem(sys.modules, "iphone_hub.voice_prompts", raising=False)
    monkeypatch.setitem(sys.modules, "openai", None)
    assert cmd_search(argparse.Namespace(query="offline"), Config(runs_dir=tmp_path)) == 1
    assert "pip install 'iphone-hub[voice]'" in capsys.readouterr().err


def test_missing_voice_key_denied_before_writer_claim(tmp_path):
    hub = controller(tmp_path)
    hub.cfg.openai_api_key = ""
    epoch = hub.manual.epoch
    with patch.object(hub.writers, "claim_locked", wraps=hub.writers.claim_locked) as claim, \
            patch("iphone_hub.voice.websockets.connect") as connect:
        response = hub.start_call(brief="offline")
        assert not response["ok"] and "OPENAI_API_KEY" in response["error"]
        claim.assert_not_called()
        connect.assert_not_called()
    assert hub.manual.epoch == epoch and hub.writers.active is None and hub._call is None


def test_voice_stop_still_allowed_after_key_removed(tmp_path):
    stream = Stream()
    hub = controller(tmp_path, lambda _mode, _bridge: stream)
    ws = Realtime()
    with patch("iphone_hub.voice.websockets.connect", return_value=ws):
        session = begin(hub)
        try:
            assert stream.started.wait(3)
            hub.cfg.openai_api_key = ""
            with as_writer(session._test_token):
                assert hub.stop_call()["ok"]
        finally:
            stop_owned(hub, session)
            joined(session)
    assert stream.starts == stream.closes == 1
