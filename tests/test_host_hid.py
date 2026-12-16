import asyncio
import os
import struct
import sys
from unittest.mock import AsyncMock, Mock

import pytest

from iphone_hub import cli, host_hid
from iphone_hub.config import Config
from iphone_hub.controller import HubController
from iphone_hub.hid import MockHID
from iphone_hub.screen import MockScreen


class FakeRadio:
    def __init__(self):
        self.sent = []
        self.subscriptions = {"phone": {1, 2, 3, 4}}

    async def start(self):
        self.closed = False

    async def close(self):
        self.closed = True

    async def peers(self):
        return self.subscriptions

    async def notify(self, peer, i, value):
        assert peer == "phone"
        assert len(value) == host_hid.SIZES[i]
        self.sent.append((i, value))


@pytest.mark.parametrize("pin", ["", "wrong", "phone"])
def test_only_pinned_subscriber_receives_input(pin):
    radio = FakeRadio()
    hid = host_hid.HostHID(pin, radio)
    try:
        assert hid.status_info()["candidates"] == ["phone"]
        if pin != "phone":
            assert not hid.home().ok
            assert not radio.sent
            return
        hid.set_orient(1)
        assert hid.tap(100, 300, 1).ok
        assert struct.unpack_from("<BBHH", radio.sent[0][1]) == (1, 0, 7000, 1000)
        assert radio.sent[-1] == (1, bytes(13))
        assert hid.type_text("猫").ok
        assert radio.sent[-2:] == [(4, "猫".encode("utf-16-le")), (4, bytes(2))]
        radio.subscriptions["phone"].remove(4)
        assert not hid.type_text("x").ok
        radio.subscriptions.clear()
        assert not hid.home().ok
    finally:
        hid.close()
    assert radio.closed


def test_all_firmware_orientations():
    for index, expected in enumerate([(1000, 3000), (7000, 1000), (3000, 9000), (9000, 7000)]):
        report = host_hid.touch([(100, 300)], index)
        assert struct.unpack_from("<HH", report, 2) == expected


def test_no_replay_after_disconnect():
    radio = FakeRadio()
    radio.notify = AsyncMock(side_effect=[OSError(), None])
    hid = host_hid.HostHID("phone", radio)
    try:
        assert hid.home().outcome_unknown
        assert [call.args[2] for call in radio.notify.call_args_list] == [b"@\0", bytes(2)]
    finally:
        hid.close()


def test_manual_control_without_keys_or_audio(tmp_path, monkeypatch):
    for name in ("HFP_ENABLED", "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY", "VISION_BACKEND"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    cfg = Config.load(tmp_path / "absent")
    assert not cfg.hfp_enabled and not cfg.model_configured
    hub = HubController(cfg, screen=MockScreen(), hid=MockHID())
    try:
        state = hub.get_status()
        assert state["ready"] and state["audio"]["disabled"]
        assert hub.execute_hid({"action": "home"})["ok"]
        assert "OPENAI_API_KEY" in hub.start_run("test")["error"]
        assert not hub.start_call(brief="test")["ok"]
        assert not hub.audio.enable_pairing()["ok"]
        cfg.openai_api_key = "test"
        assert cfg.model_configured
        cfg.vision_backend = "live"
        assert not cfg.model_configured
        assert "GEMINI_API_KEY" in hub.start_run("test")["error"]
        cfg.gemini_api_key = "test"
        cfg.openai_api_key = ""
        assert cfg.model_configured
    finally:
        hub.close()


def test_hfp_auto_requires_both_project_files(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HFP_ENABLED", "auto")
    for path in ("pipewire/pipewire.conf.d/50-iphone-hub-audio.conf",
                 "wireplumber/wireplumber.conf.d/50-iphone-hub-bt.conf"):
        assert not Config.load(tmp_path / "absent").hfp_enabled
        file = tmp_path / ".config" / path
        file.parent.mkdir(parents=True)
        file.touch()
    assert Config.load(tmp_path / "absent").hfp_enabled
    monkeypatch.setenv("HFP_ENABLED", "0")
    assert not Config.load(tmp_path / "absent").hfp_enabled


def test_host_never_falls_back_to_serial(monkeypatch):
    monkeypatch.setattr(cli, "_daemon_request", lambda *a, **kw: None)
    monkeypatch.setattr(cli, "SerialHID", lambda **kw: pytest.fail("unexpected serial"))
    cfg = Config(hid_backend="host")
    parse = cli.build_parser().parse_args
    assert cli.cmd_hid(parse(["home"]), cfg) == 2
    assert cli.cmd_run(parse(["run", "test"]), cfg) == 2
    assert cli.cmd_status(parse(["status"]), cfg) == 2


@pytest.mark.skipif(not os.getenv("HOST_HID_SMOKE"), reason="requires host-hid extra")
def test_native_bindings_without_advertising():
    radio = host_hid.radio()
    if sys.platform == "darwin":
        from iphone_hub.host_mac import build_service
        assert len(build_service()[1]) == len(host_hid.ATTRS)
    elif sys.platform == "win32":
        from iphone_hub.host_windows import gatt
        from iphone_hub.win_screen import WindowsScreen
        from windows_capture import WindowsCapture
        assert WindowsScreen and WindowsCapture and gatt.GattServiceProvider
    else:
        from iphone_hub.host_linux import Characteristic
        radio.inputs = {1: Characteristic(*host_hid.ATTRS[3])}
        radio.inputs[1].active = True
        radio.adapter = "/org/bluez/hci0"
        props = dict(Paired=Mock(value=True), Connected=Mock(value=True), Address=Mock(value="a"))
        devices = {radio.adapter+"/a": {"org.bluez.Device1": props}}
        radio.manager = AsyncMock()
        radio.manager.call_get_managed_objects.return_value = devices
        assert asyncio.run(radio.peers()) == {host_hid.fingerprint("a"): {1}}
        devices[radio.adapter+"/b"] = devices[radio.adapter+"/a"]
        assert not asyncio.run(radio.peers())
