#!/usr/bin/env python3
"""Standalone StickS3 home scenarios; simulator by default, optional BlueZ reads."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys

DEVICE = "org.bluez.Device1"
SERVICE = "org.bluez.GattService1"
CHARACTERISTIC = "org.bluez.GattCharacteristic1"
DEVICE_PATH = re.compile(r"/org/bluez/hci[0-9]+/dev_(?:[0-9A-F]{2}_){5}[0-9A-F]{2}")
CHAR_PATH_SUFFIX = re.compile(r"/service[0-9a-f]{4}/char[0-9a-f]{4}")
# (parent service UUID, characteristic UUID)
METRICS = {
    "temperature_c": ("181a", "2a6e"),
    "humidity_pct": ("181a", "2a6f"),
    "battery_pct": ("180f", "2a19"),
}
FIXTURE = {
    "temperature_c": bytes.fromhex("85 09"),  # 24.37 °C
    "humidity_pct": bytes.fromhex("fe 14"),  # 53.74 %
    "battery_pct": bytes.fromhex("4c"),  # 76 %
}


class DemoError(Exception):
    """A user-readable configuration, sensor or transport failure."""


def decode(metric: str, payload: bytes) -> float | int | None:
    """Decode Bluetooth SIG standard little-endian scalar characteristics."""
    if metric == "battery_pct":
        if len(payload) == 1 and payload[0] <= 100:
            return payload[0]
    elif metric == "temperature_c" and len(payload) == 2:
        value = int.from_bytes(payload, "little", signed=True)
        if value == -32768:  # 0x8000: not known
            return None
        if value >= -27315:
            return value / 100
    elif metric == "humidity_pct" and len(payload) == 2:
        value = int.from_bytes(payload, "little")
        if value == 0xFFFF:  # not known
            return None
        if value <= 10000:
            return value / 100
    raise DemoError(f"{metric}: invalid or unsupported characteristic value")


def _uuid(short: str) -> str:
    return f"0000{short}-0000-1000-8000-00805f9b34fb"


def _busctl(verb: str, path: str, interface: str, *args: str) -> list[str]:
    try:
        result = subprocess.run(
            [
                "busctl", "--system", "--no-pager", "--timeout=2s",
                "--auto-start=no", "--allow-interactive-authorization=no",
                verb, "org.bluez", path, interface, *args,
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=3,
        )
        return shlex.split(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        # Don't echo a bus error containing device identifiers into the display.
        raise DemoError(f"BlueZ {args[0]} failed; check the existing connection and permissions") from None


def _property(path: str, interface: str, name: str, kind: str) -> str:
    reply = _busctl("get-property", path, interface, name)
    if len(reply) != 2 or reply[0] != kind:
        raise DemoError(f"Unexpected BlueZ {name} format")
    return reply[1]


def _read_value(path: str, metric: str) -> bytes:
    reply = _busctl("call", path, CHARACTERISTIC, "ReadValue", "a{sv}", "0")
    size = 1 if metric == "battery_pct" else 2
    if len(reply) != 2 + size or reply[:2] != ["ay", str(size)]:
        raise DemoError(f"{metric}: unexpected BlueZ ReadValue length")
    try:
        return bytes(int(value, 10) for value in reply[2:])
    except ValueError:
        raise DemoError(f"{metric}: invalid BlueZ ReadValue byte") from None


def read_room(config: object) -> dict[str, float | int | None]:
    if not isinstance(config, dict) or config.keys() != {"device", "characteristics"}:
        raise DemoError("Config must supply only device and characteristics")
    device = config["device"]
    chars = config["characteristics"]
    if not isinstance(device, str) or DEVICE_PATH.fullmatch(device) is None:
        raise DemoError("Use the specific BlueZ path of your sensor")
    if not isinstance(chars, dict) or not chars or not chars.keys() <= METRICS.keys():
        raise DemoError("Configure temperature_c, humidity_pct and/or battery_pct")
    for path in chars.values():
        if (
            not isinstance(path, str)
            or not path.startswith(device + "/")
            or CHAR_PATH_SUFFIX.fullmatch(path[len(device) :]) is None
        ):
            raise DemoError("Every characteristic must be under the configured device")

    # The caller separately owns pairing and connection. Do not start or retry either.
    for flag in ("Paired", "Connected", "ServicesResolved"):
        if _property(device, DEVICE, flag, "b") != "true":
            raise DemoError(f"Sensor requires an existing paired, connected, resolved BlueZ device ({flag})")

    readings = {}
    for metric, path in chars.items():
        service = path.rsplit("/", 1)[0]
        service_uuid, characteristic_uuid = METRICS[metric]
        if (
            _property(path, CHARACTERISTIC, "Service", "o") != service
            or _property(service, SERVICE, "Device", "o") != device
            or _property(service, SERVICE, "UUID", "s").lower() != _uuid(service_uuid)
            or _property(path, CHARACTERISTIC, "UUID", "s").lower() != _uuid(characteristic_uuid)
        ):
            raise DemoError(f"{metric}: BlueZ object does not match the configured standard characteristic")
        readings[metric] = decode(metric, _read_value(path, metric))
    return readings


def run_demo(args: argparse.Namespace) -> dict:
    scenes = {}
    if args.scene in ("all", "living-room"):
        scenes["living_room"] = {
            "title": "晚安遥控",
            "preset": "living-room-tv-standby",
            "state": "planned_not_sent" if args.confirm_ir else "awaiting_local_confirmation",
            "transmitted": False,
            "appliance_state": "unknown",
        }
    if args.scene in ("all", "room"):
        if args.bluez_config:
            try:
                config = json.loads(args.bluez_config.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raise DemoError("Cannot read BlueZ config JSON") from None
            values, source = read_room(config), "bluez_read_value"
        else:
            values, source = {key: decode(key, value) for key, value in FIXTURE.items()}, "synthetic_fixture"
        scenes["room"] = {"title": "房间温湿度卡", "source": source, **values}
    if args.scene in ("all", "check-in"):
        scenes["check_in"] = {
            "title": "家庭签到提示",
            "routine": "换滤网",
            "state": "button_acknowledged" if args.confirm_check_in else "waiting_for_button",
            "notified_anyone": False,
        }
    return {"mode": "opt_in_read_only" if args.bluez_config else "simulation", "scenes": scenes}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scene", choices=("all", "living-room", "room", "check-in"), default="all")
    parser.add_argument("--confirm-ir", action="store_true", help="simulate confirming the named IR preset")
    parser.add_argument("--confirm-check-in", action="store_true", help="simulate pressing the check-in key")
    parser.add_argument("--bluez-config", type=Path, help="opt in to one read from an already connected sensor; room only")
    args = parser.parse_args()
    if args.bluez_config and args.scene != "room":
        parser.error("--bluez-config is only valid with --scene room")
    if args.confirm_ir and args.scene not in ("all", "living-room"):
        parser.error("--confirm-ir is only valid for the living-room scene")
    if args.confirm_check_in and args.scene not in ("all", "check-in"):
        parser.error("--confirm-check-in is only valid for the check-in scene")
    try:
        print(json.dumps(run_demo(args), ensure_ascii=False, indent=2))
        return 0
    except DemoError as exc:
        print(json.dumps({"error": str(exc), "state": "unavailable"}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
