"""XOR bus, TFT panel: XOR values mapped onto the regular entities, strictly read-only.

Payloads are copied from owner-labelled passive captures of a Novus 300 with TFT panel
(SWZ.0015/0016, ETA.0017, ST0.0040), December 2026.
"""

from functools import reduce
from operator import xor
import unittest
from unittest.mock import Mock, patch

from homeassistant.const import Platform
from homeassistant.exceptions import HomeAssistantError

from custom_components.novus300bus import _platforms, _remove_xor_noise
from custom_components.novus300bus.select import NovusModeSelect
from custom_components.novus300bus.sensor import NovusSensor, XOR_TFT_SENSORS
from custom_components.novus300bus.switch import NovusPowerSwitch
from custom_components.novus300bus.switch import async_setup_entry as setup_switches
from custom_components.novus300bus.xor_protocol import NovusXorParser

from tests.test_controls import coordinator


def frame(address, kind, payload_hex):
    payload = bytes.fromhex(payload_hex)
    data = bytes((address, len(payload), kind)) + payload
    return data + bytes((reduce(xor, data, 0xFE),))


def clock(mode, running, second=0x18):
    # 23:20:SS on 14.12.26, BCD, then mode and run flag.
    return frame(0x00, 0x00, f"00 {second:02x} 20 23 00 14 12 26 {mode:02x} {running:02x}")


UNIT_P00_STAGE_2 = frame(0x04, 0x04, "00 02 01 00 04 7f 00 00 02 00 c0 a8 00 01 01 00 00")
UNIT_P00_STAGE_1 = frame(0x04, 0x04, "00 01 01 00 04 7f 00 00 01 00 c0 a8 00 01 01 00 00")
UNIT_P00_STANDBY = frame(0x04, 0x04, "00 08 01 00 04 7f 00 00 01 00 c0 a8 00 01 01 00 00")
UNIT_P10 = frame(0x04, 0x04, "10 26 37 4a 08 00 0e 00 0e 00 2d 2d 5a 02 64 01 00")
UNIT_P20 = frame(0x04, 0x04, "20 d2 00 82 00 05 06 00 a4 5d 12 64 28 c8 00 00 11")
COUNTERS = frame(0x02, 0x04, "f0 00 00 38 12 ab 00 0d 13 03 56 00 0d 00 00 7c 00")
# Panel command (01:04 page 00) must not be read as unit state.
PANEL_COMMAND = frame(0x01, 0x04, "00 02 34 14 17 00 0e 0c 1a 01 01 00 00 00 00 00 00")


def decode(stream, size=5, panel="tft"):
    parser = NovusXorParser(panel=panel)
    merged = {}
    for offset in range(0, len(stream), size):
        for reading in parser.feed(stream[offset : offset + size]):
            merged.update(reading)
    return merged


def duration(years, days, hours, minutes):
    return (((years * 365 + days) * 24 + hours) * 60 + minutes) * 60


class XorTftParserTest(unittest.TestCase):
    def test_maps_unit_pages_onto_regular_keys(self):
        values = decode(UNIT_P00_STAGE_2 + UNIT_P10 + UNIT_P20 + COUNTERS + clock(2, 1))
        self.assertEqual(values["ventilation_mode"], "level_2")
        self.assertEqual(values["ventilation_mode_raw"], 2)
        self.assertEqual(values["xor_fan_stage"], 2)
        self.assertEqual(values["run_state"], "running")
        self.assertEqual(values["clock"], "2026-12-14T23:20:18")
        # Panel menu: 38/55/74 %, boost 45 min, away 45 min; bypass 21.0/13.0 degC.
        self.assertEqual(
            [values[f"fan_level_{n}_percentage"] for n in (1, 2, 3)], [38, 55, 74]
        )
        self.assertEqual(values["boost_duration_minutes"], 45)
        self.assertEqual(values["away_duration_minutes"], 45)
        # Panel: Disbalance 8/14/14 % (bytes 4-9, int16 LE).
        self.assertEqual(
            [values[f"fan_level_{n}_imbalance"] for n in (1, 2, 3)], [8.0, 14.0, 14.0]
        )
        self.assertEqual(values["xor_bypass_upper_temperature"], 21.0)
        self.assertEqual(values["xor_bypass_lower_temperature"], 13.0)
        # Counters: 13 y 171 d 18:56 total, 13 y 86 d 3:19 fan.
        self.assertEqual(values["operating_time"], duration(13, 171, 18, 56))
        self.assertEqual(values["fan_operating_time"], duration(13, 86, 3, 19))

    def test_modes_including_standby(self):
        for raw, expected in (
            (1, "level_1"), (2, "level_2"), (3, "level_3"), (4, "boost"),
            (5, "away"), (6, "automatic"), (8, "standby"), (7, "unknown"),
        ):
            with self.subTest(raw=raw):
                page = frame(0x04, 0x04, f"00 {raw:02x} 01 00 04 7f 00 00 01 00 c0 a8 00 01 01 00 00")
                self.assertEqual(decode(page)["ventilation_mode"], expected)

    def test_standby_keeps_last_stage_and_run_state_follows_clock(self):
        values = decode(UNIT_P00_STANDBY + clock(8, 0))
        self.assertEqual(values["ventilation_mode"], "standby")
        self.assertEqual(values["xor_fan_stage"], 1)
        self.assertEqual(values["run_state"], "stopped")
        self.assertEqual(decode(clock(1, 0))["run_state"], "starting")
        self.assertEqual(decode(clock(1, 1))["run_state"], "running")

    def test_stage_changes_in_order_and_panel_command_ignored(self):
        stream = UNIT_P00_STAGE_2 + PANEL_COMMAND + UNIT_P00_STAGE_1 + UNIT_P00_STAGE_2
        parser = NovusXorParser(panel="tft")
        modes = [
            r["ventilation_mode"]
            for offset in range(0, len(stream), 3)
            for r in parser.feed(stream[offset : offset + 3])
            if "ventilation_mode" in r
        ]
        self.assertEqual(modes, ["level_2", "level_1", "level_2"])

    def test_led_panel_shares_pages_but_not_the_tft_mode(self):
        values = decode(UNIT_P00_STAGE_2 + UNIT_P10 + COUNTERS + clock(3, 1), panel="led")
        self.assertNotIn("ventilation_mode", values)
        self.assertEqual(values["run_state"], "running")
        self.assertEqual(values["fan_level_1_percentage"], 38)
        self.assertEqual(values["operating_time"], duration(13, 171, 18, 56))

    def test_unknown_panel_rejected(self):
        with self.assertRaises(ValueError):
            NovusXorParser(panel="other")


def tft_coordinator(values=None):
    co = coordinator(values)
    co._config = {"hardware_profile": "xor", "xor_panel": "tft"}
    return co


class XorTftCoordinatorTest(unittest.IsolatedAsyncioTestCase):
    def test_profile_is_read_only_with_regular_platforms(self):
        co = tft_coordinator()
        self.assertTrue(co.read_only)
        self.assertTrue(co.xor_tft)
        self.assertEqual(
            set(_platforms(co)),
            {Platform.SENSOR, Platform.BUTTON, Platform.SELECT, Platform.SWITCH},
        )
        for config in ({"hardware_profile": "xor"}, {"hardware_profile": "xor", "xor_panel": "led"}):
            with self.subTest(config=config):
                plain = coordinator()
                plain._config = config
                self.assertFalse(plain.xor_tft)
                self.assertEqual(
                    set(_platforms(plain)), {Platform.SENSOR, Platform.BUTTON, Platform.SWITCH}
                )

    def test_pre_release_profile_key_means_xor_with_tft_panel(self):
        co = coordinator()
        co._config = {"hardware_profile": "xor_tft"}
        self.assertEqual(co.hardware_profile, "xor")
        self.assertEqual(co.xor_panel, "tft")
        self.assertTrue(co.read_only)

    async def test_writes_raise_before_sending(self):
        co = tft_coordinator({"run_state": "running"})
        for call in (
            co.async_set_ventilation_mode("level_1"),
            co.async_set_power(False),
            co.async_sync_clock(),
            co.async_reset_filter(),
        ):
            with self.assertRaises(HomeAssistantError):
                await call
        co._async_send.assert_not_called()

    async def test_only_power_switch_is_created(self):
        co = tft_coordinator()
        added = Mock()
        await setup_switches(Mock(), Mock(runtime_data=co), added)
        entities = added.call_args.args[0]
        self.assertEqual([type(e) for e in entities], [NovusPowerSwitch])

    def test_per_second_sensors_are_not_created(self):
        keys = {d.key for d in XOR_TFT_SENSORS}
        for key in ("xor_frames_received", "xor_clock", "xor_last_page", "xor_fan_stage", "xor_operating_mode"):
            self.assertNotIn(key, keys)

    def test_per_second_sensors_are_removed_from_registry(self):
        registry = Mock()
        registry.async_get_entity_id.side_effect = lambda domain, _, uid: f"{domain}.{uid}"
        with patch("custom_components.novus300bus.er.async_get", return_value=registry):
            _remove_xor_noise(Mock(), True)
        removed = [c.args[0] for c in registry.async_remove.call_args_list]
        self.assertEqual(removed, [
            "sensor.novus300bus_xor_frames_received",
            "sensor.novus300bus_xor_clock",
            "sensor.novus300bus_xor_last_page",
            "sensor.novus300bus_xor_fan_stage",
            "sensor.novus300bus_xor_operating_mode",
        ])

    def test_select_shows_standby_and_last_level(self):
        co = tft_coordinator()
        co.data = decode(UNIT_P00_STANDBY + clock(8, 0))
        co._values = dict(co.data)
        select = NovusModeSelect(co)
        self.assertIsNone(select.current_option)  # standby is not a selectable option
        self.assertEqual(select.extra_state_attributes["ventilation_mode"], "standby")
        self.assertEqual(select.extra_state_attributes["last_manual_level"], "level_1")
        self.assertEqual(select.extra_state_attributes["raw_value"], 8)
        crc = coordinator({"ventilation_mode": "level_1"})
        self.assertIsNone(NovusModeSelect(crc).extra_state_attributes)

    def test_entities_show_xor_values(self):
        co = tft_coordinator()
        co.data = decode(UNIT_P00_STAGE_2 + UNIT_P10 + COUNTERS + clock(2, 1))
        co._values = dict(co.data)
        select = NovusModeSelect(co)
        self.assertEqual(select.current_option, "level_2")
        self.assertEqual(select.extra_state_attributes["last_manual_level"], "level_2")
        power = NovusPowerSwitch(co)
        self.assertTrue(power.is_on)
        self.assertEqual(power.extra_state_attributes["config_fan_level_2_percentage"], 55)
        sensors = {d.key: NovusSensor(co, d) for d in XOR_TFT_SENSORS}
        self.assertNotIn("supply_air_temperature", sensors)
        self.assertEqual(sensors["operating_time"].native_value, round(duration(13, 171, 18, 56) / 3600, 2))


if __name__ == "__main__":
    unittest.main()
