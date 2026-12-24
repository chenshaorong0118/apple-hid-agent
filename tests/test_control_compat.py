"""Offline CLI and device ownership tests, including a second interpreter."""

import json
import os
import subprocess
import sys
import threading
from unittest.mock import Mock, patch

import numpy as np
import pytest

from iphone_hub import cli
from iphone_hub.config import Config
from iphone_hub.controller import HubController
from iphone_hub.device_session import DeviceBusy, DeviceLock
from iphone_hub.hid import HIDResult, MockHID
from iphone_hub.screen import MockScreen
from iphone_hub.server import create_server


@pytest.fixture
def rig(tmp_path):
    screen = MockScreen.__new__(MockScreen)
    screen._full = np.full((128, 64, 3), 135, np.uint8)
    ctrl = HubController(Config(runs_dir=tmp_path, audio_mode="bluetooth"), screen=screen, hid=MockHID(), mock=True)
    try:
        yield ctrl
    finally:
        ctrl.close()


def test_cli_image_is_the_original_authority(rig, tmp_path, capsys):
    cfg = rig.cfg
    cfg.web_api_token = "test"
    parse = cli.build_parser().parse_args
    path = tmp_path / "observe.jpg"
    with create_server(rig, port=0) as server:
        cfg.web_port = server.server_port
        worker = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        worker.start()
        try:
            assert cli.cmd_hid(parse(["observe", "--output", str(path)]), cfg) == 0
            info = json.loads(capsys.readouterr().out)
            assert path.read_bytes() == rig._screen.live_jpeg().raw
            tap = parse(["tap", "45", "888", "--control-epoch", info["control_epoch"], "--frame-id", info["frame_id"]])
            rig._screen._full.fill(220)
            assert cli.cmd_hid(tap, cfg) == 1
            assert not rig._hid.history
            rig._screen._full.fill(135)
            assert cli.cmd_hid(tap, cfg) == 1  # Reverted pixels cannot resurrect the ticket.
            assert cli.cmd_hid(parse(["observe", "--output", str(path)]), cfg) == 1
            capsys.readouterr()
            assert cli.cmd_hid(parse(["observe", "--output", str(tmp_path / "second.jpg")]), cfg) == 0
            info = json.loads(capsys.readouterr().out)
            tap.frame_id = info["frame_id"]
            assert cli.cmd_hid(tap, cfg) == 0
            assert cli.cmd_hid(tap, cfg) == 1
            assert rig._hid.history == ["tap 45 888 45"]
        finally:
            server.shutdown()
            worker.join(3)


def test_cli_preserves_partial_clear_on_server_503(rig, tmp_path, capsys):
    cfg = rig.cfg
    parse = cli.build_parser().parse_args
    with create_server(rig, port=0) as server:
        cfg.web_port = server.server_port
        worker = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        worker.start()
        try:
            assert cli.cmd_hid(parse(["observe", "--output", str(tmp_path / "before.jpg")]), cfg) == 0
            info = json.loads(capsys.readouterr().out)
            clear = parse(["clear", "--control-epoch", info["control_epoch"], "--frame-id", info["frame_id"]])
            with patch.object(rig._hid, "key", side_effect=[
                HIDResult(True, "private-key", "private-reply", 1), TimeoutError("private-error"),
            ]) as key:
                assert cli.cmd_hid(clear, cfg) == 1
                result = json.loads(capsys.readouterr().out)
                assert result["outcome_unknown"] and result["partial"] and not result["ok"]
                assert [step["outcome"] for step in result["steps"]] == ["sent", "outcome_unknown"]
                assert "private-" not in str(result)
                assert cli.cmd_hid(clear, cfg) == 1
                assert key.call_count == 2
        finally:
            server.shutdown()
            worker.join(3)


def test_explicit_direct_one_process_and_no_ticket_rebinding(rig, tmp_path, capsys, monkeypatch):
    parse = cli.build_parser().parse_args
    path = tmp_path / "direct.jpg"
    driver = rig._hid

    def reply(_limit):
        data = json.loads(capsys.readouterr().out)
        assert path.read_bytes() == rig._screen.live_jpeg().raw
        return json.dumps({"action": "tap", "x": 33, "y": 44,
                           "control_epoch": data["control_epoch"], "frame_id": data["frame_id"]}).encode()

    stdin = Mock()
    stdin.buffer.readline.side_effect = reply
    monkeypatch.setattr(sys, "stdin", stdin)
    with patch.object(cli, "HubController", return_value=rig) as factory, patch.object(rig.device, "claim") as claim:
        assert cli.cmd_hid(parse(["tap", "33", "44", "--direct"]), rig.cfg) == 1
        factory.assert_not_called()
        capsys.readouterr()
        assert cli.cmd_hid(parse(["observe", "--direct", "--output", str(path)]), rig.cfg) == 0
        claim.assert_called_once()
    assert driver.history == ["tap 33 44 45"] and rig._closed


def test_direct_cannot_steal_lazy_daemon_ownership_or_reopen_on_failure(tmp_path):
    cfg = Config(serial_port="fake", runs_dir=tmp_path)
    daemon = HubController(cfg, screen=Mock())
    direct = HubController(cfg, screen=Mock())
    daemon.device._claim = DeviceLock(cfg.serial_port, tmp_path)
    direct.device._claim = DeviceLock(cfg.serial_port, tmp_path)
    check = """
import sys
from pathlib import Path
from iphone_hub.device_session import DeviceLock, DeviceBusy
try:
    DeviceLock('fake', Path(sys.argv[1])).acquire()
except DeviceBusy:
    sys.exit(17)
"""
    try:
        with patch("iphone_hub.device_session.SerialHID") as serial, create_server(daemon, port=0):
            with pytest.raises(DeviceBusy):
                direct.device.claim()
            with pytest.raises(DeviceBusy):
                direct._get_hid()
            command = [sys.executable, "-B", "-c", check, str(tmp_path)]
            assert subprocess.run(command, timeout=20).returncode == 17
            serial.assert_not_called()
        daemon.close()
        direct.device.claim()
    finally:
        direct.close()
        daemon.close()
    assert subprocess.run(command, timeout=20).returncode == 0


@pytest.mark.skipif(os.name != "posix", reason="POSIX shared inventory and real port locks")
def test_auto_discovery_cannot_compete_with_explicit_ports_or_symlink_aliases(tmp_path):
    first, alias, second = tmp_path / "port-A", tmp_path / "by-id", tmp_path / "port-B"
    first.touch()
    second.touch()
    alias.symlink_to(first)
    explicit, same, other, auto = (DeviceLock(str(port), tmp_path) for port in (first, alias, second, ""))
    try:
        explicit.acquire()
        other.acquire()
        with pytest.raises(DeviceBusy):
            same.acquire()
        with pytest.raises(DeviceBusy):
            auto.acquire()
        explicit.close()
        same.acquire()
        same.close()
        other.close()
        auto.acquire()
        with pytest.raises(DeviceBusy):
            explicit.acquire()
        auto.close()
        explicit.acquire()
    finally:
        for lock in (explicit, same, other, auto):
            lock.close()


def test_cli_refuses_unversioned_daemon_and_lost_ack_is_not_replayed(capsys):
    args = cli.build_parser().parse_args(["home", "--control-epoch", "test"])
    old = {"ok": True, "control_epoch": "test"}
    supported = {**old, "control_capabilities": {"hid_version": 2}}
    with patch.object(cli, "_daemon_request", side_effect=[old, supported, {}]) as http, \
            patch.object(cli, "HubController") as direct:
        assert cli.cmd_hid(args, Config()) == 1 and http.call_count == 1
        capsys.readouterr()
        assert cli.cmd_hid(args, Config()) == 1
        assert json.loads(capsys.readouterr().out)["outcome_unknown"]
        assert [call.args[1] for call in http.call_args_list] == ["/api/kvm/status"] * 2 + ["/api/hid"]
        direct.assert_not_called()


def test_detached_call_writer_private_file_can_only_control_its_call(rig, tmp_path, capsys):
    cfg = rig.cfg
    cfg.web_api_token = "test"
    parse = cli.build_parser().parse_args
    path = tmp_path / "grant.json"
    grant = ["--writer-file", str(path)]
    with create_server(rig, port=0) as server:
        cfg.web_port = server.server_port
        worker = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        worker.start()
        try:
            start = parse(["call", "--brief", "offline", "--channel", "manual", "--detach", *grant])
            assert cli.cmd_call(start, cfg) == 0
            token = json.loads(path.read_text("utf8"))["writer"]
            assert len(token) == 64 and token not in str(capsys.readouterr())
            assert cli.cmd_call_ctl(parse(["call-stop"]), cfg) != 0
            assert rig._call.snapshot()["active"]
            capsys.readouterr()
            assert cli.cmd_hid(parse(["observe", "--output", str(tmp_path / "fresh.jpg"), *grant]), cfg) == 0
            ids = json.loads(capsys.readouterr().out)
            command = ["tap", "5", "6", "--control-epoch", ids["control_epoch"], "--frame-id", ids["frame_id"]]
            assert cli.cmd_hid(parse(command), cfg) == 1
            assert cli.cmd_hid(parse(command + grant), cfg) == 0
            assert rig._hid.history == ["tap 5 6 45"]
            assert cli.cmd_call_ctl(parse(["call-stop", *grant]), cfg) == 0
            assert cli.cmd_call(start, cfg) != 0  # Exclusive creation fails before starting another session.
            assert not rig.writers.active
            assert json.loads(path.read_text("utf8"))["writer"] == token
            assert rig.start_call(brief="replacement", auto_dial=False)["ok"]
            assert cli.cmd_call_ctl(parse(["call-stop", *grant]), cfg) != 0
            assert rig._call.snapshot()["active"] and token not in str(capsys.readouterr())
        finally:
            server.shutdown()
            worker.join(3)


@pytest.mark.skipif(os.name != "posix", reason="POSIX by-id aliases")
def test_late_serial_alias_blocks_direct_claim_until_release(tmp_path):
    alias, port = tmp_path / "by-id", tmp_path / "ttyACM0"
    hub, direct = DeviceLock(str(alias), tmp_path), DeviceLock(str(port), tmp_path)
    try:
        hub.acquire()
        port.touch()
        alias.symlink_to(port)
        with pytest.raises(DeviceBusy):
            direct.acquire()
        hub.close()
        direct.acquire()
    finally:
        hub.close()
        direct.close()


@pytest.mark.skipif(os.name != "posix", reason="POSIX by-id aliases")
def test_reconnect_cannot_follow_alias_to_another_claim(tmp_path):
    first, second, alias = (tmp_path / item for item in ("ttyACM0", "ttyACM1", "by-id"))
    first.touch()
    second.touch()
    alias.symlink_to(first)
    hub = HubController(Config(serial_port=str(alias), runs_dir=tmp_path), screen=Mock())
    hub.device._claim = DeviceLock(str(alias), tmp_path)
    try:
        with patch("iphone_hub.hid.serial.Serial") as serial:
            driver = hub.device.actuator()
            assert serial.call_args.args[0] == str(first.resolve())
            alias.unlink()
            alias.symlink_to(second)
            with pytest.raises(DeviceBusy):
                driver._connect()
            serial.assert_called_once()
    finally:
        hub.close()
