import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import demo

DEVICE = "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF"
ESS = DEVICE + "/service0001"
TEMPERATURE = ESS + "/char0002"
CONF = {"device": DEVICE, "characteristics": {"temperature_c": TEMPERATURE}}
CLI = Path(__file__).with_name("demo.py")


class HomeDemoTests(unittest.TestCase):
    def test_cli_default_is_simulation(self):
        result = subprocess.run([sys.executable, str(CLI)], capture_output=True, text=True, check=True)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["mode"], "simulation")
        self.assertEqual(payload["scenes"]["room"]["temperature_c"], 24.37)
        self.assertEqual(payload["scenes"]["room"]["humidity_pct"], 53.74)
        self.assertEqual(payload["scenes"]["room"]["battery_pct"], 76)
        self.assertEqual(payload["scenes"]["room"]["source"], "synthetic_fixture")
        self.assertFalse(payload["scenes"]["living_room"]["transmitted"])
        self.assertFalse(payload["scenes"]["check_in"]["notified_anyone"])

    def test_simulated_confirmations_never_use_busctl(self):
        output = io.StringIO()
        with patch.object(sys, "argv", [str(CLI), "--confirm-ir", "--confirm-check-in"]), \
                patch.object(demo.subprocess, "run") as subprocess_run, contextlib.redirect_stdout(output):
            self.assertEqual(demo.main(), 0)
            subprocess_run.assert_not_called()
        scenes = json.loads(output.getvalue())["scenes"]
        self.assertEqual(scenes["living_room"]["state"], "planned_not_sent")
        self.assertEqual(scenes["living_room"]["appliance_state"], "unknown")
        self.assertFalse(scenes["living_room"]["transmitted"])
        self.assertEqual(scenes["check_in"]["state"], "button_acknowledged")
        self.assertFalse(scenes["check_in"]["notified_anyone"])

    def test_read_only_cli_through_mock_busctl(self):
        replies = [
            "b true", "b true", "b true",
            f'o "{ESS}"', f'o "{DEVICE}"',
            f's "{demo._uuid("181a")}"', f's "{demo._uuid("2a6e")}"',
            "ay 2 6 255",  # -2.50 C
        ]
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "sensor.json"
            path.write_text(json.dumps(CONF))
            argv = [str(CLI), "--scene", "room", "--bluez-config", str(path)]
            output = io.StringIO()
            with patch.object(sys, "argv", argv), patch.object(demo.subprocess, "run", side_effect=[
                subprocess.CompletedProcess([], 0, stdout=value) for value in replies
            ]) as runner, contextlib.redirect_stdout(output):
                self.assertEqual(demo.main(), 0)
        payload = json.loads(output.getvalue())
        self.assertEqual(payload["mode"], "opt_in_read_only")
        self.assertEqual(payload["scenes"]["room"]["temperature_c"], -2.5)
        self.assertEqual(payload["scenes"]["room"]["source"], "bluez_read_value")
        calls = [call.args[0] for call in runner.call_args_list]
        self.assertTrue(all("--auto-start=no" in call and "--allow-interactive-authorization=no" in call for call in calls))
        self.assertEqual([call[6] for call in calls], ["get-property"] * 7 + ["call"])
        self.assertEqual(calls[-1][7:], ["org.bluez", TEMPERATURE, demo.CHARACTERISTIC, "ReadValue", "a{sv}", "0"])

    def test_unpaired_stops_without_read(self):
        with patch.object(demo, "_busctl", return_value=["b", "false"]) as bus:
            with self.assertRaisesRegex(demo.DemoError, "Paired"):
                demo.read_room(CONF)
            bus.assert_called_once_with("get-property", DEVICE, demo.DEVICE, "Paired")

    def test_wrong_device_path_does_not_touch_bus(self):
        wrong = {"device": DEVICE, "characteristics": {"temperature_c": TEMPERATURE.replace("FF", "FE")}}
        with patch.object(demo, "_busctl") as bus, self.assertRaisesRegex(demo.DemoError, "configured device"):
            demo.read_room(wrong)
        bus.assert_not_called()

    def test_wrong_characteristic_uuid_does_not_read_value(self):
        replies = [["b", "true"]] * 3 + [
            ["o", ESS], ["o", DEVICE], ["s", demo._uuid("181a")], ["s", demo._uuid("2a6f")],
        ]
        with patch.object(demo, "_busctl", side_effect=replies) as bus:
            with self.assertRaisesRegex(demo.DemoError, "does not match"):
                demo.read_room(CONF)
            self.assertTrue(all(call.args[0] == "get-property" for call in bus.call_args_list))

    def test_unknown_or_malformed_measurements(self):
        self.assertIsNone(demo.decode("temperature_c", bytes.fromhex("00 80")))
        self.assertIsNone(demo.decode("humidity_pct", bytes.fromhex("ff ff")))
        for metric, value in [("temperature_c", b"\x00"), ("humidity_pct", b"\x11\x27"), ("battery_pct", b"\x65")]:
            with self.subTest(metric=metric), self.assertRaises(demo.DemoError):
                demo.decode(metric, value)

    def test_read_value_shape_is_strict(self):
        for bogus in (["ay", "1", "5"], ["ay", "2", "256", "0"], ["ay", "2", "0", "x"], ["as", "2", "0", "0"]):
            with self.subTest(bogus=bogus), patch.object(demo, "_busctl", return_value=bogus):
                with self.assertRaises(demo.DemoError):
                    demo._read_value(TEMPERATURE, "temperature_c")


if __name__ == "__main__":
    unittest.main()
