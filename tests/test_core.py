from __future__ import annotations

import argparse
import asyncio
import json
import socket
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import TestCase
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest

from iphone_hub import cli
from iphone_hub.brain import BrainReply, ParsedAction, is_high_risk
from iphone_hub.writer_lease import as_writer
from iphone_hub.config import Config
from iphone_hub.hid import MockHID, _to10k
from iphone_hub.loop import AgentLoop, LoopConfig
from iphone_hub.screen import MockScreen
from iphone_hub.server import HubController, create_server
from iphone_hub.telemetry import RunLogger
from iphone_hub.voice import VoiceCallConfig, VoiceCallSession


def test_shutdown_blocks_late_hid_and_admission(tmp_path):
    screen = Mock()
    hub = HubController(Config(runs_dir=tmp_path), screen=screen, mock=True)
    paused, resume = threading.Event(), threading.Event()
    original = hub._get_hid

    def delayed(cfg):
        paused.set()
        resume.wait(10)
        return original(cfg)

    with patch.object(hub, "_get_hid", delayed), patch("iphone_hub.device_session.MockHID") as factory:
        assert hub.start_run("test", brain=Mock())["ok"] and paused.wait(3)
        worker = hub._job_thread
        closer = threading.Thread(target=hub.close)
        closer.start()
        try:
            assert hub._stop_event.wait(3)
            hub.close()
            closer.join(4)
            assert not closer.is_alive() and worker.is_alive()
            assert not hub.start_run("again")["ok"]
            assert not hub.start_call(brief="again")["ok"]
        finally:
            resume.set()
            worker.join(3)
        assert not worker.is_alive() and hub._job_state["error"] == "Controller closed"
        factory.assert_not_called()
        hub.close()
        screen.close.assert_called_once()


def test_shutdown_joins_voice_worker_before_screen_close(tmp_path):
    screen, hid = Mock(), Mock()
    hub = HubController(Config(runs_dir=tmp_path, audio_mode="bluetooth"), screen=screen, hid=hid, mock=True)
    assert hub.start_call(brief="test")["ok"]
    session = hub._call

    def finish():
        if session._stop_req.wait(3):
            with hub._call_lock, hub._job_lock:
                screen.finished()

    session._thread = threading.Thread(target=finish)
    session._thread.start()
    hub.close()
    hub.close()
    assert not session._thread.is_alive()
    assert [call[0] for call in screen.method_calls] == ["finished", "close"]
    hid.close.assert_called_once()


def test_hid_coordinate_mapping():
    assert _to10k(0) == 0
    assert _to10k(500) == 5000
    assert _to10k(1000) == 10000
    assert _to10k(1200) == 10000
    assert _to10k(-10) == 0


def test_high_risk_detection():
    assert is_high_risk(ParsedAction("tap", "tap 50 50 立即支付"))
    assert is_high_risk(ParsedAction("tap", "tap 50 50"), label="确认付款 ¥32")
    assert not is_high_risk(ParsedAction("tap", "tap 50 50"), label="去下单")


class _FakeBrain:
    def __init__(self) -> None:
        self.calls = 0

    def decide(self, goal, history, jpeg_bytes):
        self.calls += 1
        if self.calls == 1:
            return BrainReply(
                model="mock-fast",
                raw_text='THINK: tap search\nPLAN:\n1. search\nDO: tap 500 100\nDO: type 瑞幸咖啡',
                think="tap search",
                plan="1. search",
                actions=[ParsedAction("tap", "tap 500 100", {"x": 500, "y": 100}), ParsedAction("type", "type 瑞幸咖啡", {"text": "瑞幸咖啡"})],
                total_ms=12.0,
                prompt_tokens=100,
                completion_tokens=20,
            )
        if self.calls == 2:
            assert any("Replan the remaining actions" in s for s in history)
            return BrainReply(
                model="mock-fast", raw_text="DO: type 瑞幸咖啡", think="", plan=None,
                actions=[ParsedAction("type", "type 瑞幸咖啡", {"text": "瑞幸咖啡"})], total_ms=9.0,
                prompt_tokens=90, completion_tokens=10,
            )
        return BrainReply(
            model="mock-fast",
            raw_text="THINK: done\nDO: done completed",
            think="done",
            plan=None,
            actions=[ParsedAction("done", "done completed", {"answer": "completed"})],
            total_ms=10.0,
            prompt_tokens=80,
            completion_tokens=10,
        )


@pytest.mark.parametrize("debug", [False, True])
def test_agent_loop_end_to_end_and_telemetry(tmp_path: Path, debug):
    logger = RunLogger(tmp_path, run_id="test-run", goal="search coffee", persist_sensitive=debug)
    hid = MockHID()
    screen = MockScreen()
    loop = AgentLoop(
        screen=screen,
        hid=hid,
        brain=_FakeBrain(),  # type: ignore[arg-type]
        logger=logger,
        cfg=LoopConfig(max_steps=5, settle_timeout_s=0.1, save_debug_frames=debug),
    )
    summary = loop.run("search coffee")
    assert summary["status"] == "done"
    assert summary["answer"] == "completed"
    assert summary["counters"]["rounds"] == 3
    assert summary["counters"]["actions"] == 2
    assert [item["action"] for item in summary["writes"]] == ["tap", "type"]
    assert summary["tokens"]["prompt"] == 270
    assert (tmp_path / "test-run" / "events.jsonl").exists()
    assert (tmp_path / "test-run" / "summary.json").exists()
    loaded = json.loads((tmp_path / "test-run" / "summary.json").read_text(encoding="utf-8"))
    assert summary["goal"] == "search coffee"
    if debug:
        assert loaded["answer"] == "completed"
        for name in ("sent.jpg", "settled.jpg"):
            assert list(logger.steps_dir.glob(f"*_{name}"))
    else:
        assert {p.name for p in logger.root.iterdir()} == {"summary.json", "events.jsonl"}
        disk = logger.events_path.read_text(encoding="utf-8") + logger.summary_path.read_text(encoding="utf-8")
        assert all(secret not in disk for secret in ("search coffee", "completed", "瑞幸咖啡"))
    assert loaded["resources"]["proc_rss_mb_peak"] > 0


def test_repeat_guard(tmp_path: Path):
    class _RepeatingBrain:
        def __init__(self) -> None:
            self.calls = 0
            self.saw_guard = False

        def decide(self, goal, history, jpeg_bytes):
            self.calls += 1
            if not self.saw_guard and any("RepeatGuard" in h for h in history):
                self.saw_guard = True
                return BrainReply(
                    model="mock-plan",
                    raw_text="THINK: switch to open\nDO: open WeChat",
                    think="switch to open",
                    plan="1. open WeChat",
                    actions=[ParsedAction("home", "home")],
                    total_ms=10.0,
                )
            if self.calls <= 2:
                return BrainReply(
                    model="mock-fast",
                    raw_text="THINK: tap same spot\nDO: tap 315 101",
                    think="tap same spot",
                    plan="1. tap",
                    actions=[ParsedAction("tap", "tap 315 101", {"x": 315, "y": 101})],
                    total_ms=10.0,
                )
            return BrainReply(
                model="mock-fast",
                raw_text="THINK: done\nDO: done ok",
                think="done",
                plan=None,
                actions=[ParsedAction("done", "done ok", {"answer": "ok"})],
                total_ms=10.0,
            )

    brain = _RepeatingBrain()
    hid = MockHID()
    loop = AgentLoop(
        screen=MockScreen(),
        hid=hid,
        brain=brain,  # type: ignore[arg-type]
        logger=RunLogger(tmp_path, run_id="guard-test", goal="open WeChat"),
        cfg=LoopConfig(max_steps=6, settle_timeout_s=0.05),
    )
    summary = loop.run("open WeChat")
    assert summary["status"] == "done"
    assert brain.saw_guard is True
    assert summary["counters"]["blocked_repeats"] == 1
    assert sum(cmd == "home" for cmd in hid.history) == 1


def test_loop_guard(tmp_path: Path):
    # Verify A -> B -> A -> B ping-pong triggers LoopGuard
    class _PingPongBrain:
        def __init__(self) -> None:
            self.seq = [(920, 72), (60, 72), (920, 72), (60, 72)]
            self.idx = 0
            self.saw_loop_guard = False

        def decide(self, goal, history, jpeg_bytes):
            if any("LoopGuard" in h for h in history):
                self.saw_loop_guard = True
                return BrainReply("mock-plan", "DO: done escaped", "escaped", None, [ParsedAction("done", "done escaped", {"answer": "escaped"})], 5.0)
            cmd = self.seq[self.idx]
            self.idx += 1
            return BrainReply("mock-fast", f"DO: {cmd}", cmd, "1. test", [ParsedAction("tap", str(cmd), {"x": cmd[0], "y": cmd[1]})], 5.0)

    brain = _PingPongBrain()
    loop = AgentLoop(
        screen=MockScreen(),
        hid=MockHID(),
        brain=brain,  # type: ignore[arg-type]
        logger=RunLogger(tmp_path, run_id="loop-guard-test", goal="escape ping pong"),
        cfg=LoopConfig(max_steps=8, settle_timeout_s=0.05),
    )
    summary = loop.run("escape ping pong")
    assert summary["status"] == "done"
    assert brain.saw_loop_guard is True
    assert summary["counters"]["blocked_loops"] == 1


def test_parse_status_and_auto_orient(tmp_path: Path):
    from iphone_hub.hid import parse_status_reply

    parsed = parse_status_reply("[STATUS] conn=1 enc=1 orient=1 map=429 sent=823 fail=0")
    assert parsed == {"conn": 1, "enc": 1, "orient": 1, "map": 429, "sent": 823, "fail": 0}

    class _DoneBrain:
        def decide(self, *args, **kwargs):
            return BrainReply("mock", "DO: done ok", "ok", None, [ParsedAction("done", "done ok", {"answer": "ok"})], 1.0)

    # Landscape frame with HID initially at portrait (orient=0) -> auto switches to 1
    hid = MockHID(orient=0)
    loop = AgentLoop(
        screen=MockScreen(landscape=True),
        hid=hid,
        brain=_DoneBrain(),  # type: ignore[arg-type]
        logger=RunLogger(tmp_path, run_id="orient-land", goal="auto orient landscape"),
        cfg=LoopConfig(max_steps=2, auto_orient=True, landscape_orient=1),
    )
    summary = loop.run("auto orient landscape")
    assert summary["status"] == "done"
    assert hid.orient == 1
    assert "orient 1" in hid.history

    # Portrait frame with HID initially at landscape (orient=1) -> auto switches back to 0
    hid2 = MockHID(orient=1)
    loop2 = AgentLoop(
        screen=MockScreen(landscape=False),
        hid=hid2,
        brain=_DoneBrain(),  # type: ignore[arg-type]
        logger=RunLogger(tmp_path, run_id="orient-port", goal="auto orient portrait"),
        cfg=LoopConfig(max_steps=2, auto_orient=True, landscape_orient=1),
    )
    summary2 = loop2.run("auto orient portrait")
    assert summary2["status"] == "done"
    assert hid2.orient == 0
    assert "orient 0" in hid2.history


def test_agent_loop_stop_event_cancellation(tmp_path: Path):
    import threading

    stop_ev = threading.Event()
    stop_ev.set()

    class _NeverCalledBrain:
        def decide(self, *args, **kwargs):
            raise AssertionError("brain should not be called once stop_event is set")

    loop = AgentLoop(
        screen=MockScreen(),
        hid=MockHID(),
        brain=_NeverCalledBrain(),  # type: ignore[arg-type]
        logger=RunLogger(tmp_path, run_id="cancel-test", goal="cancel immediately"),
        cfg=LoopConfig(max_steps=5),
        stop_event=stop_ev,
    )
    summary = loop.run("cancel immediately")
    assert summary["status"] == "cancelled"


def test_web_server_api_endpoints(tmp_path: Path):
    import json
    import threading
    import urllib.request

    from iphone_hub.config import Config
    from iphone_hub.server import HubController, create_server

    cfg = Config(runs_dir=tmp_path, airplay_name="TestHub", audio_mode="bluetooth", auto_orient=True, landscape_orient=1)
    ctrl = HubController(cfg, hid=MockHID(orient=0), screen=MockScreen(landscape=True), mock=True)
    srv = create_server(ctrl, host="127.0.0.1", port=0)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        base = f"http://127.0.0.1:{port}"
        html = urllib.request.urlopen(f"{base}/").read().decode("utf-8")
        assert "iPhone Hub" in html

        st = json.loads(urllib.request.urlopen(f"{base}/api/status").read().decode("utf-8"))
        assert st["ready"] is True
        assert st["screen"]["orientation"] == "landscape"

        jpg = urllib.request.urlopen(f"{base}/api/frame.jpg").read()
        assert jpg[:2] == b"\xff\xd8" and jpg[-2:] == b"\xff\xd9"

        def ticket():
            with urllib.request.urlopen(f"{base}/api/kvm/frame") as frame:
                return {"frame_id": frame.headers["X-Frame-Id"], "control_epoch": frame.headers["X-Control-Epoch"]}

        req = urllib.request.Request(
            f"{base}/api/hid",
            data=json.dumps({**ticket(), "action": "auto_orient"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        res = json.loads(urllib.request.urlopen(req).read().decode("utf-8"))
        assert res["ok"] is True
        assert res["orient"] == 1

        req2 = urllib.request.Request(
            f"{base}/api/hid",
            data=json.dumps({**ticket(), "action": "type", "text": "你好🎉", "enter": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        res2 = json.loads(urllib.request.urlopen(req2).read().decode("utf-8"))
        assert res2["ok"] is True

        # Verify daemon-aware CLI talks to running server cleanly
        from iphone_hub.cli import _daemon_request
        cfg_cli = Config(runs_dir=tmp_path, web_host="127.0.0.1", web_port=port)
        cli_st = _daemon_request(cfg_cli, "/api/status")
        assert cli_st is not None and cli_st["ready"] is True

        # Verify audio & call endpoints
        au = json.loads(urllib.request.urlopen(f"{base}/api/audio/status").read().decode("utf-8"))
        assert au["bt_audio_ready"] is True
        assert au["voice_config"]["model"] == "gpt-realtime-2.1"

        sreq = urllib.request.Request(
            f"{base}/api/audio/search-test",
            data=json.dumps({"query": "weather"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        sres = json.loads(urllib.request.urlopen(sreq).read().decode("utf-8"))
        assert sres["ok"] is True

        creq = urllib.request.Request(
            f"{base}/api/call/start",
            data=json.dumps({"brief": "问一下营业时间", "channel": "manual", "web_search": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        cres = json.loads(urllib.request.urlopen(creq).read().decode("utf-8"))
        assert cres["ok"] is True
        assert cres["web_search"] is True

        streq = urllib.request.Request(f"{base}/api/call/stop", data=b"{}",
                                       headers={"Content-Type": "application/json", "X-Writer-Token": cres["writer_token"]},
                                       method="POST")
        stres = json.loads(urllib.request.urlopen(streq).read().decode("utf-8"))
        assert stres["ok"] is True
    finally:
        srv.shutdown()
        srv.server_close()
        ctrl.close()


def test_voice_dtmf_and_smart_answer_gate():
    import numpy as np
    from iphone_hub.voice import (
        FRAME_SAMPLES,
        SAMPLE_RATE,
        SmartAnswerGate,
        generate_dtmf_pcm24,
        is_narrowband_ringback,
        pcm16_rms,
    )

    dtmf = generate_dtmf_pcm24("01#")
    assert len(dtmf) > 10000
    assert pcm16_rms(dtmf) > 1000.0

    # Pure 450Hz ringback tone must NOT open the answer gate
    t = np.arange(FRAME_SAMPLES * 4, dtype=np.float32) / SAMPLE_RATE
    ring = (np.sin(2.0 * np.pi * 450.0 * t) * 4000.0).astype(np.int16).tobytes()
    assert is_narrowband_ringback(ring) is True

    gate = SmartAnswerGate(rms_threshold=300.0, hold_frames=6)
    for i in range(12):
        seg = (np.sin(2.0 * np.pi * 450.0 * (np.arange(FRAME_SAMPLES) + i * FRAME_SAMPLES) / SAMPLE_RATE) * 4000.0).astype(np.int16).tobytes()
        assert gate.feed(seg) is None

    # Broadband speech-like signal (multi-harmonic + noise) MUST open the gate
    rng = np.random.default_rng(42)
    opened = None
    for i in range(10):
        ts = (np.arange(FRAME_SAMPLES) + i * FRAME_SAMPLES) / SAMPLE_RATE
        speech = (
            1800.0 * np.sin(2.0 * np.pi * 190.0 * ts)
            + 1400.0 * np.sin(2.0 * np.pi * 620.0 * ts)
            + 1100.0 * np.sin(2.0 * np.pi * 1450.0 * ts)
            + rng.normal(0.0, 900.0, size=FRAME_SAMPLES)
        )
        opened = gate.feed(np.clip(speech, -32767, 32767).astype(np.int16).tobytes())
        if opened:
            break
    assert opened is not None
    assert len(gate.take_preroll()) > 0


def test_pipewire_hfp_inspector():
    from iphone_hub.bt_audio import FROM_PHONE_SINK, TO_PHONE_SINK, inspect_pipewire_hfp

    fake_pw = [
        {"id": 10, "type": "PipeWire:Interface:Node", "info": {"props": {"node.name": FROM_PHONE_SINK, "media.class": "Audio/Sink"}}},
        {"id": 11, "type": "PipeWire:Interface:Node", "info": {"props": {"node.name": TO_PHONE_SINK, "media.class": "Audio/Sink"}}},
        {"id": 20, "type": "PipeWire:Interface:Node", "info": {"props": {"node.name": "bluez_input.AA_BB_CC_DD_EE_FF.0", "api.bluez5.profile": "headset-audio-gateway", "media.class": "Stream/Output/Audio"}}},
        {"id": 21, "type": "PipeWire:Interface:Node", "info": {"props": {"node.name": "bluez_output.AA_BB_CC_DD_EE_FF.1", "api.bluez5.profile": "headset-audio-gateway", "media.class": "Stream/Input/Audio"}}},
    ]
    assert inspect_pipewire_hfp(fake_pw)["hfp_call_active"] is False  # nodes without routes
    for node, direction in zip(fake_pw.copy(), ("in", "out", "out", "in")):
        node["info"]["state"] = "running"
        fake_pw.append({"id": node["id"] + 100, "type": "PipeWire:Interface:Port", "info": {"props": {
            "node.id": node["id"], "port.direction": direction, "port.name": "monitor" if node["id"] == 11 else "data",
        }}})
    for a, b in ((20, 10), (11, 21)):
        fake_pw.append({"type": "PipeWire:Interface:Link", "info": {
            "state": "active", "output-node-id": a, "input-node-id": b,
            "output-port-id": a + 100, "input-port-id": b + 100,
        }})
    st = inspect_pipewire_hfp(fake_pw)
    assert st["virtual_sinks_ready"] is True
    assert st["hfp_call_active"] is True
    assert len(st["hfp_inputs"]) == 1
    assert len(st["hfp_outputs"]) == 1


def test_red_hangup_detection_never_falls_back_to_coordinates(tmp_path: Path):
    import cv2
    import numpy as np
    from iphone_hub.config import Config
    from iphone_hub.server import HubController, find_red_hangup_button

    # Synthetic dark call screen with the characteristic red control in the bottom third.

    img = np.full((1080, 500, 3), 24, dtype=np.uint8)
    cv2.circle(img, (250, 907), 44, (55, 65, 235), -1)  # BGR crimson red
    cv2.putText(img, "00:01", (200, 98), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (245, 245, 245), 2, cv2.LINE_AA)
    spot = find_red_hangup_button(img)
    assert spot is not None
    assert abs(spot[0] - 500) <= 15
    assert abs(spot[1] - 840) <= 15

    # A screen without a detected control must not cause a speculative tap.
    hid = MockHID()
    ctrl = HubController(Config(runs_dir=tmp_path), hid=hid, screen=MockScreen(), mock=True)
    try:
        res = ctrl.hangup_call_on_device(force=True)
        assert res["hung_up"] is None and not res["ok"]
        assert not hid.history
    finally:
        ctrl.close()


@pytest.mark.parametrize("with_hfp", [False, True])
def test_install_linux_renders_repo_dir_into_systemd_units(tmp_path: Path, with_hfp):
    import os
    import shutil
    import stat
    import subprocess

    repo_root = Path(__file__).resolve().parent.parent
    ux_tpl = (repo_root / "deploy" / "systemd" / "iphone-hub-uxplay.service").read_text(encoding="utf-8")
    web_tpl = (repo_root / "deploy" / "systemd" / "iphone-hub-web.service").read_text(encoding="utf-8")

    for tpl in (ux_tpl, web_tpl):
        assert "%h/iphone-hub" not in tpl
        assert "~/iphone-hub" not in tpl
        assert "@REPO_DIR@" in tpl

    if os.name != "posix" or not shutil.which("bash"):
        return

    fake_repo = tmp_path / "custom apple-hid-agent"
    shutil.copytree(repo_root / "scripts", fake_repo / "scripts")
    shutil.copytree(repo_root / "deploy", fake_repo / "deploy")
    fake_cli = fake_repo / ".venv" / "bin" / "iphone-hub"
    fake_cli.parent.mkdir(parents=True)
    fake_cli.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    fake_cli.chmod(fake_cli.stat().st_mode | stat.S_IXUSR)

    fake_home = tmp_path / "home"
    fake_bin = tmp_path / "bin"
    fake_home.mkdir()
    fake_bin.mkdir()
    log_file = tmp_path / "systemctl.log"

    for tool in ("systemctl", "loginctl", "sleep"):
        stub = fake_bin / tool
        stub.write_text(
            f"#!/usr/bin/env bash\necho \"{tool} $*\" >> \"{log_file}\"\nexit 0\n",
            encoding="utf-8",
        )
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR)

    env = os.environ.copy()
    env["HOME"] = str(fake_home)
    env["USER"] = "tester"
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"

    res = subprocess.run(
        ["bash", str(fake_repo / "scripts" / "install-linux.sh"), *(["--with-hfp"] if with_hfp else [])],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert str(fake_repo.resolve()) in res.stdout

    resolved_repo = str(fake_repo.resolve())
    ux_rendered = (fake_home / ".config" / "systemd" / "user" / "iphone-hub-uxplay.service").read_text(encoding="utf-8")
    web_rendered = (fake_home / ".config" / "systemd" / "user" / "iphone-hub-web.service").read_text(encoding="utf-8")

    assert "@REPO_DIR@" not in ux_rendered
    assert "@REPO_DIR@" not in web_rendered
    assert f'ExecStart="{resolved_repo}/scripts/uxplay-runner.sh"' in ux_rendered
    assert f"WorkingDirectory={resolved_repo}" in web_rendered
    assert f'ExecStart="{resolved_repo}/.venv/bin/iphone-hub" serve' in web_rendered

    cli_link = fake_home / ".local" / "bin" / "iphone-hub"
    assert cli_link.is_symlink()
    assert cli_link.resolve() == fake_cli.resolve()
    assert (fake_home / ".config" / "pipewire" / "pipewire.conf.d" / "50-iphone-hub-audio.conf").is_file() is with_hfp
    assert (fake_home / ".config" / "wireplumber" / "wireplumber.conf.d" / "50-iphone-hub-bt.conf").is_file() is with_hfp

    calls = log_file.read_text(encoding="utf-8")
    assert ("systemctl --user restart pipewire wireplumber" in calls) is with_hfp
    if not with_hfp:
        assert not (fake_home / ".config" / "pipewire").exists()
        assert not (fake_home / ".config" / "wireplumber").exists()
    assert "systemctl --user daemon-reload" in calls
    assert "systemctl --user enable iphone-hub-uxplay.service iphone-hub-web.service" in calls
    assert "systemctl --user restart iphone-hub-uxplay.service iphone-hub-web.service" in calls
    assert "loginctl enable-linger tester" in calls


def test_voice_audio_stream_protocol_injection(tmp_path):
    from iphone_hub.audio_pipewire import PipeWireAudioStream
    from iphone_hub.ports import AudioBridge, AudioStream
    from iphone_hub.voice import FRAME_BYTES

    assert isinstance(PipeWireAudioStream(), AudioStream)
    frame = b"\x01\x00" * (FRAME_BYTES // 2)
    captured = asyncio.Queue()
    played = asyncio.Event()

    class FakeAudioStream:
        async def start(self):
            self.frames = asyncio.Queue()
            self.frames.put_nowait(frame)

        async def read_pcm(self, nbytes):
            assert nbytes == FRAME_BYTES
            return await self.frames.get()

        async def write_pcm(self, pcm):
            self.output = pcm
            played.set()

        async def close(self):
            self.closed = True

    async def send(raw):
        msg = json.loads(raw)
        if msg["type"] == "input_audio_buffer.append":
            await captured.put(msg["audio"])

    async def messages():
        audio = await asyncio.wait_for(captured.get(), timeout=2)
        yield json.dumps({"type": "response.output_audio.delta", "delta": audio})
        await asyncio.wait_for(played.wait(), timeout=2)

    stream = FakeAudioStream()
    bridge = Mock(spec=AudioBridge)
    bridge.ensure_route.return_value = {"hfp_call_active": True}
    cfg = VoiceCallConfig("test", "", runs_dir=tmp_path, wait_for_answer=False, ai_speak_first=False)
    session = VoiceCallSession(cfg, audio_stream=stream, audio_bridge=bridge)
    with patch("iphone_hub.voice.websockets.connect") as connect, patch(
        "iphone_hub.voice.asyncio.create_subprocess_exec"
    ) as spawn:
        ws = connect.return_value.__aenter__.return_value
        ws.recv = AsyncMock(side_effect=['{"type":"session.created"}', '{"type":"session.updated"}'])
        ws.send = send
        ws.__aiter__.side_effect = messages
        session._run_thread()
    spawn.assert_not_called()
    bridge.ensure_route.assert_called()
    assert session.state == "ended" and session.end_reason == "completed", session.end_reason
    assert stream.output == frame and stream.closed


def test_voice_module_reexports_compatible():
    from iphone_hub import voice, voice_dsp, voice_prompts

    for name in (
        "SAMPLE_RATE", "FRAME_MS", "FRAME_SAMPLES", "FRAME_BYTES", "DTMF_FREQS",
        "pcm16_rms", "is_narrowband_ringback", "generate_dtmf_pcm24", "SmartAnswerGate",
    ):
        assert getattr(voice, name) is getattr(voice_dsp, name)
    for name in ("perform_web_search", "build_call_instructions", "VoiceCallConfig"):
        assert getattr(voice, name) is getattr(voice_prompts, name)
    assert voice.VoiceCallSession is VoiceCallSession


def test_end_call_awaits_device_hangup(tmp_path):
    hangup = Mock()
    cfg = VoiceCallConfig("test", "", runs_dir=tmp_path, audio_mode="local")
    session = VoiceCallSession(cfg, on_end_call=hangup)
    ws = MagicMock()
    ws.recv = AsyncMock(side_effect=['{"type":"session.created"}', '{"type":"session.updated"}'])
    ws.send = AsyncMock()
    ws.close = AsyncMock()

    async def messages():
        for name in ("press_dtmf", "end_call"):
            yield json.dumps({"type": "response.function_call_arguments.done", "name": name})
        await asyncio.sleep(0)
        yield '{"type":"response.created"}'
        yield '{"type":"response.done"}'

    async def pending(*args):
        await asyncio.Event().wait()

    ws.__aiter__.side_effect = messages
    proc = Mock(returncode=0)
    session._async_dtmf = pending
    session._rx_audio_loop = pending
    session._tx_audio_loop = pending
    with patch("iphone_hub.voice.websockets.connect") as connect, patch(
        "asyncio.create_subprocess_exec", return_value=proc
    ):
        connect.return_value.__aenter__.return_value = ws
        session._run_thread()
    assert session.state == "ended", session.end_reason
    assert not session._tool_tasks and session._end_call_task.done()
    hangup.assert_called_once_with("")


def test_manual_call_writer_exclusive_without_dialing(tmp_path):
    ctrl = HubController(Config(runs_dir=tmp_path, audio_mode="bluetooth"), mock=True)
    with patch.object(ctrl, "start_run") as planner:
        rejected = ctrl.start_call(brief="test", target="123", auto_dial=True)
        assert not rejected["ok"] and "dialing was removed" in rejected["error"]
        assert ctrl._call is None and not ctrl.writers.active
        result = ctrl.start_call(brief="manual", target="123")
        assert result["ok"] and result["dial"] is None
        assert not ctrl.start_call(brief="duplicate")["ok"]
        with as_writer(result["writer_token"]):
            assert ctrl.stop_call()["ok"]
        second = ctrl.start_call(brief="new call")
        assert second["ok"] and second["call_id"] != result["call_id"]
        with as_writer(second["writer_token"]):
            assert ctrl.stop_call()["ok"]
        planner.assert_not_called()


def test_call_claim_before_worker_and_rollback(tmp_path):
    ctrl = HubController(Config(openai_api_key="test", runs_dir=tmp_path, audio_mode="bluetooth"), screen=Mock())
    with patch("threading.Thread.start", side_effect=RuntimeError("failed")):
        assert not ctrl.start_call(brief="test")["ok"]
        assert ctrl._call is None
    with patch("threading.Thread.start") as start:
        started = ctrl.start_call(brief="test")
        assert started["ok"]
        assert not ctrl.start_call(brief="duplicate")["ok"]
        start.assert_called_once()
        with as_writer(started["writer_token"]):
            ctrl.stop_call()


def test_cli_parser_keeps_retained_surface_and_observation():
    parser = cli.build_parser()
    commands = next(a.choices for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    assert list(commands) == [
        "doctor", "status", "bt", "search", "call", "call-stop", "hangup", "nudge", "dtmf",
        "bench", "observe", "home", "back", "clear", "tap", "swipe", "type", "key", "orient",
        "run", "serve", "mcp",
    ]
    parse = parser.parse_args
    assert vars(parse(["mcp"])) == dict(cmd="mcp", transport="stdio")
    assert vars(parse(["mcp", "--transport", "streamable-http"])) == dict(cmd="mcp", transport="streamable-http")
    assert vars(parse(["bt", "pair"])) == dict(cmd="bt", bt_cmd="pair", timeout=180)
    assert vars(parse(["tap", "12", "34", "--direct"])) == dict(cmd="tap", x=12, y=34, mock=False, direct=True)
    assert vars(parse(["call", "--brief", "hello", "--channel", "manual", "--no-search"])) == dict(
        cmd="call", brief="hello", channel="manual", target="", audio="bluetooth", voice="",
        no_search=True, no_wait=False, detach=False,
    )
    assert vars(parse(["run", "open app", "--max-steps", "7"])) == dict(
        cmd="run", goal="open app", mock=False, mock_image="", max_steps=7, direct=False,
    )
    assert vars(parse(["serve", "--port", "9000", "--mock"])) == dict(cmd="serve", host="", port=9000, mock=True)


def test_cli_module_reexports_and_patch_propagation():
    from iphone_hub import cmd_agent, cmd_call, cmd_device, cmd_diagnostics, daemon_client
    from iphone_hub.hid import SerialHID

    assert cli.Config is Config and cli.SerialHID is SerialHID
    assert cli.HubController is HubController and cli.create_server is create_server
    for module, names in (
        (daemon_client, "_daemon_base _daemon_request"),
        (cmd_diagnostics, "_cmd_exists _run_quick collect_doctor cmd_doctor _print_status cmd_status "
                          "_bench_ffmpeg_h264 cmd_bench"),
        (cmd_device, "_build_hid_payload cmd_hid cmd_bt"),
        (cmd_call, "cmd_search cmd_call cmd_call_ctl"),
        (cmd_agent, "_run_via_daemon cmd_run cmd_serve"),
    ):
        for name in names.split():
            assert getattr(cli, name) is getattr(module, name)

    cfg = Config(gemini_api_key="offline")
    parse = cli.build_parser().parse_args
    with patch.object(cli, "_daemon_request", return_value=None) as request, \
         patch("iphone_hub.device_session.SerialHID") as hid, patch.object(cli, "HubController") as ctrl:
        assert cmd_device.cmd_hid(parse(["tap", "1", "2"]), cfg) == 1
        request.assert_not_called()
        assert cmd_device.cmd_hid(parse(["tap", "1", "2", "--frame-id", "a", "--control-epoch", "b"]), cfg) == 1
        request.assert_called_once_with(cfg, "/api/kvm/status")
        assert cmd_agent.cmd_run(parse(["run", "test"]), cfg) == 1
        assert cli.cmd_status(parse(["status"]), cfg) == 1
        assert cli.cmd_call_ctl(parse(["hangup"]), cfg) == 1
        hid.assert_not_called()
        ctrl.assert_not_called()
        ctrl.return_value.manual.hid_status.return_value = {"ble_connected": False}
        assert cmd_agent.cmd_run(parse(["run", "test", "--direct"]), cfg) == 2
        ctrl.return_value.device.claim.assert_called_once()
        ctrl.return_value.close.assert_called_once()

    with patch.object(cli, "HubController") as controller, \
         patch.object(cli, "create_server", side_effect=ValueError("test")) as create:
        assert cmd_agent.cmd_serve(parse(["serve", "--mock"]), cfg) == 1
        controller.assert_called_once_with(cfg, mock=True)
        create.assert_called_once_with(controller.return_value, host=cfg.web_host, port=cfg.web_port)
        controller.return_value.close.assert_called_once_with()


def test_daemon_timeout_never_replays_action():
    cfg = Config(web_api_token="secret")
    parser = cli.build_parser()
    with patch("iphone_hub.daemon_client.http.client.HTTPConnection") as connection, \
         patch("iphone_hub.device_session.SerialHID") as hid, patch.object(cli, "HubController") as controller:
        request = connection.return_value.request
        request.side_effect = TimeoutError("timed out")
        assert cli.cmd_hid(parser.parse_args(["home", "--control-epoch", "epoch"]), cfg) == 1
        assert request.call_args.kwargs["headers"]["Authorization"] == "Bearer secret"
        assert cli.cmd_run(parser.parse_args(["run", "test"]), cfg) == 1
        assert cli.cmd_call_ctl(parser.parse_args(["hangup"]), cfg) == 1
        request.side_effect = None
        connection.return_value.getresponse.side_effect = TimeoutError("read timed out")
        request.reset_mock()
        result = cli._daemon_request(cfg, "/api/hid", {"action": "home"})
        assert result["outcome_unknown"] and "uncertain" in result["error"]
        request.assert_called_once()
        hid.assert_not_called()
        controller.assert_not_called()
        request.side_effect = ConnectionRefusedError()
        assert cli._daemon_request(cfg, "/api/hid", {}) is None


def test_unexpected_pw_cat_failure(tmp_path):
    from iphone_hub.audio_pipewire import PipeWireAudioStream

    stream = PipeWireAudioStream()
    session = VoiceCallSession(VoiceCallConfig("test", "", runs_dir=tmp_path), audio_stream=stream)
    rx, tx = Mock(), Mock()
    rx.stdout.read = AsyncMock(return_value=b"")
    tx.stdin.write.side_effect = BrokenPipeError()
    with patch("iphone_hub.voice.asyncio.create_subprocess_exec", side_effect=[rx, tx]):
        asyncio.run(stream.start())
    session.hfp_active = session.hfp_link_ready = True  # Exercise a running route, not the idle gate.
    session._tx_queue = asyncio.Queue()
    session._tx_queue.put_nowait(b"\0\0")
    with TestCase().assertRaisesRegex(RuntimeError, "RX"):
        asyncio.run(session._rx_audio_loop())
    with TestCase().assertRaisesRegex(RuntimeError, "TX"):
        asyncio.run(session._tx_audio_loop())


def test_pipewire_unknown_hfp_state(tmp_path):
    from iphone_hub.bt_audio import inspect_pipewire_hfp

    assert inspect_pipewire_hfp([])["hfp_call_active"] is None
    ctrl = HubController(Config(runs_dir=tmp_path), screen=Mock(), hid=MockHID())
    ctrl._screen.grab.return_value = None
    with patch("iphone_hub.server.inspect_pipewire_hfp", return_value={"pipewire_ok": False, "hfp_call_active": False}):
        assert not ctrl.hangup_call_on_device(force=False)["ok"]
        with patch("iphone_hub.server.time.perf_counter", side_effect=[0, 2]):
            result = ctrl.hangup_call_on_device(force=True)
            assert not result["ok"] and result["hung_up"] is None


def _offline_server(cfg, host):
    # Exercise the real handler over socketpair without opening a listening port.
    ctrl = HubController(cfg, mock=True, screen=Mock())
    ctrl._screen.latest_jpeg.return_value = None
    return _unbound_server(ctrl, host)


def _unbound_server(ctrl, host="127.0.0.1"):
    with patch.object(ThreadingHTTPServer, "server_bind"), patch.object(ThreadingHTTPServer, "server_activate"):
        server = create_server(ctrl, host, 8765)
        server.server_port = 8765
        return server


def _http(server, path, headers="", method="GET"):
    client, peer = socket.socketpair()
    with client, peer:
        body = "Content-Length: 2\r\n\r\n{}" if method == "POST" else "\r\n"
        client.sendall(f"{method} {path} HTTP/1.1\r\nHost: localhost:8765\r\nConnection: close\r\n{headers}{body}".encode())
        client.shutdown(socket.SHUT_WR)
        client.settimeout(2)
        server.process_request(peer, ("127.0.0.1", 1234))
        with client.makefile("rb") as response:
            return response.read().decode()


def test_web_auth_loopback_and_non_loopback(tmp_path):
    cfg = Config(runs_dir=tmp_path)
    for host in ("127.0.0.1", "localhost", "::1"):
        with _offline_server(cfg, host) as server:
            assert "200 OK" in _http(server, "/api/runs")
    with TestCase().assertRaisesRegex(ValueError, "WEB_API_TOKEN"):
        _offline_server(cfg, "0.0.0.0")
    cfg.web_allow_insecure_no_auth = True
    with _offline_server(cfg, "0.0.0.0") as server:
        assert "200 OK" in _http(server, "/api/runs")
    cfg.web_api_token = "secret"
    for host in ("127.0.0.1", "0.0.0.0"):
        with _offline_server(cfg, host) as server:
            for path in ("/", "/api/status", "/api/frame.jpg", "/api/stream.mjpg"):
                assert "401 Unauthorized" in _http(server, path)
            assert "401 Unauthorized" in _http(server, "/api/stop", method="POST")
            assert "200 OK" in _http(server, "/api/runs", "Authorization: Bearer secret\r\n")
            ui = _http(server, "/?token=secret")
            assert "HttpOnly" in ui and "SameSite=Strict" in ui
            cookie = "Cookie: " + ui.split("Set-Cookie: ")[1].split(";")[0] + "\r\n"
            assert "200 OK" in _http(server, "/api/runs", cookie)
            assert "415 " in _http(server, "/api/stop", cookie, "POST")
            headers = cookie + "Content-Type: application/json\r\n"
            assert "403 " in _http(server, "/api/stop", headers + "Origin: http://other\r\n", "POST")
            assert "200 OK" in _http(server, "/api/stop", headers + "Origin: http://localhost:8765\r\n", "POST")


def test_idle_stream_exits_on_disconnect_and_close(tmp_path):
    with _offline_server(Config(runs_dir=tmp_path), "localhost") as server, patch("iphone_hub.server.time") as clock:
        clock.monotonic.side_effect = [0, 31]
        with patch("iphone_hub.server.select.select") as poll:
            assert "200 OK" in _http(server, "/api/stream.mjpg")
            poll.assert_not_called()
    for disconnect in (True, False):
        with _offline_server(Config(runs_dir=tmp_path), "localhost") as server:
            client, peer = socket.socketpair()
            with client, peer:
                client.settimeout(2)
                client.sendall(b"GET /api/stream.mjpg HTTP/1.1\r\nHost: localhost:8765\r\n\r\n")
                worker = threading.Thread(target=server.finish_request, args=(peer, ("localhost", 1)), daemon=True)
                worker.start()
                assert b"200 OK" in client.recv(4096)
                if disconnect:
                    client.close()
                else:
                    server.server_close()
                worker.join(2)
                assert not worker.is_alive()


def test_ports_protocol_conformance_and_injection(tmp_path):
    from iphone_hub.hid import HIDBackend, SerialHID
    from iphone_hub.audio_pipewire import PipeWireAudioBridge
    from iphone_hub.ports import AudioBridge, HIDActuator, ScreenSource
    from iphone_hub.screen import ScreenBackend, UxPlayScreen

    class MockAudioBridge:
        def status(self):
            return {"source": "offline"}

        def ensure_route(self):
            return {"ok": True, "route": "offline"}

        def enable_pairing(self, timeout_s=180):
            return {"ok": True, "timeout": timeout_s}

        def inspect_hfp(self):
            return {"pipewire_ok": True, "hfp_call_active": False, "native_call_active": False}

    screen, hid, audio = MockScreen(), MockHID(), MockAudioBridge()
    assert ScreenBackend is ScreenSource and HIDBackend is HIDActuator
    # Check the real classes without opening a serial port or creating /dev/shm.
    assert issubclass(UxPlayScreen, ScreenSource) and isinstance(screen, ScreenSource)
    assert issubclass(SerialHID, HIDActuator) and isinstance(hid, HIDActuator)
    assert isinstance(PipeWireAudioBridge(), AudioBridge) and isinstance(audio, AudioBridge)

    ctrl = HubController(Config(runs_dir=tmp_path), screen=screen, hid=hid, audio=audio)
    try:
        status = ctrl.get_status()
        assert status["ready"] and status["audio"]["source"] == "offline"
        ended = ctrl.hangup_call_on_device(force=False)
        assert ended["hung_up"] is None and not ended["ok"]  # No ACK, visual or verified SCO release.
        assert ended["goal_verification"] == "unverified" and ended["outcome"] == "rejected"
        assert ended["observation"] == "not_attempted" and not ended["attempts"]
        assert not hid.history
        with _unbound_server(ctrl) as server:
            headers = "Content-Type: application/json\r\n"
            route = _http(server, "/api/audio/bt-route", headers, "POST")
            pair = _http(server, "/api/audio/bt-pair", headers, "POST")
            assert json.loads(route.split("\r\n\r\n", 1)[1])["route"] == "offline"
            assert json.loads(pair.split("\r\n\r\n", 1)[1])["timeout"] == 180
    finally:
        ctrl.close()


def test_server_module_reexports_compatible(tmp_path):
    from iphone_hub import call_detection, controller, server, web_ui

    assert server.HubController is controller.HubController
    assert server.WEB_UI_HTML is web_ui.WEB_UI_HTML
    assert server.find_red_hangup_button is call_detection.find_red_hangup_button

    for module in (server, controller):
        ctrl = HubController(Config(runs_dir=tmp_path, audio_mode="bluetooth"), mock=True)
        with patch.object(module, "ensure_hfp_routing") as route, patch.object(module, "VoiceCallSession") as session:
            assert ctrl.audio.ensure_route() is route.return_value
            route.assert_called_once_with()
            assert ctrl.start_call(brief="offline")["ok"]
            session.assert_called_once()
            ctrl.close()


@pytest.mark.parametrize("state", ["black", "stale", "disconnected", "probe_unknown"])
def test_black_out_blocks_manual_actions(tmp_path, state):
    screen, hid = MockScreen(), MockHID()
    ctrl = HubController(Config(runs_dir=tmp_path), screen=screen, hid=hid, mock=True)
    screen.status = Mock(return_value={**screen.status(), "has_frame": False, "frame_state": state})
    if state == "probe_unknown":
        screen.status.side_effect = TimeoutError("probe failed")
    assert not ctrl.get_status()["ready"]
    for request in (
        {"action": "tap", "x": 1, "y": 2}, {"action": "hold", "x": 1, "y": 2},
        {"action": "swipe", "x1": 1, "y1": 2, "x2": 3, "y2": 4},
        {"action": "pinch", "cx": 10, "cy": 20, "r1": 5, "r2": 6},
        {"action": "type", "text": "test"}, {"action": "key", "combo": "enter"},
        {"action": "clear"}, {"action": "back"}, {"action": "orient", "value": 0},
        {"action": "auto_orient"},
    ):
        assert not ctrl.execute_hid(request)["ok"]
    assert ctrl.hangup_call_on_device()["hung_up"] is None
    assert not hid.history
    screen.status.reset_mock()
    assert ctrl.execute_hid({"action": "status"})["ble_connected"]
    assert ctrl.execute_hid({"action": "home", "control_epoch": ctrl.manual.epoch})["ok"]
    assert hid.history == ["home"]
    screen.status.assert_not_called()


def test_managed_type_rechecks_before_enter(tmp_path):
    screen, hid = MockScreen(), MockHID()
    ctrl = HubController(Config(runs_dir=tmp_path), screen=screen, hid=hid, mock=True)
    _, headers = ctrl.manual.frame()
    screen.status = Mock(side_effect=[screen.status(), TimeoutError("probe failed")])
    result = ctrl.execute_hid({"action": "type", "text": "abc", "enter": True,
                               "control_epoch": headers["X-Control-Epoch"], "frame_id": headers["X-Frame-Id"]})
    assert not result["ok"] and hid.history == ["w:abc"]


def test_hangup_does_not_tap_on_frame_failure(tmp_path):
    screen, hid, audio = MockScreen(), MockHID(), Mock()
    audio.inspect_hfp.return_value = {"pipewire_ok": True, "hfp_link_ready": True,
                                      "hfp_call_active": True, "selected_address": "phone"}
    ctrl = HubController(Config(runs_dir=tmp_path), screen=screen, hid=hid, audio=audio)
    screen.grab = Mock(side_effect=TimeoutError("no frame"))
    result = ctrl.hangup_call_on_device(force=True)
    assert not result["ok"] and result["hung_up"] is None
    assert hid.history == []


@pytest.mark.parametrize("event", ["before_start", "changed", "probe_error", "reconnected", "after_tap", "cancelled"])
def test_screen_guard_at_start_decision_and_between_actions(tmp_path, event):
    screen, hid, brain, stop = MockScreen(), MockHID(), Mock(grid_ms=0, early=False), threading.Event()

    def decide(**kwargs):
        if event == "changed":
            screen._full[:] = 60
        elif event == "probe_error":
            screen.status = Mock(side_effect=TimeoutError("ss"))
        elif event == "reconnected":
            screen.status = Mock(return_value={**screen.status(), "frame_generation": "new"})
        elif event == "cancelled":
            stop.set()
        return BrainReply("mock", "", "", None, [ParsedAction("tap", "tap 10 20", {"x": 10, "y": 20}), ParsedAction("key", "key enter", {"combo": "enter"})], 1)

    if event == "before_start":
        screen.status = Mock(return_value={"airplay_connected": True, "has_frame": False})
    if event == "after_tap":
        original = hid.tap

        def lose_frame(*args):
            screen.status = Mock(return_value={"airplay_connected": True, "has_frame": False})
            return original(*args)
        hid.tap = lose_frame
    brain.decide.side_effect = decide
    loop = AgentLoop(screen, hid, brain, RunLogger(tmp_path, run_id="guard", goal="test"),
                     LoopConfig(max_steps=1), stop_event=stop)
    summary = loop.run("test")
    assert summary["status"] == ("cancelled" if event == "cancelled" else "interrupted")
    assert hid.history == (["tap 10 20 45"] if event == "after_tap" else [])
    if event == "before_start":
        brain.decide.assert_not_called()


def test_hangup_probe_fails_after_hsv_detection(tmp_path):
    hid, audio = MockHID(), Mock()
    ctrl = HubController(Config(runs_dir=tmp_path), screen=MockScreen(), hid=hid, audio=audio)
    audio.inspect_hfp.side_effect = [{"pipewire_ok": True, "hfp_call_active": True, "hfp_link_ready": True,
                                      "selected_address": "phone"}, TimeoutError("pw")]
    with patch("iphone_hub.server.find_red_hangup_button", return_value=(420, 800)) as locate:
        result = ctrl.hangup_call_on_device(force=False)
    locate.assert_called_once()
    assert not result["ok"] and result["hung_up"] is None
    assert audio.inspect_hfp.call_count == 2 and hid.history == []


@pytest.mark.parametrize("force", [False, True])
def test_device_hangup_without_target_never_taps(tmp_path, force):
    hid, audio = MockHID(), Mock()
    ctrl = HubController(Config(runs_dir=tmp_path), screen=MockScreen(), hid=hid, audio=audio)
    audio.inspect_hfp.return_value = {"pipewire_ok": True, "hfp_call_active": True, "hfp_link_ready": True,
                                      "selected_address": "phone"}
    with patch("iphone_hub.server.find_red_hangup_button", return_value=None):
        result = ctrl.hangup_call_on_device(force=force)
    assert not result["ok"] and result["hung_up"] is None
    assert "not confirmed" in result["error"].lower()
    assert result["attempts"] == [] and hid.history == []


def test_device_hangup_routed_after_ack_unknown_without_retry(tmp_path):
    hid, audio = MockHID(), Mock()
    ctrl = HubController(Config(runs_dir=tmp_path), screen=MockScreen(), hid=hid, audio=audio)
    audio.inspect_hfp.return_value = {"pipewire_ok": True, "hfp_call_active": True, "selected_address": "phone",
                                      "hfp_link_ready": True}
    _, headers = ctrl.manual.frame()
    ctrl.manual.confirm_device(headers["X-Control-Epoch"], headers["X-Frame-Id"])
    with patch("iphone_hub.server.find_red_hangup_button", return_value=(600, 700)), \
         patch("iphone_hub.controller.time") as clock:
        clock.perf_counter.side_effect = [0, 2]
        result = ctrl.hangup_call_on_device()
    assert not result["ok"] and result["hung_up"] is None
    assert hid.history == ["tap 600 700 45"]
    assert result["outcome"] == "sent" and result["goal_verification"] == "unverified"


def test_audio_and_hangup_rest_contract_on_hfp_loss(tmp_path):
    audio, hid = Mock(), MockHID()
    audio.status.return_value = {
        "bt_audio_ready": True, "hfp_link_ready": False,
        "pipewire": {"from_phone_ready": False, "to_phone_ready": False, "hfp_call_active": False},
    }
    audio.inspect_hfp.return_value = {"pipewire_ok": True, "hfp_link_ready": False, "hfp_call_active": False}
    ctrl = HubController(Config(runs_dir=tmp_path), screen=MockScreen(), hid=hid, audio=audio)
    with _unbound_server(ctrl) as server:
        status = json.loads(_http(server, "/api/audio/status").split("\r\n\r\n", 1)[1])
        assert status["call"]["state"] == "idle" and status["call"]["transcript"] == []
        assert status["bt_audio_ready"] and status["hfp_link_ready"] is False
        assert status["pipewire"]["hfp_call_active"] is False
        body = _http(server, "/api/call/hangup", "Content-Type: application/json\r\n", "POST")
        result = json.loads(body.split("\r\n\r\n", 1)[1])
        assert result["ok"] and "call_id" in result
        assert not result["hangup"]["ok"] and result["hangup"]["hung_up"] is None
        assert not hid.history
