from __future__ import annotations

import json
import os
import re
import subprocess
import time
from dataclasses import dataclass
from typing import Any

FROM_PHONE_SINK = "iphone_hub_from_phone"
TO_PHONE_SINK = "iphone_hub_to_phone"


def _pw_env() -> dict[str, str]:
    env = dict(os.environ)
    if "XDG_RUNTIME_DIR" not in env:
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

    def to_dict(self) -> dict[str, Any]:
        return {
            "mac": self.mac,
            "name": self.name,
            "connected": self.connected,
            "paired": self.paired,
            "trusted": self.trusted,
            "has_hfp": self.has_hfp,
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
    hfp_hf = "0000111e-0000-1000-8000-00805f9b34fb" in out.lower() or "Handsfree " in out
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
        mac, name = m.group(1), m.group(2).strip()
        irc, info = _run(["bluetoothctl", "info", mac])
        dev = BluetoothDeviceInfo(mac=mac, name=name)
        if irc == 0:
            dev.connected = "Connected: yes" in info
            dev.paired = "Paired: yes" in info
            dev.trusted = "Trusted: yes" in info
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


def inspect_pipewire_hfp(objects: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Inspect PipeWire virtual sinks and active Classic Bluetooth HFP SCO stream nodes."""
    objs = _pw_dump() if objects is None else objects
    from_sink_id: int | None = None
    to_sink_id: int | None = None
    bt_inputs: list[dict[str, Any]] = []
    bt_outputs: list[dict[str, Any]] = []
    usb_sources: list[dict[str, Any]] = []
    usb_sinks: list[dict[str, Any]] = []
    ports_by_node: dict[int, list[dict[str, Any]]] = {}
    links: list[dict[str, Any]] = []

    for obj in objs:
        otype = obj.get("type", "")
        oid = obj.get("id")
        props = (obj.get("info") or {}).get("props") or {}
        if otype == "PipeWire:Interface:Node":
            name = str(props.get("node.name", ""))
            desc = str(props.get("node.description", ""))
            mclass = str(props.get("media.class", ""))
            profile = str(props.get("api.bluez5.profile", ""))
            state = str((obj.get("info") or {}).get("state", ""))
            if name == FROM_PHONE_SINK:
                from_sink_id = oid
            elif name == TO_PHONE_SINK:
                to_sink_id = oid
            elif name.startswith("bluez_input."):
                bt_inputs.append({"id": oid, "name": name, "desc": desc, "profile": profile, "class": mclass, "state": state})
            elif name.startswith("bluez_output."):
                bt_outputs.append({"id": oid, "name": name, "desc": desc, "profile": profile, "class": mclass, "state": state})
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
                    "out_node": info.get("output-node-id"),
                    "out_port": info.get("output-port-id"),
                    "in_node": info.get("input-node-id"),
                    "in_port": info.get("input-port-id"),
                }
            )

    hfp_in = [n for n in bt_inputs if n["profile"] == "headset-audio-gateway" or "sco" in n["name"].lower()]
    hfp_out = [n for n in bt_outputs if n["profile"] == "headset-audio-gateway" or "sco" in n["name"].lower()]
    # Fallback: any active bluez_input + bluez_output pair indicates HFP/HSP call audio
    if not hfp_in and bt_inputs and bt_outputs:
        hfp_in = bt_inputs
    if not hfp_out and bt_inputs and bt_outputs:
        hfp_out = bt_outputs

    return {
        "pipewire_ok": len(objs) > 0,
        "virtual_sinks_ready": from_sink_id is not None and to_sink_id is not None,
        "from_phone_sink": {"name": FROM_PHONE_SINK, "id": from_sink_id},
        "to_phone_sink": {"name": TO_PHONE_SINK, "id": to_sink_id},
        "bt_inputs": bt_inputs,
        "bt_outputs": bt_outputs,
        "hfp_inputs": hfp_in,
        "hfp_outputs": hfp_out,
        "hfp_call_active": bool(hfp_in or hfp_out) if objs else None,
        "usb_sources": usb_sources,
        "usb_sinks": usb_sinks,
        "ports_by_node": ports_by_node,
        "links": links,
    }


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


def ensure_hfp_routing() -> dict[str, Any]:
    """
    Dynamically isolate Classic Bluetooth HFP call audio onto our two virtual sinks:
      - bluez_input.* (from iPhone) -> iphone_hub_from_phone (unlink host speakers)
      - iphone_hub_to_phone:monitor -> bluez_output.* (to iPhone mic, unlink host mic)
    """
    # An idle phone may keep RFCOMM without a PipeWire card. The periodic
    # router must not change Bluetooth trust or reconnect paired devices.
    actions: list[str] = []
    st = inspect_pipewire_hfp()
    if not st["pipewire_ok"]:
        return {"ok": False, "hfp_call_active": None, "reason": "PipeWire not reachable", "actions": actions}
    if not st["virtual_sinks_ready"]:
        return {"ok": False, "reason": "Virtual sinks not loaded (install 50-iphone-hub-audio.conf and restart PipeWire)", "actions": actions}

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
                _run(["pw-link", "-d", str(lk["out_port"]), str(lk["in_port"])])
                actions.append(f"unlink {lk['out_port']}->{lk['in_port']}")
        out_ports = [p for p in ports_by_node.get(nid, []) if p["direction"] == "out"]
        for op in out_ports:
            for ip in from_in_ports:
                already = any(lk["out_port"] == op["id"] and lk["in_port"] == ip["id"] for lk in links)
                if not already:
                    rc, _ = _run(["pw-link", str(op["id"]), str(ip["id"])])
                    if rc == 0:
                        actions.append(f"link {node['name']}:{op['name']}->{FROM_PHONE_SINK}:{ip['name']}")

    # 2. Route iphone_hub_to_phone monitor -> iPhone HFP mic (bluez_output.*)
    for node in st["hfp_outputs"]:
        nid = node["id"]
        # Unlink any link feeding bluez_output from host mic or anything other than iphone_hub_to_phone
        for lk in links:
            if lk["in_node"] == nid and lk["out_node"] != to_id:
                _run(["pw-link", "-d", str(lk["out_port"]), str(lk["in_port"])])
                actions.append(f"unlink {lk['out_port']}->{lk['in_port']}")
        in_ports = [p for p in ports_by_node.get(nid, []) if p["direction"] == "in"]
        for mp in to_mon_ports:
            for ip in in_ports:
                already = any(lk["out_port"] == mp["id"] and lk["in_port"] == ip["id"] for lk in links)
                if not already:
                    rc, _ = _run(["pw-link", str(mp["id"]), str(ip["id"])])
                    if rc == 0:
                        actions.append(f"link {TO_PHONE_SINK}:{mp['name']}->{node['name']}:{ip['name']}")

    return {
        "ok": True,
        "hfp_call_active": st["hfp_call_active"],
        "hfp_inputs": len(st["hfp_inputs"]),
        "hfp_outputs": len(st["hfp_outputs"]),
        "actions": actions,
    }


def collect_audio_status() -> dict[str, Any]:
    ctrl = get_controller_status()
    devs = [d.to_dict() for d in list_bt_devices()]
    pw = inspect_pipewire_hfp()
    connected_phones = [d for d in devs if d["connected"]]
    return {
        "bluetooth": {
            "controller": ctrl,
            "devices": devs,
            "connected_devices": connected_phones,
        },
        "pipewire": {
            "ok": pw["pipewire_ok"],
            "virtual_sinks_ready": pw["virtual_sinks_ready"],
            "from_phone_sink": pw["from_phone_sink"],
            "to_phone_sink": pw["to_phone_sink"],
            "hfp_call_active": pw["hfp_call_active"],
            "hfp_inputs": pw["hfp_inputs"],
            "hfp_outputs": pw["hfp_outputs"],
            "bt_inputs": pw["bt_inputs"],
            "bt_outputs": pw["bt_outputs"],
            "usb_sources": pw["usb_sources"],
            "usb_sinks": pw["usb_sinks"],
        },
        "bt_audio_ready": bool(ctrl.get("powered") and ctrl.get("hfp_hf_supported") and pw["virtual_sinks_ready"]),
    }
