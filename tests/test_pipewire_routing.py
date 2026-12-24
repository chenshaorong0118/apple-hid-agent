"""Offline checks for pw-cat, periodic routing and PCM lifecycle."""
import asyncio
import json
from unittest.mock import AsyncMock, Mock, patch

import pytest

from iphone_hub import bt_audio as bt
from iphone_hub.audio_pipewire import PipeWireAudioStream


@pytest.mark.parametrize("mode,src,sink", [
    ("bluetooth", bt.FROM_PHONE_SINK, bt.TO_PHONE_SINK),
    ("usb", "usb-input", "usb-output"),
    ("local", None, None),
])
@pytest.mark.parametrize("probe,explicit", [
    ((0, "--record --playback --format --raw-other"), False),
    ((0, "--record --playback --format -a, --raw\n"), True),
    ((0, "malformed"), True),
    ((-1, "timeout"), True),
])
def test_pw_cat_uses_stdio_pcm(mode, src, sink, probe, explicit):
    bridge = Mock()
    bridge.inspect_hfp.return_value = {"usb_sources": [{"name": src, "device.id": 8}],
                                       "usb_sinks": [{"name": sink, "device.id": 8}]}
    stream = PipeWireAudioStream(mode, bridge)
    with patch.object(bt, "_run", return_value=probe) as run, \
            patch("asyncio.create_subprocess_exec", new_callable=AsyncMock) as spawn:
        asyncio.run(stream.start())
    run.assert_called_once_with(["pw-cat", "--help"], timeout=2.0)
    assert spawn.await_count == 2
    for invocation, direction, target in zip(spawn.await_args_list, ("--record", "--playback"), (src, sink)):
        args = list(invocation.args)
        assert ("--raw" in args) == explicit
        if explicit:
            args.remove("--raw")
        assert args[:8] == ["pw-cat", direction, "--rate", "24000", "--channels", "1", "--format", "s16"]
        assert args[-1] == "-"
        assert (args[args.index("--target") + 1] if "--target" in args else None) == target


@pytest.mark.parametrize("left,right,allowed", [
    (7, "7", True), (7, 8, False), (7, None, False), (None, None, False), (False, 0, False),
    (4294967295, 4294967295, False),
])
def test_usb_identity_from_pipewire_graph(left, right, allowed):
    def node(oid, kind, device):
        props = {"node.name": f"usb-{kind}", "media.class": f"Audio/{kind}"}
        if device is not None:
            props["device.id"] = device
        return {"type": "PipeWire:Interface:Node", "id": oid, "info": {"props": props}}

    bridge = Mock()
    bridge.inspect_hfp.return_value = bt.inspect_pipewire_hfp([node(10, "Source", left), node(20, "Sink", right)])
    stream = PipeWireAudioStream("usb", bridge)
    with patch.object(bt, "_run", return_value=(0, "")) as probe:
        if allowed:
            rx, tx = stream._resolve_pw_targets()
            assert "usb-Source" in rx and "usb-Sink" in tx
        else:
            with pytest.raises(RuntimeError, match="device"):
                stream._resolve_pw_targets()
            probe.assert_not_called()


def test_close_terminates_drains_kills_and_reaps_once():
    stream = PipeWireAudioStream()
    rx = stream._rx_proc = Mock(returncode=None)
    tx = stream._tx_proc = Mock(returncode=None)
    rx.terminate.side_effect = ProcessLookupError()
    rx.communicate = AsyncMock()
    tx.communicate = AsyncMock(side_effect=[asyncio.TimeoutError, None])
    asyncio.run(stream.close())
    asyncio.run(stream.close())
    assert stream._rx_proc is stream._tx_proc is None
    tx.stdin.close.assert_called_once_with()
    rx.communicate.assert_awaited_once_with()
    rx.kill.assert_not_called()
    tx.terminate.assert_called_once_with()
    tx.kill.assert_called_once_with()
    assert tx.communicate.await_count == 2


def test_exited_rx_still_drains_buffered_stdout():
    async def exercise():
        stream = PipeWireAudioStream()
        rx = stream._rx_proc = Mock(returncode=0, stdout=asyncio.StreamReader())
        rx.stdout.feed_data(b"x" * 140_000)
        rx.stdout.feed_eof()
        rx.communicate = rx.stdout.read
        await stream.close()
        assert rx.stdout.at_eof()
        rx.terminate.assert_not_called()

    asyncio.run(exercise())


def test_close_during_pending_read_and_final_cleanup():
    async def exercise():
        stream = PipeWireAudioStream()
        rx = stream._rx_proc = Mock(returncode=None, stdout=asyncio.StreamReader())
        rx.communicate = rx.stdout.read
        active = asyncio.Event()
        rx.terminate.side_effect = active.set
        read = asyncio.create_task(stream.read_pcm(2))
        close = asyncio.create_task(stream.close())
        await asyncio.wait_for(active.wait(), 1)
        final = asyncio.create_task(stream.close())
        await asyncio.sleep(0)
        early = final.done()
        rx.stdout.feed_eof()
        assert await read == b""
        await asyncio.gather(close, final)
        assert not early
        rx.terminate.assert_called_once_with()

    asyncio.run(exercise())


def _pw_object(kind, oid, **props):
    return {"type": f"PipeWire:Interface:{kind}", "id": oid, "info": {"props": props}}


def test_periodic_route_never_trusts_or_reconnects_even_when_idle(monkeypatch):
    monkeypatch.setattr(bt, "get_controller_status", lambda: {})
    monkeypatch.setattr(bt, "list_bt_devices", lambda: [])
    monkeypatch.setattr(bt, "_connected_gateway", lambda: ("", "", "idle"))
    sinks = [_pw_object("Node", i, **{"node.name": name})
             for i, name in enumerate((bt.FROM_PHONE_SINK, bt.TO_PHONE_SINK), 1)]
    with patch.object(bt, "_run", return_value=(0, json.dumps(sinks))) as run:
        idle = bt.ensure_hfp_routing()
        assert idle["ok"] and idle["hfp_call_active"] is False and not idle["actions"]
        run.assert_called_once_with(["pw-dump"], timeout=4.0)
        run.reset_mock()
        run.return_value = (1, "unavailable")
        failed = bt.ensure_hfp_routing()
        assert not failed["ok"] and failed["hfp_call_active"] is None and not failed["actions"]
        run.assert_called_once_with(["pw-dump"], timeout=4.0)


def test_route_preserves_direction_and_existing_links(monkeypatch):
    mac = "02:00:00:00:00:01"
    monkeypatch.setattr(bt, "get_controller_status", lambda: {"powered": True, "address": "adapter"})
    monkeypatch.setattr(bt, "list_bt_devices", lambda: [
        bt.BluetoothDeviceInfo(mac, "phone", connected=True, paired=True, hfp_ag=True)])
    monkeypatch.setattr(bt, "_connected_gateway", lambda: (mac, "gateway", "active"))
    names = (bt.FROM_PHONE_SINK, bt.TO_PHONE_SINK, "bluez_input.sco", "bluez_output.sco")
    graph = [_pw_object("Node", i, **{"node.name": name}) for i, name in enumerate(names, 1)]
    for node in graph[2:]:
        node["info"]["props"].update({"api.bluez5.address": mac, "api.bluez5.profile": "headset-audio-gateway"})
    for i, direction in enumerate(("in", "out", "out", "in"), 1):
        graph.append(_pw_object("Port", i * 10, **{
            "node.id": i, "port.direction": direction, "port.name": "monitor" if i == 2 else "data",
        }))
    with patch.object(bt, "_run", return_value=(0, "")) as run, patch.object(bt, "_pw_dump", return_value=graph):
        assert len(bt.ensure_hfp_routing()["actions"]) == 2
        assert [c.args[0] for c in run.call_args_list] == [["pw-link", "30", "10"], ["pw-link", "20", "40"]]
        for a, b in ((3, 1), (2, 4)):
            graph.append({"type": "PipeWire:Interface:Link", "info": {
                "output-node-id": a, "input-node-id": b, "output-port-id": a * 10, "input-port-id": b * 10,
            }})
        run.reset_mock()
        assert not bt.ensure_hfp_routing()["actions"]
        run.assert_not_called()
