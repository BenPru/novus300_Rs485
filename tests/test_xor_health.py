"""XOR bus health: fault code, EWT-Klappe tick, polls and replies (synthetic frames)."""

import unittest
from unittest.mock import Mock, patch

from custom_components.novus300bus.xor_protocol import (
    NovusXorParser,
    fault_device,
    fault_message,
)

from tests.test_controls import coordinator
from tests.test_xor_panel import feed, frame


def clock(fault, second="00"):
    return frame(0x00, 0x00, f"{fault:02x} {second} 20 23 00 14 12 26 01 01")


PANEL_EWT_TICKED = [frame(0x02, 0x03, "a0 10"), frame(0x01, 0x04, "a0 02 32 00 dc 00 05" + " 00" * 10)]
PANEL_EWT_UNTICKED = [frame(0x02, 0x03, "a0 10"), frame(0x01, 0x04, "a0 00 32 00 dc 00 05" + " 00" * 10)]
# 07 numbering: page a0 from 07 is record 40 (bypass), not the accessory record.
EWT_WRITES_BYPASS = [frame(0x07, 0x03, "a0 10"), frame(0x01, 0x04, "a0 d2 00 c8" + " 00" * 13)]


class FaultCodeTest(unittest.TestCase):
    def test_codes(self):
        self.assertEqual(fault_message(0x00), "none")
        self.assertEqual(fault_message(0x05), "supply_air_too_low")
        self.assertEqual(fault_message(97), "ghe_flap_comm_error")
        self.assertEqual(fault_device(97)[1], "07 (EWT-Klappe)")
        self.assertEqual(fault_message(93), "control_unit_error")
        self.assertEqual(fault_message(94), "fan_slave_comm_error")
        self.assertEqual(fault_message(95), "defroster_comm_error")
        self.assertEqual(fault_message(96), "heater_comm_error")
        self.assertEqual(fault_message(0x42), "code_66")
        self.assertIsNone(fault_device(0x05))

    def test_message_is_sent_once_per_change(self):
        parser = NovusXorParser(panel="tft")
        values = feed(parser, clock(0))
        self.assertEqual((values["message"], values["message_code"]), ("none", 0))
        values = feed(parser, clock(0, "01"))
        self.assertNotIn("message", values)
        values = feed(parser, clock(97, "02"))
        self.assertEqual((values["message"], values["xor_fault_code"]), ("ghe_flap_comm_error", 97))
        self.assertEqual(parser.diagnostics()["fault"], "97 (07 (EWT-Klappe) does not answer)")


class BusTrackingTest(unittest.TestCase):
    def test_every_valid_frame_reaches_the_callback(self):
        seen = []
        parser = NovusXorParser(on_frame=seen.append)
        poll = frame(0x07, 0x01, "")
        parser.feed(poll + b"\x55" + clock(0))
        self.assertEqual(seen, [poll, clock(0)])

    def test_ewt_tick_comes_only_from_the_panel(self):
        parser = NovusXorParser()
        self.assertTrue(feed(parser, *PANEL_EWT_TICKED)["xor_ewt_enabled"])
        self.assertNotIn("xor_ewt_enabled", feed(parser, *EWT_WRITES_BYPASS))
        self.assertFalse(feed(parser, *PANEL_EWT_UNTICKED)["xor_ewt_enabled"])
        # The master passes the record on to the panel.
        values = feed(parser, frame(0x02, 0x04, "a0 02 32 00 dc 00 05" + " 00" * 10))
        self.assertTrue(values["xor_ewt_enabled"])
        self.assertTrue(parser.diagnostics()["ewt_enabled"])

    def test_polls_and_replies(self):
        parser = NovusXorParser()
        self.assertIsNone(parser.last_poll_age(0x07))
        feed(parser, frame(0x07, 0x01, ""))
        self.assertLess(parser.last_poll_age(0x07), 1)
        self.assertIn("07", parser.diagnostics()["seconds_since_poll"])
        values = feed(parser, frame(0x01, 0x02, "04 06 1d"))
        self.assertNotIn("xor_foreign_07", values)
        # A reply from 07 that we did not send (the converter does not echo ours).
        self.assertTrue(feed(parser, frame(0x01, 0x02, "07 01 00"))["xor_foreign_07"])
        self.assertNotIn("xor_foreign_07", feed(parser, frame(0x01, 0x02, "b7 10")))
        self.assertEqual(parser.diagnostics()["poll_replies_seen"], {"04": 1, "07": 2})


class FaultIssueTest(unittest.TestCase):
    def test_communication_fault_raises_and_clears_a_repair_issue(self):
        co = coordinator()
        co._config = {"hardware_profile": "xor"}
        co._entry_id = "abc"
        co.hass = Mock()
        co.on_xor_panel_detected = None
        with patch("custom_components.novus300bus.coordinator.ir") as ir:
            co._async_publish({"message": "ghe_flap_comm_error", "message_code": 97, "xor_fault_code": 97})
            ir.async_create_issue.assert_called_once()
            args, kwargs = ir.async_create_issue.call_args
            self.assertEqual(args[2], "xor_comm_fault_abc")
            self.assertEqual(kwargs["translation_placeholders"], {"code": "097", "device": "07 (EWT-Klappe)"})
            co._async_publish({"message": "supply_air_too_low", "message_code": 5, "xor_fault_code": 5})
            ir.async_delete_issue.assert_called_once()
        self.assertEqual(co.message_history()[0]["message"], "supply_air_too_low")

    def test_led_run_state_unknown_is_no_transition(self):
        co = coordinator({"run_state": "unknown", "status_events": '[{"time": "2026-12-17T10:00:00+01:00", "kind": "run_state", "state": "unknown", "raw": "0"}]'})
        co._config = {"hardware_profile": "xor"}
        self.assertIsNone(co.transient_event())
        co._config = {}
        self.assertIsNotNone(co.transient_event())


if __name__ == "__main__":
    unittest.main()
