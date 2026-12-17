"""XOR panel detection (LED or TFT) from synthetic frames; see test_recordings for replays."""

from functools import reduce
from operator import xor
import unittest
from unittest.mock import Mock

from custom_components.novus300bus.xor_protocol import (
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


# Fan page 00 that both panels can send: TFT stage 3, or LED stage 1 with supply+extract.
AMBIGUOUS_P00 = frame(0x04, 0x04, "00 03 01 57 00 7f 00 00 03 00 c5 05 00 01 01 01 00")
LED_P00_STAGE_2 = frame(0x04, 0x04, "00 03 01 57 00 7f 00 00 03 00 c5 05 00 02 01 01 00")
TFT_P00_STAGE_1 = frame(0x04, 0x04, "00 01 01 00 04 7f 00 00 01 00 c0 a8 00 01 01 00 00")
CLOCK_MODE_3 = frame(0x00, 0x00, "00 31 59 20 00 23 11 26 03 01")
CLOCK_MODE_1 = frame(0x00, 0x00, "00 18 20 23 00 14 12 26 01 01")
FAN_STATUS_LED = frame(0x01, 0x02, "04 06 15")
FAN_STATUS_TFT = frame(0x01, 0x02, "04 06 1d")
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
        self.assertEqual(panel_evidence(FAN_STATUS_LED)[0], "led")
        self.assertEqual(panel_evidence(TFT_P00_STAGE_1)[0], "tft")
        self.assertEqual(panel_evidence(CLOCK_MODE_1)[0], "tft")
        self.assertEqual(panel_evidence(FAN_STATUS_TFT)[0], "tft")
        self.assertEqual(panel_evidence(PANEL_TIME_MODE_REQUEST)[0], "tft")
        # A write request from the fan slave keeps its status byte.
        self.assertEqual(panel_evidence(frame(0x01, 0x02, "84 06 1d"))[0], "tft")

    def test_ambiguous_frames_tell_nothing(self):
        for item in (AMBIGUOUS_P00, CLOCK_MODE_3, frame(0x01, 0x02, "04 06 33")):
            self.assertIsNone(panel_evidence(item))


class PanelDetectionTest(unittest.TestCase):
    def test_ambiguous_page_waits_and_is_decoded_once_the_panel_is_known(self):
        parser = NovusXorParser()
        values = feed(parser, AMBIGUOUS_P00, CLOCK_MODE_3)
        self.assertIsNone(parser.panel)
        self.assertNotIn("ventilation_mode", values)
        self.assertNotIn("xor_fan_stage", values)
        self.assertEqual(values["run_state"], "running")
        values = feed(parser, FAN_STATUS_LED)
        self.assertEqual(parser.panel, "led")
        self.assertEqual(values["xor_panel"], "led")
        self.assertEqual(values["xor_fan_stage"], 1)
        self.assertEqual(values["xor_operating_mode"], "supply_extract")

    def test_same_page_means_stage_3_on_the_tft_panel(self):
        parser = NovusXorParser()
        feed(parser, AMBIGUOUS_P00)
        values = feed(parser, FAN_STATUS_TFT)
        self.assertEqual(values["xor_panel"], "tft")
        self.assertEqual(values["ventilation_mode"], "level_3")
        self.assertNotIn("xor_operating_mode", values)

    def test_saved_panel_is_kept_against_a_few_contradicting_signs(self):
        parser = NovusXorParser(panel="tft")
        values = feed(parser, FAN_STATUS_TFT, *[FAN_STATUS_LED] * (PANEL_SWITCH_EVIDENCE * 2))
        self.assertEqual(parser.panel, "tft")
        self.assertNotIn("xor_panel", values)
        self.assertEqual(parser.diagnostics()["panel_evidence"], {"tft": 1, "led": 40})

    def test_wrong_saved_panel_is_corrected_after_consistent_evidence(self):
        parser = NovusXorParser(panel="tft")
        values = feed(parser, *[FAN_STATUS_LED] * (PANEL_SWITCH_EVIDENCE - 1))
        self.assertEqual(parser.panel, "tft")
        self.assertNotIn("xor_panel", values)
        values = feed(parser, FAN_STATUS_LED)
        self.assertEqual(parser.panel, "led")
        self.assertEqual(values["xor_panel"], "led")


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
