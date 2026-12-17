from __future__ import annotations

import json
import os
import re
import subprocess
import time
from dataclasses import dataclass
from typing import Any, Literal

FROM_PHONE_SINK = "iphone_hub_from_phone"
TO_PHONE_SINK = "iphone_hub_to_phone"


def _pw_env() -> dict[str, str]:
    env = dict(os.environ)
    if "XDG_RUNTIME_DIR" not in env and hasattr(os, "getuid"):
        env["XDG_RUNTIME_DIR"] = f"/run/user/{os.getuid()}"
    return env


def _run(cmd: list[str], timeout: float = 4.0) -> tuple[int, str]:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=_pw_env())
        return r.returncode, (r.stdout + "\n" + r.stderr).strip()
    except Exception as exc:
        return -1, str(exc)


@dataclass
class BluetoothDeviceInfo:
    mac: str
    name: str
    connected: bool = False
    paired: bool = False
    trusted: bool = False
    has_hfp: bool = False
    hfp_ag: bool = False
    probe_ok: bool = True  # A failed second device probe cannot establish uniqueness.

    def to_dict(self) -> dict[str, Any]:
        return {
            "mac": self.mac,
            "name": self.name,
            "connected": self.connected,
            "paired": self.paired,
            "trusted": self.trusted,
            "has_hfp": self.has_hfp,
            "hfp_ag": self.hfp_ag,
        }


def get_controller_status() -> dict[str, Any]:
    rc, out = _run(["bluetoothctl", "show"])
    if rc != 0:
        return {"ok": False, "error": out}
    name_m = re.search(r"Name:\s*(.+)", out)
    addr_m = re.search(r"Controller\s+([0-9A-F:]{17})", out, re.IGNORECASE)
    powered = "Powered: yes" in out
    discoverable = "Discoverable: yes" in out
    pairable = "Pairable: yes" in out
    hfp_hf = "0000111e-0000-1000-8000-00805f9b34fb" in out.lower()
    return {
        "ok": True,
        "name": name_m.group(1).strip() if name_m else "unknown",
        "address": addr_m.group(1) if addr_m else None,
        "powered": powered,
        "discoverable": discoverable,
        "pairable": pairable,
        "hfp_hf_supported": hfp_hf,
    }


def list_bt_devices() -> list[BluetoothDeviceInfo]:
    rc, out = _run(["bluetoothctl", "devices"])
    if rc != 0:
        return []
    devices: list[BluetoothDeviceInfo] = []
    for ln in out.splitlines():
        m = re.match(r"^Device\s+([0-9A-F:]{17})\s+(.+)$", ln.strip(), re.IGNORECASE)
        if not m:
            continue
        mac, name = m.group(1).upper(), m.group(2).strip()
        irc, info = _run(["bluetoothctl", "info", mac])
        dev = BluetoothDeviceInfo(mac=mac, name=name, probe_ok=irc == 0)
        if irc == 0:
            dev.probe_ok = all(re.search(rf"(?m)^\s*{key}: (yes|no)\s*$", info)
                               for key in ("Connected", "Paired"))
            dev.connected = "Connected: yes" in info
            dev.paired = "Paired: yes" in info
            dev.trusted = "Trusted: yes" in info
            dev.hfp_ag = "0000111f-0000-1000-8000-00805f9b34fb" in info.lower()
            dev.has_hfp = (
                "0000111f-" in info.lower()
                or "0000111e-" in info.lower()
                or "handsfree" in info.lower()
            )
        devices.append(dev)
    return devices


def enable_bt_pairing(timeout_s: int = 180) -> dict[str, Any]:
    """Turn Classic Bluetooth power/pairable/discoverable ON so an iPhone can pair for HFP."""
    timeout_s = max(30, min(600, int(timeout_s)))
    cmds = [
        ["bluetoothctl", "power", "on"],
        ["bluetoothctl", "pairable", "on"],
        ["bluetoothctl", "discoverable-timeout", str(timeout_s)],
        ["bluetoothctl", "discoverable", "on"],
    ]
    logs: list[str] = []
    for cmd in cmds:
        rc, out = _run(cmd)
        logs.append(f"{' '.join(cmd[1:])}: {'ok' if rc == 0 else out}")
    st = get_controller_status()
    return {"ok": bool(st.get("discoverable") and st.get("pairable")), "controller": st, "logs": logs}


def _pw_dump() -> list[dict[str, Any]]:
    rc, out = _run(["pw-dump"], timeout=4.0)
    if rc != 0 or not out:
        return []
    try:
        data = json.loads(out)
        return data if isinstance(data, list) else []
    except Exception:
        return []


_TELEPHONY = "org.pipewire.Telephony"
_MANAGER = "/org/pipewire/Telephony"


def _no_telephony_owner(raw: str) -> bool:
    # busctl normally prints the daemon's message, not its D-Bus error name.
    # dbus-daemon includes the destination; dbus-broker can omit it. Never
    # fall back on timeout, permission errors or an inaccessible session bus.
    error = raw.strip().removeprefix("Call failed: ")
    return bool(re.fullmatch(r"org[.]freedesktop[.]DBus[.]Error[.](ServiceUnknown|NameHasNoOwner)(: .*)?", error)
                or re.fullmatch(rf"""(?:The )?[Nn]ame(?: ["']?{re.escape(_TELEPHONY)}["']?)? """
                                r"(?:does not exist|does not have an owner|has no owner|is not activatable|"
                                r"was not provided by any [.]service files)[.]?", error))


def _connected_gateway() -> tuple[str, str, str] | Literal["absent"] | None:
    """Native PipeWire 1.4+ session bus. Query only the AG manager, not calls/phone numbers."""
    rc, raw = _run(["busctl", "--user", "--json=short", "--auto-start=no", "call",
                    _TELEPHONY, _MANAGER, "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"], timeout=1.0)
    if rc:
        return "absent" if rc > 0 and _no_telephony_owner(raw) else None
    try:
        result = json.loads(raw)
        if result["type"] != "a{oa{sa{sv}}}":
            return None
        objects, = result["data"]
        if not objects:  # Service running, no active gateways.
            return ("", "", "idle") if objects == {} else None
        (path, obj), = objects.items()  # Multiple phones: never pick the first.
        addr = obj[_TELEPHONY + ".AudioGateway1"]["Address"]
        transport = obj[_TELEPHONY + ".AudioGatewayTransport1"]["State"]
        if addr["type"] != "s" or transport["type"] != "s":
            return None
        address, state = addr["data"], transport["data"]
        if (re.fullmatch(_MANAGER + "/ag[0-9]+", path) and re.fullmatch(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", address)
                and state in ("idle", "pending", "active")):
            return address.upper(), path, state
    except (KeyError, ValueError, TypeError, AttributeError):
        pass
    return None


def _hfp_card(graph: list[dict[str, Any]], address: str) -> bool:
    # Profile is selected now; EnumProfile, descriptions and available codecs
    # are capabilities only. In PipeWire 0.3/1.0 even A2DP alone can select
    # "audio-gateway", so require HFP evidence (bluez5-device.c: emit_nodes,
    # build_profile, build_props; SPA Bluetooth codec IDs 0x100/0x101).
    name = "bluez_card." + address.replace(":", "_")
    cards = [obj["info"] for obj in graph if obj.get("type") == "PipeWire:Interface:Device"
             and str((obj.get("info", {}).get("props") or {}).get("device.name")).upper() == name.upper()]
    if len(cards) != 1:
        return False
    props, params = cards[0]["props"], cards[0].get("params") or {}
    if str(props.get("api.bluez5.address", address)).upper() != address:
        return False
    declared = [props[key] for key in ("api.bluez5.profile", "device.profile.name") if key in props]
    if "Profile" in params:
        current, = params["Profile"]
        if current.get("available") == "no":
            return False
        declared.append(current["name"])
    profiles = {p.lower().replace("_", "-") for p in declared}
    if not profiles or profiles - {"headset-audio-gateway", "hfp-ag", "hfp", "headset", "audio-gateway"}:
        return False
    if profiles != {"audio-gateway"}:
        return True
    current, = params.get("Props", [{}])
    return current.get("bluetoothAudioCodec") in ("cvsd", "msbc", 0x100, 0x101)


def _legacy_gateway(address: str, graph: list[dict[str, Any]]) -> tuple[str, str, str] | None:
    st = _inspect_graph(graph, address)
    if not st["pipewire_ok"]:
        return None
    nodes = st["hfp_inputs"] + st["hfp_outputs"]
    if any(n["profile"] == "headset-audio-gateway" and n["address"] != address
           for n in st["bt_inputs"] + st["bt_outputs"]):
        return None
    if nodes:
        # Dynamic AG nodes appear at pending SCO; only running nodes with
        # exact active ports/links count towards the individual directions.
        state = "active" if any(n["state"] == "running" for n in nodes) else "pending"
        return address, "legacy", state
    try:
        if _hfp_card(graph, address):
            return address, "legacy", "idle"
    except (AttributeError, KeyError, ValueError, TypeError):
        pass
    return None


@dataclass
class HFPSelection:
    """Owned by one call. Observed loss fences even a reused gateway address and path."""

    target: tuple[str, str, str] | None = None
    retired: bool = False
    duplex: tuple | None = None
    released: bool = False

    def select(self, controller: dict[str, Any], devices: list[BluetoothDeviceInfo],
               graph: list[dict[str, Any]] | None = None) -> tuple[bool | None, str | None, str]:
        if self.retired and not self.released:
            return False, None, "idle"
        gateway = _connected_gateway()
        candidates = [dev.mac.upper() for dev in devices if dev.connected and dev.paired and dev.hfp_ag]
        adapter = controller.get("address")
        if gateway == "absent":
            gateway = None
            if adapter and controller.get("powered") is False:
                gateway = ("", "", "idle")
            elif adapter and controller.get("powered") is True and all(dev.probe_ok for dev in devices):
                if len(candidates) == 1:
                    gateway = _legacy_gateway(candidates[0], graph or [])
                elif not candidates and any(d.paired and d.hfp_ag and not d.connected for d in devices):
                    gateway = ("", "", "idle")
        if gateway is not None:
            address, path, state = gateway
            if adapter and controller.get("powered") and candidates == [address] and address:
                key = (adapter, address, path)
                if self.target is None and not self.retired:
                    self.target = key
                if self.target == key and (not self.retired or state == "idle"):
                    return True, address, state
        if self.target is not None:
            self.retired = True
        return (False if gateway is not None and not gateway[0] else None), None, "idle"


def _address(props: dict[str, Any], name: str) -> str | None:
    # PipeWire nodes use api.bluez5.address; some older dumps only expose it in node.name.
    named = re.match(r"bluez_(?:input|output)\.((?:[a-fA-F0-9]{2}_){5}[a-fA-F0-9]{2})(?:\.|$)", name)
    parsed = named[1].replace("_", ":").upper() if named else None
    address = str(props.get("api.bluez5.address", "")).upper() or parsed
    return address if parsed in (None, address) else None


def inspect_pipewire_hfp(objects: list[dict[str, Any]] | None = None, *,
                         selection: HFPSelection | None = None) -> dict[str, Any]:
    """A supplied graph is a pure offline inspection, not evidence of a live Bluetooth link."""
    if objects is not None:
        return _inspect_graph(objects)
    return _snapshot(selection, inspect_release=True)[2]


def _inspect_graph(objs: list[dict[str, Any]], address: str | None = None) -> dict[str, Any]:
    try:
        return _parse_graph(objs, address)
    except (TypeError, ValueError, AttributeError, KeyError):
        return _parse_graph([], None)


def _parse_graph(objs: list[dict[str, Any]], address: str | None) -> dict[str, Any]:
    from_sink_id: int | None = None
    to_sink_id: int | None = None
    bt_inputs: list[dict[str, Any]] = []
    bt_outputs: list[dict[str, Any]] = []
    usb_sources: list[dict[str, Any]] = []
    usb_sinks: list[dict[str, Any]] = []
    ports_by_node: dict[int, list[dict[str, Any]]] = {}
    links: list[dict[str, Any]] = []

    serials: dict[int, Any] = {}
    running: set[int] = set()
    for obj in objs:
        otype = obj.get("type", "")
        oid = obj.get("id")
        props = (obj.get("info") or {}).get("props") or {}
        if otype in ("PipeWire:Interface:Node", "PipeWire:Interface:Port"):
            if type(oid) is not int or oid in serials:
                raise ValueError("missing or duplicate graph identity")
            serials[oid] = props.get("object.serial")
        if otype == "PipeWire:Interface:Node":
            name = str(props.get("node.name", ""))
            desc = str(props.get("node.description", ""))
            mclass = str(props.get("media.class", ""))
            profile = str(props.get("api.bluez5.profile", ""))
            state = str((obj.get("info") or {}).get("state", ""))
            if state == "running":
                running.add(oid)
            if name == FROM_PHONE_SINK:
                if from_sink_id is not None:
                    raise ValueError("duplicate from-phone sink")
                from_sink_id = oid
            elif name == TO_PHONE_SINK:
                if to_sink_id is not None:
                    raise ValueError("duplicate to-phone sink")
                to_sink_id = oid
            elif name.startswith(("bluez_input.", "bluez_output.")):
                nodes = bt_inputs if name.startswith("bluez_input.") else bt_outputs
                nodes.append({"id": oid, "name": name, "desc": desc, "profile": profile, "class": mclass,
                              "state": state, "address": _address(props, name)})
            elif "usb" in name.lower() or "audio-use" in desc.lower() or "bridge48k" in desc.lower():
                item = {"id": oid, "name": name, "desc": desc, "class": mclass, "state": state}
                if mclass.startswith("Audio/Source"):
                    usb_sources.append(item)
                elif mclass.startswith("Audio/Sink"):
                    usb_sinks.append(item)
        elif otype == "PipeWire:Interface:Port":
            nid = props.get("node.id")
            if nid is not None:
                ports_by_node.setdefault(int(nid), []).append(
                    {
                        "id": oid,
                        "name": str(props.get("port.name", "")),
                        "direction": str(props.get("port.direction", "")),
                        "alias": str(props.get("port.alias", "")),
                    }
                )
        elif otype == "PipeWire:Interface:Link":
            info = obj.get("info") or {}
            links.append(
                {
                    "id": oid,
                    "state": info.get("state"),
                    "out_node": info.get("output-node-id"),
                    "out_port": info.get("output-port-id"),
                    "in_node": info.get("input-node-id"),
                    "in_port": info.get("input-port-id"),
                }
            )

    def matches(node: dict[str, Any]) -> bool:
        return (node["profile"] == "headset-audio-gateway"
                and (address is None or node["address"] == address))

    hfp_in = [n for n in bt_inputs if matches(n)]
    hfp_out = [n for n in bt_outputs if matches(n)]

    def ports(node_id: int | None, direction: str, *, monitor: bool = False) -> set[int]:
        return {p["id"] for p in ports_by_node.get(node_id, []) if p["direction"] == direction
                and type(p["id"]) is int and (not monitor or "monitor" in p["name"])}

    def active(source: int | None, dest: int | None, *, monitor: bool = False) -> bool:
        if source not in running or dest not in running:
            return False
        outputs, inputs = ports(source, "out", monitor=monitor), ports(dest, "in")
        return any(link["state"] == "active" and link["out_node"] == source and link["in_node"] == dest
                   and link["out_port"] in outputs and link["in_port"] in inputs for link in links)

    rx = len(hfp_in) == 1 and active(hfp_in[0]["id"], from_sink_id)
    tx = len(hfp_out) == 1 and active(to_sink_id, hfp_out[0]["id"], monitor=True)
    # A foreign connection into the caller sink or out of the AI monitor contaminates isolation.
    sources = {n["id"] for n in hfp_in}
    targets = {n["id"] for n in hfp_out}
    conflict = any((lk["in_node"] == from_sink_id and lk["out_node"] not in sources)
                   or (lk["out_node"] == to_sink_id and lk["in_node"] not in targets)
                   for lk in links)
    conflict |= len(sources) > 1 or len(targets) > 1
    # Never unlink by port ID if the reported endpoints don't own those exact ports.
    for lk in links:
        if (lk["out_node"] in sources or lk["in_node"] in targets) and (
            lk["out_port"] not in ports(lk["out_node"], "out") or lk["in_port"] not in ports(lk["in_node"], "in")
        ):
            conflict = True
    # A failed speaker/mic unlink is not an isolated voice route either.
    rx &= not any(lk["out_node"] in sources and lk["in_node"] != from_sink_id for lk in links)
    tx &= not any(lk["in_node"] in targets and lk["out_node"] != to_sink_id for lk in links)
    known = from_sink_id is not None and to_sink_id is not None and not conflict
    signature = None
    if known and sources and targets:
        ids = (from_sink_id, to_sink_id, hfp_in[0]["id"], hfp_out[0]["id"])
        signature = tuple((i, serials[i]) for i in ids)

    return {
        "pipewire_ok": len(objs) > 0,
        "virtual_sinks_ready": from_sink_id is not None and to_sink_id is not None,
        "from_phone_sink": {"name": FROM_PHONE_SINK, "id": from_sink_id},
        "to_phone_sink": {"name": TO_PHONE_SINK, "id": to_sink_id},
        "bt_inputs": bt_inputs,
        "bt_outputs": bt_outputs,
        "hfp_inputs": hfp_in,
        "hfp_outputs": hfp_out,
        "route_conflict": conflict,
        "route_generation": signature,
        "from_phone_ready": rx if known else None,
        "to_phone_ready": tx if known else None,
        "hfp_call_active": bool(rx and tx and hfp_in[0]["address"]
                                and hfp_in[0]["address"] == hfp_out[0]["address"]) if known else None,
        "usb_sources": usb_sources,
        "usb_sinks": usb_sinks,
        "ports_by_node": ports_by_node,
        "links": links,
    }


def _snapshot(
    selection: HFPSelection | None, *, inspect_release: bool = False,
) -> tuple[dict[str, Any], list[BluetoothDeviceInfo], dict[str, Any]]:
    ctrl, devices = get_controller_status(), list_bt_devices()
    graph = _pw_dump()
    scope = selection or HFPSelection()
    link, address, state = scope.select(ctrl, devices, graph)
    st = _inspect_graph(graph, address)
    st.update(hfp_link_ready=link, selected_address=address, transport_state=state)
    if link is not True:
        st.update(hfp_inputs=[], hfp_outputs=[], route_generation=None)
    if link is not True or state != "active" or st["route_conflict"]:
        value = False if st["virtual_sinks_ready"] and link is not None and not st["route_conflict"] else None
        st.update(from_phone_ready=value, to_phone_ready=value, hfp_call_active=value)
    # Never repair a previously live call onto a replacement graph, even
    # when PipeWire reuses numeric node IDs (check object.serial as well).
    if scope.duplex is not None and (scope.retired or not st["hfp_call_active"]
                                     or scope.duplex != st["route_generation"]):
        # A status/router poll may see clean SCO release before the hangup
        # verifier. Only read-only inspection may attest this same idle AG.
        # Later ambiguity or new SCO revokes the witness permanently.
        scope.released = (link is True and state == "idle" and st["hfp_call_active"] is False
                          and not any(n["profile"] == "headset-audio-gateway"
                                      for n in st["bt_inputs"] + st["bt_outputs"]))
        scope.retired = True
        st.update(route_generation=None, hfp_inputs=[], hfp_outputs=[])
        if not (inspect_release and scope.released):
            st.update(hfp_link_ready=False if link is not None else None, selected_address=None,
                      from_phone_ready=None, to_phone_ready=None, hfp_call_active=None)
    elif st["hfp_call_active"]:
        scope.duplex = st["route_generation"]
    return ctrl, devices, st


def trust_and_activate_hfp(objects: list[dict[str, Any]] | None = None) -> list[str]:
    """
    Ensure paired Bluetooth phones are marked Trusted so BlueZ never rejects HFP/A2DP
    with `Authentication attempt without agent`. If a newly trusted phone is connected
    without a PipeWire bluez_card yet, reconnect it once to bring up `audio-gateway`.
    """
    actions: list[str] = []
    devs = list_bt_devices()
    if not devs:
        return actions
    objs = _pw_dump() if objects is None else objects
    existing_cards: set[str] = set()
    for obj in objs:
        if obj.get("type") == "PipeWire:Interface:Device":
            props = (obj.get("info") or {}).get("props") or {}
            dname = str(props.get("device.name", ""))
            if dname.startswith("bluez_card."):
                existing_cards.add(dname.upper())

    for dev in devs:
        if not dev.paired:
            continue
        card_name = "BLUEZ_CARD." + dev.mac.replace(":", "_").upper()
        newly_trusted = False
        if not dev.trusted:
            rc, _ = _run(["bluetoothctl", "trust", dev.mac])
            if rc == 0:
                newly_trusted = True
                actions.append(f"trust {dev.name} ({dev.mac})")
        if dev.connected and dev.has_hfp and card_name not in existing_cards:
            # Reconnect once so BlueZ activates HFP audio-gateway profile in PipeWire
            _run(["bluetoothctl", "disconnect", dev.mac], timeout=5.0)
            time.sleep(0.8)
            rc, _ = _run(["bluetoothctl", "connect", dev.mac], timeout=8.0)
            actions.append(f"reconnect_hfp {dev.name} ({'ok' if rc == 0 else 'err'})")
        elif newly_trusted and not dev.connected:
            actions.append(f"trusted_offline {dev.name}")
    return actions


def ensure_hfp_routing(*, selection: HFPSelection | None = None) -> dict[str, Any]:
    """
    Dynamically isolate Classic Bluetooth HFP call audio onto our two virtual sinks:
      - bluez_input.* (from iPhone) -> iphone_hub_from_phone (unlink host speakers)
      - iphone_hub_to_phone:monitor -> bluez_output.* (to iPhone mic, unlink host mic)
    """
    # An idle phone may keep RFCOMM without a PipeWire card. The periodic
    # router must not change Bluetooth trust or reconnect paired devices.
    actions: list[str] = []
    scope = selection or HFPSelection()
    st = _snapshot(scope)[2]
    failed = False

    def result() -> dict[str, Any]:
        return {
            "ok": (not failed and not scope.retired and st["pipewire_ok"] and st["virtual_sinks_ready"] and not st["route_conflict"]
                   and st["hfp_link_ready"] is not None),
            "hfp_link_ready": st["hfp_link_ready"],
            "from_phone_ready": st["from_phone_ready"],
            "to_phone_ready": st["to_phone_ready"],
            "hfp_call_active": st["hfp_call_active"],
            "hfp_inputs": len(st["hfp_inputs"]),
            "hfp_outputs": len(st["hfp_outputs"]),
            "actions": actions,
        }

    # A pending SCO may require these links before the nodes start running.
    if (scope.retired or not st["pipewire_ok"] or not st["virtual_sinks_ready"] or st["route_conflict"]
            or st["hfp_link_ready"] is not True or st["transport_state"] not in ("pending", "active")):
        return result()

    from_id = st["from_phone_sink"]["id"]
    to_id = st["to_phone_sink"]["id"]
    ports_by_node: dict[int, list[dict[str, Any]]] = st["ports_by_node"]
    links: list[dict[str, Any]] = st["links"]

    from_in_ports = [p for p in ports_by_node.get(from_id, []) if p["direction"] == "in"]
    to_mon_ports = [p for p in ports_by_node.get(to_id, []) if p["direction"] == "out" and "monitor" in p["name"]]

    # 1. Route iPhone HFP output (bluez_input.*) -> iphone_hub_from_phone
    for node in st["hfp_inputs"]:
        nid = node["id"]
        # Unlink any link going from this bluez_input to anything other than iphone_hub_from_phone
        for lk in links:
            if lk["out_node"] == nid and lk["in_node"] != from_id:
                rc, _ = _run(["pw-link", "-d", str(lk["out_port"]), str(lk["in_port"])])
                failed |= rc != 0
                if not rc:
                    actions.append(f"unlink {lk['out_port']}->{lk['in_port']}")
        out_ports = [p for p in ports_by_node.get(nid, []) if p["direction"] == "out"]
        for op in out_ports:
            for ip in from_in_ports:
                already = any(lk["out_port"] == op["id"] and lk["in_port"] == ip["id"] for lk in links)
                if not already:
                    rc, _ = _run(["pw-link", str(op["id"]), str(ip["id"])])
                    failed |= rc != 0
                    if not rc:
                        actions.append(f"link {node['name']}:{op['name']}->{FROM_PHONE_SINK}:{ip['name']}")

    # 2. Route iphone_hub_to_phone monitor -> iPhone HFP mic (bluez_output.*)
    for node in st["hfp_outputs"]:
        nid = node["id"]
        # Unlink any link feeding bluez_output from host mic or anything other than iphone_hub_to_phone
        for lk in links:
            if lk["in_node"] == nid and lk["out_node"] != to_id:
                rc, _ = _run(["pw-link", "-d", str(lk["out_port"]), str(lk["in_port"])])
                failed |= rc != 0
                if not rc:
                    actions.append(f"unlink {lk['out_port']}->{lk['in_port']}")
        in_ports = [p for p in ports_by_node.get(nid, []) if p["direction"] == "in"]
        for mp in to_mon_ports:
            for ip in in_ports:
                already = any(lk["out_port"] == mp["id"] and lk["in_port"] == ip["id"] for lk in links)
                if not already:
                    rc, _ = _run(["pw-link", str(mp["id"]), str(ip["id"])])
                    failed |= rc != 0
                    if not rc:
                        actions.append(f"link {TO_PHONE_SINK}:{mp['name']}->{node['name']}:{ip['name']}")

    if actions or failed:  # pw-link returning success is not evidence of an active route.
        before = st["route_generation"]
        st = _snapshot(scope)[2]
        if before is not None and st["route_generation"] != before:
            scope.retired = True
            st.update(hfp_link_ready=False if st["hfp_link_ready"] is not None else None)
            failed = True
        if failed:
            st.update(from_phone_ready=None, to_phone_ready=None, hfp_call_active=None)
    return result()


def collect_audio_status(*, selection: HFPSelection | None = None) -> dict[str, Any]:
    ctrl, devices, pw = _snapshot(selection)
    devs = [d.to_dict() for d in devices]
    connected_phones = [d for d in devs if d["connected"]]
    return {
        "bluetooth": {
            "controller": ctrl,
            "devices": devs,
            "connected_devices": connected_phones,
            "selected_address": pw["selected_address"],
        },
        "pipewire": {
            "ok": pw["pipewire_ok"],
            "virtual_sinks_ready": pw["virtual_sinks_ready"],
            "route_conflict": pw["route_conflict"],
            "from_phone_sink": pw["from_phone_sink"],
            "to_phone_sink": pw["to_phone_sink"],
            "hfp_call_active": pw["hfp_call_active"],
            "from_phone_ready": pw["from_phone_ready"],
            "to_phone_ready": pw["to_phone_ready"],
            "hfp_inputs": pw["hfp_inputs"],
            "hfp_outputs": pw["hfp_outputs"],
            "bt_inputs": pw["bt_inputs"],
            "bt_outputs": pw["bt_outputs"],
            "usb_sources": pw["usb_sources"],
            "usb_sinks": pw["usb_sinks"],
        },
        "hfp_link_ready": pw["hfp_link_ready"],
        "bt_audio_ready": bool(ctrl.get("powered") and ctrl.get("hfp_hf_supported") and pw["virtual_sinks_ready"]),
    }
