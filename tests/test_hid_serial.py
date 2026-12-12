import unittest
from unittest.mock import Mock, patch

from iphone_hub.hid import HIDResult, MockHID, SerialHID


class FakeSerial:
    def __init__(self, *, reply=b"[OK]\n", fail_at=None):
        self.reply = reply
        self.fail_at = fail_at
        self.timeout = 1.0
        self.is_open = True
        self.writes = []

    def reset_input_buffer(self):
        pass

    def close(self):
        self.is_open = False

    def write(self, payload):
        self.writes.append(payload)
        if self.fail_at == "write":
            raise OSError("write interrupted")
        return len(payload) - (self.fail_at == "short_write")

    def flush(self):
        if self.fail_at == "flush":
            raise OSError("flush interrupted")

    def readline(self):
        if self.fail_at == "read":
            raise OSError("reply lost")
        return self.reply


class TestSerialHID(unittest.TestCase):
    @patch("iphone_hub.hid.time.sleep")
    def test_mutation_is_not_replayed_after_ambiguous_io_error(self, _sleep):
        for phase in ("write", "short_write", "flush", "read"):
            with self.subTest(phase=phase):
                old = FakeSerial(fail_at=phase)
                recovered = FakeSerial(reply=b"[STATUS] conn=0 enc=1\n")
                with patch("iphone_hub.hid.serial.Serial", side_effect=[old, recovered]) as constructor:
                    hub = SerialHID("test")
                    result = hub.tap(1, 2)
                    self.assertFalse(result.ok)
                    self.assertTrue(result.outcome_unknown)
                    self.assertIn("not retried", result.reply)
                    self.assertEqual(old.writes, [b"tap 10 20 45\n"])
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
        port = FakeSerial(reply=b"")
        with (
            patch("iphone_hub.hid.serial.Serial", return_value=port) as constructor,
            patch("iphone_hub.hid.time.perf_counter", side_effect=[0.0, 0.0, 1.0, 1.0]),
        ):
            hub = SerialHID("test")
            result = hub.type_text("中")
        self.assertFalse(result.ok)
        self.assertTrue(result.outcome_unknown)
        self.assertFalse(port.is_open)
        self.assertEqual(port.writes, ["w:中\n".encode()])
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
        port = FakeSerial(fail_at="read")
        with patch("iphone_hub.hid.serial.Serial", return_value=port):
            hub = SerialHID("test")
            result = hub.clear()
        self.assertTrue(result.outcome_unknown)
        self.assertEqual(port.writes, [b"key 08 04\n"])
