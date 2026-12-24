"""Offline native PipeWire Telephony and per-call loss/reconnect contract."""
import asyncio
import json
import threading
from unittest.mock import AsyncMock, Mock, patch

import pytest

from iphone_hub import bt_audio as bt
from iphone_hub.config import Config
from iphone_hub.controller import HubController
from iphone_hub.hid import MockHID
from iphone_hub.audio_pipewire import PipeWireAudioBridge
from iphone_hub.screen import MockScreen
from iphone_hub.voice import FRAME_BYTES, VoiceCallConfig, VoiceCallSession

MAC = "02:00:00:00:00:01"
OTHER = "02:00:00:00:00:02"
HOST = "02:00:00:00:00:03"
SERVICE = "org.pipewire.Telephony"
PATH = "/org/pipewire/Telephony"


def gateways(*addresses, state="active", index=0):
    # Native PipeWire spa/plugins/bluez5/telephony.c: dbus_iter_append_ag_interfaces;
    # the root manager (not the per-AG call manager) reports these two interfaces.
    return json.dumps({"type": "a{oa{sa{sv}}}", "data": [{
        f"{PATH}/ag{i}": {
            SERVICE + ".AudioGateway1": {"Address": {"type": "s", "data": address}},
            SERVICE + ".AudioGatewayTransport1": {"State": {"type": "s", "data": state}},
        } for i, address in enumerate(addresses, index)
    }]})


def graph(*, rx=True, tx=True, address=MAC):
    items = []
    for i, (name, direction) in enumerate(((bt.FROM_PHONE_SINK, "in"), (bt.TO_PHONE_SINK, "out"),
                                            ("bluez_input.sco", "out"), ("bluez_output.sco", "in")), 1):
        props = {"node.name": name, "object.serial": i + 100}
        if i > 2:
            props.update({"api.bluez5.address": address, "api.bluez5.profile": "headset-audio-gateway"})
        items.append({"type": "PipeWire:Interface:Node", "id": i, "info": {"state": "running", "props": props}})
        items.append({"type": "PipeWire:Interface:Port", "id": 10 * i, "info": {"props": {
            "node.id": i, "port.direction": direction, "port.name": "monitor_MONO" if i == 2 else "data"}}})
    for present, a, b in ((rx, 3, 1), (tx, 2, 4)):
        if present:
            items.append({"type": "PipeWire:Interface:Link", "id": a + 50, "info": {
                "output-node-id": a, "input-node-id": b, "output-port-id": 10 * a, "input-port-id": 10 * b,
                "state": "active"}})
    return items


@pytest.fixture
def native(monkeypatch):
    env = dict(controller=HOST, gateway=gateways(MAC), graph=graph(), paired=True, uuid="111f",
               writes=[], dumps=0, fail=False, phone=MAC)
    def run(cmd, **kwargs):
        if cmd == ["bluetoothctl", "show"]:
            return 0, f"Controller {env['controller']}\nPowered: yes\nUUID: 0000111e-0000-1000-8000-00805f9b34fb"
        if cmd == ["bluetoothctl", "devices"]:
            return 0, f"Device {env['phone']} Phone\nDevice 02:00:00:00:00:04 Headset"
        if cmd[:2] == ["bluetoothctl", "info"]:
            uuid = env["uuid"] if cmd[-1] == env["phone"] else "111e"
            return 0, f"Paired: {'yes' if env['paired'] else 'no'}\nConnected: yes\nUUID: 0000{uuid}-0000-1000-8000-00805f9b34fb"
        if cmd == ["pw-dump"]:
            env["dumps"] += 1
            return 0, json.dumps(env["graph"])
        if cmd == ["busctl", "--user", "--json=short", "--auto-start=no", "call", SERVICE, PATH,
                   "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"]:
            return (1, "") if env["gateway"] is None else (0, env["gateway"])
        if cmd[0] == "pw-link":
            env["writes"].append(cmd)
            if "next" in env:
                env.update(env.pop("next"))
            return int(env["fail"]), ""
        pytest.fail(f"Unexpected subprocess: {cmd}")
    monkeypatch.setattr(bt, "_run", run)
    return env


@pytest.mark.parametrize("change,expected", [
    ({"gateway": None}, None), ({"gateway": "{}"}, None), ({"gateway": gateways()}, False),
    ({"gateway": gateways(OTHER)}, None), ({"gateway": gateways(MAC, OTHER)}, None),
    ({"gateway": gateways(MAC, state="error")}, None), ({"uuid": "111e"}, None), ({"paired": False}, None),
])
def test_host_uuid_and_stale_graph_are_not_live_hfp(native, change, expected):
    native.update(change)
    st = bt.collect_audio_status()
    assert st["bt_audio_ready"] and len(st["bluetooth"]["connected_devices"]) == 2
    assert st["hfp_link_ready"] is expected and st["bluetooth"]["selected_address"] is None
    assert st["pipewire"]["hfp_call_active"] is not True
    assert not bt.ensure_hfp_routing()["actions"] and not native["writes"]


def test_idle_signaling_well_before_sco_and_no_trust_or_reconnect(native):
    native.update(gateway=gateways(MAC, state="idle"), graph=graph()[:4])
    st = bt.collect_audio_status()
    assert st["bt_audio_ready"] and st["hfp_link_ready"] and st["bluetooth"]["selected_address"] == MAC
    assert st["pipewire"]["hfp_call_active"] is False
    assert not bt.ensure_hfp_routing()["actions"] and not native["writes"]


@pytest.mark.parametrize("rx,tx", [(False, False), (True, False), (False, True), (True, True)])
def test_independent_directions(native, rx, tx):
    native.update(graph=graph(rx=rx, tx=tx))
    pw = bt.collect_audio_status()["pipewire"]
    assert (pw["from_phone_ready"], pw["to_phone_ready"], pw["hfp_call_active"]) == (rx, tx, rx and tx)


@pytest.mark.parametrize("case", ["a2dp", "foreign", "paused", "wrong-port", "wrong-node", "not-monitor",
                                  "suspended", "sink-idle", "missing-port", "duplicate", "invalid", "empty"])
def test_route_requires_exact_active_phone_nodes_ports_and_links(native, case):
    g = native["graph"]
    if case == "a2dp":
        g[6]["info"]["props"]["api.bluez5.profile"] = "a2dp-sink"
    elif case == "foreign":
        g[4]["info"]["props"]["api.bluez5.address"] = OTHER
    elif case == "paused":
        g[-1]["info"]["state"] = "paused"
    elif case == "wrong-port":
        g[-1]["info"]["input-port-id"] = 10
    elif case == "wrong-node":
        g[-1]["info"]["input-node-id"] = 3
    elif case == "not-monitor":
        g[3]["info"]["props"]["port.name"] = "playback"
    elif case == "suspended":
        g[4]["info"]["state"] = "suspended"
    elif case == "sink-idle":
        g[0]["info"]["state"] = "idle"
    elif case == "missing-port":
        del g[5]
    elif case == "duplicate":
        g.append(g[4])
    elif case == "invalid":
        g[5]["info"]["props"]["node.id"] = "bad"
    else:
        g.clear()
    st = bt.collect_audio_status()
    assert st["hfp_link_ready"] and st["pipewire"]["hfp_call_active"] is not True
    if case in ("a2dp", "foreign", "duplicate", "invalid", "empty"):
        assert not bt.ensure_hfp_routing()["actions"] and not native["writes"]


@pytest.mark.parametrize("result", ["ok", "pending", "failed", "partial", "gone", "no_graph", "generation"])
def test_wire_pending_then_verify_once_not_by_command_exit_or_stale_dump(native, result):
    before = graph(rx=False, tx=False)
    before[4]["info"]["state"] = "idle"
    native.update(graph=before, gateway=gateways(MAC, state="pending"), fail=result == "failed", next={
        "graph": [] if result == "no_graph" else graph(tx=result != "partial"),
        "gateway": (gateways() if result == "gone" else gateways(MAC, state="pending" if result == "pending" else "active")),
    })
    if result == "generation":
        native["next"]["graph"][4]["info"]["props"]["object.serial"] += 1
    routed = bt.ensure_hfp_routing()
    assert native["writes"] == [["pw-link", "30", "10"], ["pw-link", "20", "40"]]
    assert native["dumps"] == 2
    assert (routed["hfp_call_active"] is True) == (result == "ok")
    if result in ("failed", "no_graph"):
        assert not routed["ok"] and routed["hfp_call_active"] is None


@pytest.mark.parametrize("case", ["gateway", "adapter", "device", "path", "serial", "partial", "unknown"])
def test_new_phone_or_same_address_reconnect_never_rearms_old_call(native, case):
    bridge = PipeWireAudioBridge().for_call()
    assert bridge.ensure_route()["hfp_call_active"]
    if case == "gateway":
        native["gateway"] = gateways()
    elif case == "adapter":
        native["controller"] = OTHER
    elif case == "device":
        native.update(phone=OTHER, gateway=gateways(OTHER), graph=graph(address=OTHER))
    elif case == "path":
        native["gateway"] = gateways(MAC, index=1)
    elif case == "serial":
        native["graph"][4]["info"]["props"]["object.serial"] += 100
    elif case == "partial":
        native["graph"] = graph(tx=False)
    else:
        native["graph"] = []
    assert not bridge.status()["pipewire"]["hfp_call_active"] and bridge.disconnected
    native.update(controller=HOST, phone=MAC, gateway=gateways(MAC), graph=graph())
    assert not bridge.ensure_route()["hfp_call_active"] and not native["writes"]
    assert bridge.for_call().ensure_route()["hfp_call_active"]


def test_duplex_does_not_mean_answer_and_lost_route_fences_pcm_and_late_ui(tmp_path):
    async def exercise():
        stream = Mock()
        session = VoiceCallSession(VoiceCallConfig("test", "", runs_dir=tmp_path, ai_speak_first=False),
                                   audio_stream=stream, on_end_call=Mock())
        session._tx_queue = asyncio.Queue()
        session.state = "armed"
        session._ws = AsyncMock()
        ready = dict(hfp_link_ready=True, from_phone_ready=True, to_phone_ready=True, hfp_call_active=True)
        session._observe_route({**ready, "to_phone_ready": False})
        await session._activate_live("stale_timer")
        assert not session._route_ready() and session.state == "armed"
        session._observe_route(ready)
        assert session._route_ready() and session.state == session.gate_state == "armed"
        await session._activate_live("ui_timer")
        assert session.state == "live"
        session.caller_rms = session.ai_rms = 200
        session._gate.feed(bytes(FRAME_BYTES))
        await session._enqueue_audio(bytes(FRAME_BYTES))
        session._observe_route({**ready, "hfp_link_ready": False})
        session._observe_route(ready)
        await session._activate_live("late_timer")
        await session._enqueue_audio(bytes(FRAME_BYTES))
        snap = session.snapshot()
        assert session._stop_req.is_set() and not session._route_ready()
        assert snap["caller_rms"] == snap["ai_rms"] == 0 and snap["gate_state"] == "closed"
        assert not snap["hfp_active"] and not snap["hfp_link_ready"]
        assert session._tx_queue.empty() and not session._gate.take_preroll()
        session._ws.send.assert_not_called()
        session.on_end_call.assert_not_called()
    asyncio.run(exercise())


def test_controller_disconnect_aborts_only_owned_dial_and_cannot_hang_up_new_session(tmp_path, native):
    hub = HubController(Config(openai_api_key="offline", runs_dir=tmp_path), screen=MockScreen(), hid=MockHID())
    def confirm():
        _, headers = hub.manual.frame()
        hub.manual.confirm_device(headers["X-Control-Epoch"], headers["X-Frame-Id"])

    confirm()
    with patch.object(VoiceCallSession, "start"), patch.object(hub, "start_run", return_value={"ok": True, "run_id": "run"}) as dial, \
            patch.object(hub, "stop_run") as stop, patch.object(hub, "hangup_call_on_device") as hangup:
        assert hub.start_call(brief="offline", target="offline")["ok"]
        old = hub._call
        old.state = "armed"
        old._observe_route(hub.audio.ensure_route())
        native["gateway"] = gateways()
        assert not hub.get_audio_status()["call"]["hfp_active"]
        stop.assert_called_once_with(owner=(old.call_id, "run"))
        assert old.end_reason == "hfp_disconnected" and not hub._dial_run_id
        native["gateway"] = gateways(MAC)
        old.state = "ended"
        confirm()
        assert hub.start_call(brief="new", target="new")["ok"]
        old._emit("hfp_disconnected")
        assert hub._dial_run_id == "run" and stop.call_count == 1 and dial.call_count == 2
        hangup.assert_not_called()


def test_late_worker_probe_cannot_restore_status_after_observed_disconnect(tmp_path, native):
    probe_in_flight, release = threading.Event(), threading.Event()
    stream = AsyncMock()
    hub = HubController(Config(openai_api_key="offline", runs_dir=tmp_path), screen=MockScreen(), hid=MockHID(),
                        audio_stream_factory=lambda mode, bridge: stream)
    observe = VoiceCallSession._observe_route

    def late_probe(session, result):
        if session.state == "armed":
            probe_in_flight.set()
            assert release.wait(3)
        observe(session, result)

    async def pending():
        await asyncio.Event().wait()

    async def no_messages():
        await pending()
        yield "never"

    async def read(n):
        await pending()

    stream.read_pcm.side_effect = read
    with patch.object(VoiceCallSession, "_observe_route", late_probe), patch("iphone_hub.voice.websockets.connect") as connect, \
            patch.object(hub, "hangup_call_on_device") as hangup:
        ws = connect.return_value.__aenter__.return_value
        ws.recv = AsyncMock(side_effect=['{"type":"session.created"}', '{"type":"session.updated"}'])
        ws.send = AsyncMock()
        ws.__aiter__.side_effect = no_messages
        assert hub.start_call(brief="test", auto_dial=False)["ok"]
        session = hub._call
        try:
            assert probe_in_flight.wait(3)
            native["gateway"] = gateways()
            snap = hub.get_audio_status()["call"]
            assert snap["end_reason"] == "hfp_disconnected" and not snap["hfp_active"]
            native["gateway"] = gateways(MAC)
        finally:
            release.set()
            session._thread.join(3)
        assert not session._thread.is_alive()
        assert session.state == "ended" and not session.hfp_active
        assert session.gate_state == "closed" and session.end_reason == "hfp_disconnected"
        stream.close.assert_awaited_once()
        stream.write_pcm.assert_not_called()
        hangup.assert_not_called()
        assert hub.get_audio_status()["hfp_link_ready"] and not hub.get_audio_status()["call"]["active"]


@pytest.mark.parametrize("replace", [True, False])
def test_delayed_audio_status_does_not_pair_old_route_with_new_owner(tmp_path, native, replace):
    bridge = Mock()
    hub = HubController(Config(runs_dir=tmp_path), screen=MockScreen(), hid=MockHID(), audio=bridge)
    old = hub._call = Mock(call_id="same-second")
    old.snapshot.return_value = {"active": True, "state": "live"}

    def slow_probe():
        assert not hub._call_lock.locked()
        hub._call = Mock(call_id=old.call_id) if replace else None
        if replace:
            hub._call.snapshot.return_value = {"active": True, "state": "connecting"}
        return bt.collect_audio_status()

    bridge.status.side_effect = slow_probe
    result = hub.get_audio_status()
    assert result["call"]["state"] == ("connecting" if replace else "idle")
    assert result["bt_audio_ready"] and result["pipewire"]["virtual_sinks_ready"]
    assert result["hfp_link_ready"] is None and result["bluetooth"]["selected_address"] is None
    for key in ("from_phone_ready", "to_phone_ready", "hfp_call_active"):
        assert result["pipewire"][key] is None
    assert result["pipewire"]["hfp_inputs"] == result["pipewire"]["hfp_outputs"] == []


@pytest.fixture
def legacy(native, monkeypatch):
    """Keep the same commands/graph as the native fixtures, but without a Telephony owner."""
    run = bt._run
    native.update(error=f'Call failed: Name "{SERVICE}" does not exist', connected=True, second="111e")

    def no_service(cmd, **kwargs):
        if cmd[0] == "busctl" and native["error"] is not None:
            assert cmd[5] == SERVICE and cmd[-1] == "GetManagedObjects"
            return 1, native["error"]
        rc, text = run(cmd, **kwargs)
        if cmd[:2] == ["bluetoothctl", "info"]:
            if cmd[-1] != native["phone"]:
                if native["second"] == "timeout":
                    return -1, "timeout"
                text = text.replace("0000111e-", f"0000{native['second']}-")
            elif not native["connected"]:
                text = text.replace("Connected: yes", "Connected: no")
        return rc, text

    monkeypatch.setattr(bt, "_run", no_service)
    return native


def idle_graph(profile="headset-audio-gateway", *, address=MAC, codec=None):
    params = {"Profile": [{"name": profile}], "EnumProfile": [{"name": "headset-audio-gateway"}]}
    if codec is not None:
        params["Props"] = [{"bluetoothAudioCodec": codec}]
    return graph()[:4] + [{"type": "PipeWire:Interface:Device", "id": 5, "info": {
        "props": {"device.name": "bluez_card." + address.replace(":", "_")},
        "params": params,
    }}]


def dial_gate(tmp_path, bridge):
    ctrl = HubController(Config(runs_dir=tmp_path), audio=bridge, screen=MockScreen(), hid=MockHID())
    ctrl._call = Mock(call_id="dial")
    ctrl._call.snapshot.return_value = {"state": "armed", "active": True, "audio_mode": "bluetooth"}
    ctrl._await_dial_ready("dial", threading.Event())


@pytest.mark.parametrize("error", [
    f'Call failed: Name "{SERVICE}" does not exist',
    f"Call failed: The name {SERVICE} was not provided by any .service files",
    "Call failed: The name does not have an owner",
    "org.freedesktop.DBus.Error.NameHasNoOwner", "org.freedesktop.DBus.Error.ServiceUnknown",
])
def test_legacy_idle_then_wire_and_reread_same_phone(legacy, tmp_path, error):
    bridge = PipeWireAudioBridge().for_call()
    legacy.update(error=error, graph=idle_graph())
    dial_gate(tmp_path, bridge)
    route = bridge.ensure_route()
    assert route["hfp_link_ready"] is True and not legacy["writes"]
    assert all(route[k] is False for k in ("from_phone_ready", "to_phone_ready", "hfp_call_active"))
    session = VoiceCallSession(VoiceCallConfig("offline", "", runs_dir=tmp_path), audio_bridge=bridge)
    session.state = "armed"
    session._observe_route(route)
    assert session.state == "armed" and not session._stop_req.is_set() and not session.hfp_active
    pending = graph(rx=False, tx=False)
    pending[4]["info"]["state"] = pending[6]["info"]["state"] = "idle"
    legacy.update(graph=pending, next={"graph": graph()}, dumps=0)
    route = bridge.ensure_route()
    assert legacy["writes"] == [["pw-link", "30", "10"], ["pw-link", "20", "40"]]
    assert legacy["dumps"] == 2
    assert all(route[k] is True for k in ("from_phone_ready", "to_phone_ready", "hfp_call_active"))
    legacy.update(connected=False)
    lost = bridge.inspect_hfp()
    assert bridge.disconnected and lost["hfp_link_ready"] is False and not lost["hfp_call_active"]
    legacy.update(connected=True, writes=[])
    assert not bridge.ensure_route()["ok"] and not legacy["writes"]
    assert bridge.for_call().ensure_route()["hfp_call_active"]


@pytest.mark.parametrize("codec", ["cvsd", "msbc", 256, 257])
def test_legacy_combined_ag_needs_selected_hfp_codec(legacy, codec):
    legacy.update(graph=idle_graph("audio-gateway", codec=codec))
    route = bt.ensure_hfp_routing()
    assert route["hfp_link_ready"] is True and route["hfp_call_active"] is False and not legacy["writes"]


@pytest.mark.parametrize("case", [
    "online-empty", "invalid", "timeout", "access", "unrelated", "two", "incomplete", "not-paired",
    "not-ag", "wrong-card", "wrong-node", "a2dp", "off", "enum-only", "generic-ag", "off-controller",
])
def test_legacy_fails_closed_at_dial_and_router(legacy, tmp_path, monkeypatch, case):
    legacy.update(graph=graph(rx=False, tx=False))
    if case in ("online-empty", "invalid"):
        legacy.update(error=None, gateway=gateways() if case == "online-empty" else "{}")
    elif case in ("timeout", "access", "unrelated"):
        legacy.update(error={"timeout": "Call failed: Connection timed out",
                             "access": "Call failed: Access denied",
                             "unrelated": 'Call failed: Name "other.service" does not exist'}[case])
    elif case in ("two", "incomplete"):
        legacy.update(second="111f" if case == "two" else "timeout")
    elif case == "off-controller":
        monkeypatch.setattr(bt, "get_controller_status", lambda: {"address": HOST, "powered": False})
    elif case == "not-paired":
        legacy.update(paired=False)
    elif case == "not-ag":
        legacy.update(uuid="111e")
    elif case == "wrong-card":
        legacy.update(graph=idle_graph(address=OTHER))
    elif case == "wrong-node":
        legacy.update(graph=graph(address=OTHER))
    elif case == "enum-only":
        legacy.update(graph=idle_graph())
        del legacy["graph"][-1]["info"]["params"]["Profile"]
    else:
        profile = {"a2dp": "a2dp-source", "off": "off", "generic-ag": "audio-gateway"}[case]
        g = idle_graph(profile, codec="sbc")
        g[-1]["info"]["params"]["Profile"][0]["description"] = "Audio Gateway (A2DP Source & HSP/HFP AG)"
        media = graph()[4]
        media["info"]["props"]["api.bluez5.profile"] = "a2dp-source"
        legacy.update(graph=g + [media])
    route = bt.ensure_hfp_routing()
    assert route["hfp_link_ready"] is (False if case in ("online-empty", "off-controller") else None)
    assert not route["hfp_call_active"] and not legacy["writes"]
    with pytest.raises(RuntimeError, match="未拨号"):
        dial_gate(tmp_path, PipeWireAudioBridge().for_call())


@pytest.mark.parametrize("case", ["half", "foreign", "reused-id", "native-takeover"])
def test_legacy_verify_writes_and_never_revive_old_route(legacy, case):
    after = graph(tx=case != "half")
    change = {"graph": after}
    if case == "foreign":
        after[6]["info"]["props"]["api.bluez5.address"] = OTHER
    if case == "reused-id":
        after[6]["info"]["props"]["object.serial"] += 1
    if case == "native-takeover":
        change["error"] = None
    legacy.update(graph=graph(rx=False, tx=False), next=change)
    bridge = PipeWireAudioBridge().for_call()
    route = bridge.ensure_route()
    assert len(legacy["writes"]) == legacy["dumps"] == 2 and not route["hfp_call_active"]
    if case == "half":
        assert route["from_phone_ready"] is True and route["to_phone_ready"] is False
    else:
        assert bridge.disconnected
        legacy.update(graph=graph(), writes=[])
        assert not bridge.ensure_route()["hfp_call_active"] and not legacy["writes"]


@pytest.mark.parametrize("modern", [True, False])
@pytest.mark.parametrize("first", ["status", "ensure_route", "inspect_hfp"])
def test_only_clean_release_observable_after_retirement(legacy, modern, first):
    if modern:
        legacy.update(error=None)
    bridge = PipeWireAudioBridge().for_call()
    assert bridge.ensure_route()["hfp_call_active"]
    legacy.update(graph=idle_graph(), gateway=gateways(MAC, state="idle"))
    getattr(bridge, first)()  # Status or the voice router may observe SCO release before hangup.
    assert bridge.disconnected
    for _ in range(2):
        released = bridge.inspect_hfp()
        assert released["hfp_link_ready"] is True and released["hfp_call_active"] is False
    legacy.update(graph=graph(rx=False, tx=False), gateway=gateways(MAC))
    assert not bridge.ensure_route()["ok"] and not legacy["writes"]
    legacy.update(graph=idle_graph(), gateway=gateways(MAC, state="idle"))
    assert bridge.inspect_hfp()["hfp_call_active"] is None  # No second release of the old call.
