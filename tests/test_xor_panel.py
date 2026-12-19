"""XOR panel detection (LED or TFT) from synthetic frames; see test_recordings for replays."""

from functools import reduce
from operator import xor
import unittest
from unittest.mock import Mock

from custom_components.novus300bus.xor_protocol import (
    PANEL_FIRST_EVIDENCE,
    PANEL_SWITCH_EVIDENCE,
    NovusXorParser,
    panel_evidence,
)

from custom_components.novus300bus import _migrate_xor_tft_profile, _save_xor_panel

from tests.test_controls import coordinator


def frame(address, kind, payload_hex):
    payload = bytes.fromhex(payload_hex)
    data = bytes((address, len(payload), kind)) + payload
    return data + bytes((reduce(xor, data, 0xFE),))


# Fan page 00 of LED stage 1 with supply+extract and of TFT stage 3: only byte 15 differs.
LED_P00_STAGE_1 = frame(0x04, 0x04, "00 03 01 57 00 7f 00 00 03 00 c5 05 00 01 01 01 00")
TFT_P00_STAGE_3 = frame(0x04, 0x04, "00 03 01 57 00 7f 00 00 03 00 c5 05 00 01 01 00 00")
# The same page with a byte 15 not seen on any unit: no sign.
AMBIGUOUS_P00 = frame(0x04, 0x04, "00 03 01 57 00 7f 00 00 03 00 c5 05 00 01 01 02 00")
LED_P00_STAGE_2 = frame(0x04, 0x04, "00 03 01 57 00 7f 00 00 03 00 c5 05 00 02 01 01 00")
TFT_P00_STAGE_1 = frame(0x04, 0x04, "00 01 01 00 04 7f 00 00 01 00 c0 a8 00 01 01 00 00")
CLOCK_MODE_3 = frame(0x00, 0x00, "00 31 59 20 00 23 11 26 03 01")
CLOCK_MODE_1 = frame(0x00, 0x00, "00 18 20 23 00 14 12 26 01 01")
# Fan-slave poll status: 15 from the LED unit and from a TFT unit, so it is no sign.
FAN_STATUS_15 = frame(0x01, 0x02, "04 06 15")
FAN_STATUS_1D = frame(0x01, 0x02, "04 06 1d")
# TFT unit of issue #10 (19.12.2026, level 2), one poll cycle as recorded.
TFT_STATUS_15_CLOCK = bytes.fromhex("000a000047101805191226020190")
TFT_STATUS_15_P00 = bytes.fromhex("04110400020100047f0000020000e1000101000074")
PANEL_TIME_MODE_REQUEST = frame(0x01, 0x02, "82 10")


def feed(parser, *frames):
    merged = {}
    for item in frames:
        for reading in parser.feed(item):
            merged.update(reading)
    return merged


class PanelEvidenceTest(unittest.TestCase):
    def test_signs_of_each_panel(self):
        self.assertEqual(panel_evidence(LED_P00_STAGE_2)[0], "led")
        self.assertEqual(panel_evidence(TFT_P00_STAGE_1)[0], "tft")
        self.assertEqual(panel_evidence(CLOCK_MODE_1)[0], "tft")
        self.assertEqual(panel_evidence(PANEL_TIME_MODE_REQUEST)[0], "tft")

    def test_byte_15_decides_only_the_page_both_panels_can_send(self):
        self.assertEqual(panel_evidence(LED_P00_STAGE_1), ("led", "fan page 00 byte 15 = 01"))
        self.assertEqual(panel_evidence(TFT_P00_STAGE_3), ("tft", "fan page 00 byte 15 = 00"))
        # The mode, stage and air mode bytes win over a disagreeing byte 15.
        led_flag_00 = frame(0x04, 0x04, "00 03 01 57 00 7f 00 00 03 00 c5 05 00 02 01 00 00")
        tft_flag_01 = frame(0x04, 0x04, "00 01 01 00 04 7f 00 00 01 00 c0 a8 00 01 01 01 00")
        self.assertEqual(panel_evidence(led_flag_00)[0], "led")
        self.assertEqual(panel_evidence(tft_flag_01)[0], "tft")

    def test_ambiguous_frames_tell_nothing(self):
        for item in (AMBIGUOUS_P00, CLOCK_MODE_3, FAN_STATUS_15, FAN_STATUS_1D):
            self.assertIsNone(panel_evidence(item))


class PanelDetectionTest(unittest.TestCase):
    def test_byte_15_alone_decides_after_three_pages(self):
        for page, panel, key, value in (
            (LED_P00_STAGE_1, "led", "xor_fan_stage", 1),
            (TFT_P00_STAGE_3, "tft", "ventilation_mode", "level_3"),
        ):
            with self.subTest(panel=panel):
                parser = NovusXorParser()
                feed(parser, *[page] * (PANEL_FIRST_EVIDENCE - 1))
                self.assertIsNone(parser.panel)
                values = feed(parser, page)
                self.assertEqual(parser.panel, panel)
                self.assertEqual(values[key], value)

    def test_ambiguous_page_waits_and_is_decoded_once_the_panel_is_known(self):
        parser = NovusXorParser()
        values = feed(parser, AMBIGUOUS_P00, CLOCK_MODE_3)
        self.assertIsNone(parser.panel)
        self.assertNotIn("ventilation_mode", values)
        self.assertNotIn("xor_fan_stage", values)
        self.assertEqual(values["run_state"], "running")
        values = feed(parser, *[LED_P00_STAGE_2] * PANEL_FIRST_EVIDENCE)
        self.assertEqual(parser.panel, "led")
        self.assertEqual(values["xor_panel"], "led")
        self.assertEqual(values["xor_fan_stage"], 2)
        values = feed(parser, AMBIGUOUS_P00)
        self.assertEqual(values["xor_fan_stage"], 1)
        self.assertEqual(values["xor_operating_mode"], "supply_extract")

    def test_tft_unit_with_fan_status_15_is_detected(self):
        parser = NovusXorParser()
        values = feed(parser, TFT_STATUS_15_P00, *[TFT_STATUS_15_CLOCK, FAN_STATUS_15] * 10)
        self.assertEqual(parser.panel, "tft")
        self.assertEqual(values["ventilation_mode"], "level_2")
        self.assertEqual(parser.diagnostics()["panel_evidence"], {"tft": 11})

    def test_same_page_means_stage_3_on_the_tft_panel(self):
        parser = NovusXorParser()
        feed(parser, AMBIGUOUS_P00)
        values = feed(parser, *[CLOCK_MODE_1] * PANEL_FIRST_EVIDENCE)
        self.assertEqual(values["xor_panel"], "tft")
        self.assertEqual(values["ventilation_mode"], "level_3")
        self.assertNotIn("xor_operating_mode", values)

    def test_first_decision_needs_three_agreeing_and_no_contradicting_signs(self):
        parser = NovusXorParser()
        feed(parser, *[CLOCK_MODE_1] * (PANEL_FIRST_EVIDENCE - 1))
        self.assertIsNone(parser.panel)
        feed(parser, LED_P00_STAGE_2, *[CLOCK_MODE_1] * 10)
        self.assertIsNone(parser.panel)  # mixed signs: stay undecided, see diagnostics
        self.assertEqual(parser.diagnostics()["panel_evidence"], {"tft": 12, "led": 1})

    def test_standby_clock_is_stopped_once_decided(self):
        parser = NovusXorParser()
        clock_standby = frame(0x00, 0x00, "00 18 20 23 00 14 12 26 08 00")
        values = feed(parser, clock_standby)
        self.assertEqual(values["run_state"], "unknown")  # one sign so far
        values = feed(parser, *[PANEL_TIME_MODE_REQUEST] * PANEL_FIRST_EVIDENCE)
        self.assertEqual(values["run_state"], "stopped")

    def test_saved_panel_is_kept_against_a_few_contradicting_signs(self):
        parser = NovusXorParser(panel="tft")
        values = feed(parser, CLOCK_MODE_1, *[LED_P00_STAGE_2] * (PANEL_SWITCH_EVIDENCE * 2))
        self.assertEqual(parser.panel, "tft")
        self.assertNotIn("xor_panel", values)
        self.assertEqual(parser.diagnostics()["panel_evidence"], {"tft": 1, "led": 40})

    def test_wrong_saved_panel_is_corrected_after_consistent_evidence(self):
        parser = NovusXorParser(panel="tft")
        values = feed(parser, *[LED_P00_STAGE_2] * (PANEL_SWITCH_EVIDENCE - 1))
        self.assertEqual(parser.panel, "tft")
        self.assertNotIn("xor_panel", values)
        values = feed(parser, LED_P00_STAGE_2)
        self.assertEqual(parser.panel, "led")
        self.assertEqual(values["xor_panel"], "led")


class FilterTest(unittest.TestCase):
    def test_filter_time_from_counter_and_days_byte(self):
        parser = NovusXorParser()
        # LED unit on 05.12.2026: byte 3 = 77 days, counter 6615 x 3 min.
        page = frame(0x04, 0x04, "00 03 01 4d 00 7f 00 00 03 00 d7 19 00 07 04 01 00")
        values = feed(parser, page)
        self.assertEqual(values["xor_filter_days"], 77)
        self.assertEqual(values["xor_filter_runtime"], 6615 * 180)
        self.assertEqual(values["filter_time_remaining"], 77 * 86400)  # interval not known yet
        p10 = frame(0x04, 0x04, "10 11 32 50 09 00 0f 00 11 00 0f 0f 5a 02 64 01 00")
        values = feed(parser, p10)
        self.assertEqual(values["xor_filter_interval_days"], 90)
        self.assertEqual(values["filter_time_remaining"], 90 * 86400 - 6615 * 180)

    def test_disagreeing_interval_falls_back_to_whole_days(self):
        parser = NovusXorParser()
        feed(parser, frame(0x04, 0x04, "10 11 32 50 09 00 0f 00 11 00 0f 0f b4 02 64 01 00"))  # 180
        values = feed(parser, frame(0x04, 0x04, "00 03 01 4d 00 7f 00 00 03 00 d7 19 00 07 04 01 00"))
        self.assertEqual(values["filter_time_remaining"], 77 * 86400)

    def test_due_filter_is_zero(self):
        values = feed(NovusXorParser(), frame(0x04, 0x04, "10 26 37 4a 08 00 0e 00 0e 00 2d 2d 5a 02 64 01 00"),
                      frame(0x04, 0x04, "00 01 01 00 04 7f 00 00 01 00 c0 a8 00 01 01 00 00"))
        self.assertEqual(values["filter_time_remaining"], 0)
        self.assertEqual(values["xor_filter_runtime"], 90 * 86400)


class PanelSavingTest(unittest.TestCase):
    def test_coordinator_reports_a_new_panel_once(self):
        co = coordinator()
        co._config = {"hardware_profile": "xor"}
        co._counter_store = Mock()
        co.on_xor_panel_detected = Mock()
        co._async_publish({"xor_panel": "tft"})
        co.on_xor_panel_detected.assert_called_once_with("tft")
        co._config = {"hardware_profile": "xor", "xor_panel": "tft"}
        co._async_publish({"xor_panel": "tft"})
        co.on_xor_panel_detected.assert_called_once()

    def test_pre_release_tft_profile_is_migrated_to_xor(self):
        hass = Mock()
        entry = Mock(data={"serial_port": "socket://x:1"}, options={"hardware_profile": "xor_tft"})
        _migrate_xor_tft_profile(hass, entry)
        hass.config_entries.async_update_entry.assert_called_once_with(
            entry,
            data={"serial_port": "socket://x:1", "xor_panel": "tft"},
            options={"hardware_profile": "xor"},
        )
        hass = Mock()
        _migrate_xor_tft_profile(hass, Mock(data={}, options={"hardware_profile": "xor"}))
        hass.config_entries.async_update_entry.assert_not_called()

    def test_detected_panel_is_saved_in_the_entry_data(self):
        hass = Mock()
        entry = Mock(data={"hardware_profile": "xor"})
        _save_xor_panel(hass, entry, "led")
        hass.config_entries.async_update_entry.assert_called_once_with(
            entry, data={"hardware_profile": "xor", "xor_panel": "led"}
        )
        hass = Mock()
        _save_xor_panel(hass, Mock(data={"xor_panel": "led"}), "led")
        hass.config_entries.async_update_entry.assert_not_called()


if __name__ == "__main__":
    unittest.main()
