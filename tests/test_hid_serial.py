import os
import re
import select
import threading
import unittest
from unittest.mock import Mock, patch

from iphone_hub.hid import HIDResult, MockHID, SerialHID


class FakeSerial:
    def __init__(self, *, reply=b"[OK]\n", fail_at=None, probe_ok=False):
        self.reply = reply
        self.fail_at = fail_at
        self.timeout = 1.0
        self.is_open = True
        self.writes = []
        self.tags = []
        self.probe_ok = probe_ok

    def reset_input_buffer(self):
        pass

    def close(self):
        self.is_open = False

    def write(self, payload):
        assert re.fullmatch(rb"\x18@[0-9a-f]{32} [^\n]+\n", payload)
        self.tags.append(payload[1:35])
        self.writes.append(payload[35:])
        self.probing = self.probe_ok and self.writes == [b"s\n"]
        if self.probing:
            return len(payload)
        if self.fail_at == "write":
            raise OSError("write interrupted")
        return len(payload) - (self.fail_at == "short_write")

    def flush(self):
        if not self.probing and self.fail_at == "flush":
            raise OSError("flush interrupted")

    def read_until(self, expected, size):
        if self.probing:
            return self.tags[-1] + b"[STATUS] conn=0 enc=1\n"
        if self.fail_at == "read":
            raise OSError("reply lost")
        return self.tags[-1] + self.reply if self.reply else b""


class TestSerialHID(unittest.TestCase):
    @patch("iphone_hub.hid.time.sleep")
    def test_mutation_is_not_replayed_after_ambiguous_io_error(self, _sleep):
        for phase in ("write", "short_write", "flush", "read"):
            with self.subTest(phase=phase):
                old = FakeSerial(fail_at=phase, probe_ok=True)
                recovered = FakeSerial(reply=b"[STATUS] conn=0 enc=1\n")
                with patch("iphone_hub.hid.serial.Serial", side_effect=[old, recovered]) as constructor:
                    hub = SerialHID("test")
                    result = hub.tap(1, 2)
                    self.assertFalse(result.ok)
                    self.assertTrue(result.outcome_unknown)
                    self.assertIn("not retried", result.reply)
                    self.assertEqual(old.writes, [b"s\n", b"tap 10 20 45\n"])
                    self.assertFalse(old.is_open)
                    constructor.assert_called_once()
                    self.assertTrue(hub.status_info()["ble_connected"])
                    self.assertEqual(recovered.writes, [b"s\n"])

    @patch("iphone_hub.hid.time.sleep")
    def test_status_query_can_reconnect_and_retry_once(self, _sleep):
        old = FakeSerial(fail_at="read")
        new = FakeSerial(reply=b"[STATUS] conn=42 enc=1\n")
        with patch("iphone_hub.hid.serial.Serial", side_effect=[old, new]) as constructor:
            hub = SerialHID("test")
            self.assertTrue(hub.status_info()["ble_connected"])
        self.assertEqual(constructor.call_count, 2)
        self.assertEqual(old.writes, [b"s\n"])
        self.assertEqual(new.writes, [b"s\n"])

    @patch("iphone_hub.hid.time.sleep")
    def test_two_failed_status_connections_do_not_trigger_a_third(self, _sleep):
        old = FakeSerial(fail_at="read")
        new = FakeSerial(fail_at="read")
        with patch("iphone_hub.hid.serial.Serial", side_effect=[old, new]) as constructor:
            hub = SerialHID("test")
            result = hub.status()
        self.assertFalse(result.ok)
        self.assertFalse(result.outcome_unknown)
        self.assertEqual(constructor.call_count, 2)
        self.assertEqual(old.writes, [b"s\n"])
        self.assertEqual(new.writes, [b"s\n"])

    @patch("iphone_hub.hid.time.sleep")
    def test_mutation_timeout_is_unknown_without_resending(self, _sleep):
        port = FakeSerial(reply=b"", probe_ok=True)
        with patch("iphone_hub.hid.serial.Serial", return_value=port) as constructor:
            hub = SerialHID("test")
            result = hub.type_text("中")
        self.assertFalse(result.ok)
        self.assertTrue(result.outcome_unknown)
        self.assertFalse(port.is_open)
        self.assertEqual(port.writes, [b"s\n", "w:中\n".encode()])
        constructor.assert_called_once()

    @patch("iphone_hub.hid.time.sleep")
    def test_connection_failure_before_writing_is_not_ambiguous(self, _sleep):
        port = FakeSerial()
        with patch("iphone_hub.hid.serial.Serial", side_effect=[port, OSError("not connected")]):
            hub = SerialHID("test")
            hub.close()
            result = hub.home()
        self.assertFalse(result.ok)
        self.assertFalse(result.outcome_unknown)
        self.assertEqual(port.writes, [])

    @patch("iphone_hub.hid.time.sleep")
    def test_handle_zero_and_other_handles_are_valid_but_invalid_values_are_not(self, _sleep):
        for status, connected in [(b"conn=0", True), (b"conn=5", True), (b"conn=-1", False),
                                  (b"conn=word", False), (b"conn=0.5", False), (b"", False)]:
            with self.subTest(status=status):
                port = FakeSerial(reply=b"[STATUS] " + status + b"\n")
                with patch("iphone_hub.hid.serial.Serial", return_value=port):
                    hub = SerialHID("test")
                    self.assertIs(hub.status_info()["ble_connected"], connected)
        self.assertTrue(MockHID().status_info()["ble_connected"])
        self.assertFalse(MockHID(ble_connected=False).status_info()["ble_connected"])

    @patch("iphone_hub.hid.time.sleep")
    def test_multiline_text_stops_when_enter_may_have_been_delivered(self, _sleep):
        with patch("iphone_hub.hid.serial.Serial", return_value=FakeSerial()):
            hub = SerialHID("test")
        hub.send_cmd = Mock(side_effect=[
            HIDResult(True, "w:first", "[OK]", 2.0),
            HIDResult(False, "key 00 28", "[ERR] outcome unknown", 3.0, outcome_unknown=True),
        ])
        result = hub.type_text("first\nsecond")
        self.assertFalse(result.ok)
        self.assertTrue(result.outcome_unknown)
        self.assertEqual([call.args[0] for call in hub.send_cmd.call_args_list], ["w:first", "key 00 28"])

    @patch("iphone_hub.hid.time.sleep")
    def test_clear_does_not_backspace_if_select_all_result_is_unknown(self, _sleep):
        port = FakeSerial(fail_at="read", probe_ok=True)
        with patch("iphone_hub.hid.serial.Serial", return_value=port):
            hub = SerialHID("test")
            result = hub.clear()
        self.assertTrue(result.outcome_unknown)
        self.assertEqual(port.writes, [b"s\n", b"key 08 04\n"])

    @patch("iphone_hub.hid.time.sleep")
    def test_legacy_board_fails_closed_without_sending_a_mutation(self, _sleep):
        port = FakeSerial()
        port.read_until = Mock(side_effect=[b"[STATUS] conn=1 enc=1\n", b"[OK] home\n", b""])
        with patch("iphone_hub.hid.serial.Serial", return_value=port):
            result = SerialHID("test").home()
        self.assertFalse(result.ok)
        self.assertFalse(result.outcome_unknown)
        self.assertIn("upgrade", result.reply)
        self.assertEqual(port.writes, [b"s\n"])

    @patch("iphone_hub.hid.time.sleep")
    def test_preflight_all_text_before_any_probe_or_action(self, _sleep):
        port = FakeSerial(probe_ok=True)
        with patch("iphone_hub.hid.serial.Serial", return_value=port):
            hid = SerialHID("test")
            for part in ["x" * 1023, "汉" * 341, "a\x18home", "a\0"]:
                self.assertFalse(hid.type_text("first\n" + part).ok)
            self.assertEqual(port.writes, [])
            self.assertTrue(hid.type_text("汉" * 340 + "ab").ok)
            self.assertEqual(len(port.writes[-1]), 1025)  # 1024 plus LF

    @patch("iphone_hub.hid.time.sleep")
    def test_partial_result_cannot_acknowledge_a_mutation(self, _sleep):
        port = FakeSerial(reply=b"[OK] home", probe_ok=True)
        with patch("iphone_hub.hid.serial.Serial", return_value=port):
            result = SerialHID("test").home()
        self.assertFalse(result.ok)
        self.assertTrue(result.outcome_unknown)

    @patch("iphone_hub.hid.time.sleep")
    def test_stale_status_cannot_authorize_after_status_timeout(self, _sleep):
        old, new = FakeSerial(reply=b""), FakeSerial()
        with patch("iphone_hub.hid.serial.Serial", side_effect=[old, new]):
            hid = SerialHID("test")
            self.assertFalse(hid.status().ok)
            new.read_until = Mock(side_effect=[old.tags[0] + b"[STATUS] conn=0 enc=1\n", b""])
            self.assertFalse(hid.home().ok)
        self.assertEqual(new.writes, [b"s\n"])
        self.assertNotEqual(old.tags, new.tags)

    @unittest.skipUnless(os.name == "posix", "requires a POSIX pseudo-terminal")
    def test_pty_late_ack_after_reopen_is_ignored_even_for_identical_commands(self):
        for same in (False, True):
            with self.subTest(same=same):
                master, slave = os.openpty()
                seen, tags, errors = [], [], []
                def expect(command):
                    line = b""
                    while not line.endswith(b"\n"):
                        self.assertTrue(select.select([master], [], [], 2)[0], "board timed out")
                        line += os.read(master, 1024)
                    self.assertRegex(line, rb"^\x18@[0-9a-f]{32} ")
                    tag = line[1:35]
                    self.assertNotIn(tag, tags)
                    tags.append(tag)
                    self.assertEqual(line[35:], command + b"\n")
                    seen.append(command)
                    return tag

                def board():
                    try:
                        probe = expect(b"s")
                        os.write(master, probe + b"[STATUS] conn=0 enc=1\n")
                        old = expect(b"tap 10 20 45")  # Do not respond until after reopen.
                        current = expect(b"s")
                        os.write(master, current + b"[STATUS] conn=0 enc=1\n")
                        new = expect(b"tap 10 20 45" if same else b"home")
                        os.write(master, b"[EVT] lock=1\n[OK] tap\n" + old + b"[OK] tap 10 20\n"
                                 + new + b"[STATUS] conn=1\n" + new + b"[OK]extra\n")
                        os.write(master, new + b"[ERR] BLE not connected\n")
                    except Exception as exc:
                        errors.append(exc)

                hid = SerialHID(os.ttyname(slave), timeout=0.4)
                task = threading.Thread(target=board, daemon=True)
                task.start()
                try:
                    first = hid.tap(1, 2)
                    second = hid.tap(1, 2) if same else hid.home()
                    task.join(3)
                    self.assertFalse(task.is_alive())
                    self.assertEqual(errors, [])
                    self.assertTrue(first.outcome_unknown)
                    self.assertFalse(second.ok)
                    self.assertFalse(second.outcome_unknown)
                    self.assertEqual(second.reply, "[ERR] BLE not connected")
                    self.assertEqual(len(seen), 4)  # Exactly two probes and two explicit mutations.
                finally:
                    hid.close()
                    os.close(master)
                    os.close(slave)
