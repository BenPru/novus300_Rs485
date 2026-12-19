"""Coordinator wiring of the 07 responder: reader-thread replies, echo, foreign 07, write API."""

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from homeassistant.exceptions import HomeAssistantError

from custom_components.novus300bus.config_flow import NovusOptionsFlow
from custom_components.novus300bus.xor_protocol import NovusXorParser
from custom_components.novus300bus.xor_responder import POLL_REPLY, XorResponder, build

from tests.test_controls import coordinator

POLL07 = build(0x07, 0x01)
FOREIGN_REPLY = build(0x01, 0x02, b"\x07\x01\x00")


class FakePort:
    port = "socket://192.0.2.1:4196"

    def __init__(self, echo=False):
        self.writes = []
        self.echo = echo

    def write(self, frame):
        self.writes.append(bytes(frame))


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class Bus:
    """A coordinator with writing enabled, its parser and a fake connection, on a fake clock."""

    def __init__(self, write=True, panel="tft", echo=False):
        self.clock = Clock()
        self.patch = patch("custom_components.novus300bus.coordinator.monotonic", self.clock)
        self.patch.start()
        co = coordinator()
        co._config = {
            "hardware_profile": "xor", "xor_panel": panel, "xor_write": write,
            "serial_port": "/dev/ttyUSB0" if echo else FakePort.port,
        }
        co._responder = XorResponder() if co.xor_write_enabled else None
        co._parser = NovusXorParser(panel=panel, on_frame=co._on_xor_frame)
        co._serial = self.port = FakePort()
        self.co, self.echo = co, echo

    def stop(self):
        self.patch.stop()

    def send(self, frame, dt=0.135):
        """The master sends a frame; an echoing adapter returns what we wrote right after."""
        self.clock.t += dt
        before = len(self.port.writes)
        self.co._parser.feed(frame)
        if self.echo:
            for written in self.port.writes[before:]:
                self.clock.t += 0.003
                self.co._parser.feed(written)
        return self.port.writes[before:]

    def join(self):
        for _ in range(4):  # the first poll seen may be a scan poll, then three more
            self.send(POLL07, 1.03)
        assert self.co._responder.joined


class GatingTest(unittest.TestCase):
    def test_writing_needs_the_tft_panel_and_the_option(self):
        for config, enabled in (
            ({"hardware_profile": "xor", "xor_panel": "tft", "xor_write": True}, True),
            ({"hardware_profile": "xor", "xor_panel": "tft"}, False),
            ({"hardware_profile": "xor", "xor_panel": "led", "xor_write": True}, False),
            ({"hardware_profile": "xor", "xor_write": True}, False),
            ({"hardware_profile": "crc16", "xor_write": True}, False),
        ):
            co = coordinator()
            co._config = config
            self.assertEqual(co.xor_write_enabled, enabled, config)

    def test_without_writing_nothing_is_ever_sent(self):
        bus = Bus(write=False)
        try:
            for _ in range(5):
                self.assertEqual(bus.send(POLL07, 1.03), [])
            self.assertEqual(bus.send(build(0x07, 0x04, bytes(17))), [])
        finally:
            bus.stop()


class ReaderTest(unittest.TestCase):
    def setUp(self):
        self.bus = Bus()
        self.addCleanup(self.bus.stop)

    def test_polls_answered_from_the_reader_after_joining(self):
        for _ in range(3):  # a possible scan poll, then two of the three join polls
            self.assertEqual(self.bus.send(POLL07, 1.03), [])
        self.assertEqual(self.bus.send(POLL07, 1.03), [POLL_REPLY])
        self.assertEqual(self.bus.send(build(0x04, 0x01)), [])  # other addresses: never

    def test_echo_of_our_reply_is_not_a_foreign_07(self):
        self.bus = Bus(echo=True)  # a USB adapter that reads back what we send
        self.addCleanup(self.bus.stop)
        self.bus.join()
        self.bus.send(POLL07)
        self.assertFalse(self.bus.co._foreign_07)
        self.assertNotIn("07", self.bus.co._parser.diagnostics()["poll_replies_seen"])
        self.assertEqual(self.bus.send(POLL07), [POLL_REPLY])

    def test_second_copy_of_our_reply_on_a_usb_adapter_is_foreign(self):
        self.bus = Bus(echo=True)
        self.addCleanup(self.bus.stop)
        self.bus.join()
        self.bus.send(POLL07)  # our reply and its echo
        self.bus.send(FOREIGN_REPLY, 0.004)  # the same bytes again: another device
        self.assertTrue(self.bus.co._foreign_07)

    def test_foreign_07_stops_answering_and_blocks_writing(self):
        self.bus.join()
        self.bus.send(FOREIGN_REPLY)  # a reply from 07 that we did not send
        self.assertTrue(self.bus.co._foreign_07)
        self.assertEqual(self.bus.send(POLL07), [])
        with self.assertRaisesRegex(HomeAssistantError, "Another device answers at 07"):
            asyncio.run(self.bus.co.async_write_xor(0x00, 9, b"\x02"))
        self.assertTrue(self.bus.co.protocol_diagnostics()["foreign_07"])


class WriteTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bus = Bus()
        self.addCleanup(self.bus.stop)

    async def write(self, record, byte, data, master):
        task = asyncio.create_task(self.bus.co.async_write_xor(record, byte, data))
        await asyncio.sleep(0.01)
        await master()
        await task

    async def test_mode_write_confirmed_by_the_panel_copy(self):
        self.bus.join()

        async def master():
            request = self.bus.send(POLL07)
            self.assertEqual(request, [build(0x01, 0x02, b"\xb7\x01\x00")])
            data = self.bus.send(build(0x07, 0x03, b"\x60\x10"), 0.005)
            self.assertEqual(data, [build(0x01, 0x04, b"\x08\x02")])
            record = bytearray(16)
            record[8] = 0x02
            self.bus.send(build(0x02, 0x04, b"\x00" + bytes(record)), 0.05)

        await self.write(0x00, 9, b"\x02", master)
        self.assertEqual(self.bus.co._responder.job.state, "sent")

    async def test_refused_writes_send_nothing(self):
        self.bus.join()
        for args, message in (
            ((0x20, 5, b"\x01"), "not supported"),
            ((0x20, 4, b"\x02"), "not allowed"),  # only the reset bit
            ((0x30, 1, bytes((16,))), "not allowed"),  # below 17 %
            ((0x30, 10, bytes((7,))), "not allowed"),  # boost minutes off the 5-minute grid
            ((0x00, 9, b"\x07"), "not allowed"),
            ((0x00, 9, b"\x01\x02"), "not allowed"),
            ((0xA0, 1, b"\x00"), "not supported"),  # unticking: only the full record, see leave
        ):
            with self.assertRaisesRegex(HomeAssistantError, message):
                await self.bus.co.async_write_xor(*args)
        self.assertIsNone(self.bus.co._responder.job)

    async def test_realcom_refuses_writes_containing_fa(self):
        self.bus.join()
        self.bus.co._transport = type("T", (), {"realcom": True})()
        with self.assertRaisesRegex(HomeAssistantError, "FA"):
            await self.bus.co.async_write_xor(0x40, 1, b"\xfa")  # 25.0 degC: data byte FA
        self.assertIsNone(self.bus.co._responder.job)

    async def test_not_joined_means_ewt_not_ticked(self):
        with self.assertRaisesRegex(HomeAssistantError, "tick EWT-Klappe"):
            await self.bus.co.async_write_xor(0x00, 9, b"\x02")

    async def test_not_enabled(self):
        co = coordinator()
        co._config = {"hardware_profile": "xor", "xor_panel": "tft"}
        with self.assertRaisesRegex(HomeAssistantError, "not enabled"):
            await co.async_write_xor(0x00, 9, b"\x02")

    async def test_no_grant_in_time_fails_with_the_reason(self):
        self.bus.join()

        async def master():
            self.bus.send(POLL07)
            for _ in range(70):  # polled again and again, never granted (another client first)
                self.bus.send(POLL07)
                await asyncio.sleep(0)

        with self.assertRaisesRegex(HomeAssistantError, "no grant after"):
            await self.write(0x00, 9, b"\x02", master)

    async def test_sent_but_not_passed_on_is_an_error(self):
        self.bus.join()

        async def master():
            self.bus.send(POLL07)
            self.bus.send(build(0x07, 0x03, b"\x60\x10"), 0.005)
            self.bus.send(build(0x02, 0x04, b"\x00" + bytes(16)), 0.05)  # byte 9 still 00

        with patch("custom_components.novus300bus.coordinator.asyncio.sleep", fast_sleep):
            with self.assertRaisesRegex(HomeAssistantError, "did not pass it on"):
                await self.write(0x00, 9, b"\x02", master)


# Record a0 with EWT-Klappe ticked, as on the unit (16.12.2026).
RECORD_A0 = bytes.fromhex("02 32 00 dc 00 05") + bytes(10)


def clock_frame(fault=0):
    return build(0x00, 0x00, bytes((fault, 0x00, 0x20, 0x23, 0x00, 0x14, 0x12, 0x26, 0x01, 0x01)))


class UntickTest(unittest.IsolatedAsyncioTestCase):
    """Unregistering 07 (untick EWT-Klappe) is its own action, not part of switching off."""
    def setUp(self):
        self.bus = Bus()
        self.addCleanup(self.bus.stop)

    async def test_untick_writes_the_full_record_a0_as_tested(self):
        self.bus.join()
        self.bus.send(build(0x07, 0x04, b"\x00" + RECORD_A0))  # dump page 00 = record a0

        async def master():
            self.assertEqual(self.bus.send(POLL07), [build(0x01, 0x02, b"\x87\x01\x00")])
            data = self.bus.send(build(0x07, 0x03, b"\x00\x10"), 0.005)
            # 16.12.2026, 1524 s: data 01 11 04 a0 00 32 00 dc 00 05 00 ...
            self.assertEqual(data[0].hex(" ")[:29], "01 11 04 a0 00 32 00 dc 00 05")
            self.bus.send(build(0x02, 0x04, b"\xa0\x00" + RECORD_A0[1:]), 0.05)  # copy to the panel

        task = asyncio.create_task(self.bus.co.async_untick_ewt())
        await asyncio.sleep(0.01)
        await master()
        await task

    async def test_untick_needs_record_a0(self):
        self.bus.join()
        before = len(self.bus.port.writes)
        with self.assertRaisesRegex(HomeAssistantError, "untick EWT-Klappe at the panel"):
            await self.bus.co.async_untick_ewt()
        self.assertEqual(len(self.bus.port.writes), before)  # no write queued

    async def test_untick_needs_07_to_be_answered(self):
        with self.assertRaisesRegex(HomeAssistantError, "nothing to unregister"):
            await self.bus.co.async_untick_ewt()
        self.assertEqual(self.bus.port.writes, [])

    async def test_button_presses_untick(self):
        from custom_components.novus300bus.button import NovusEwtUntickButton

        co = Mock(async_untick_ewt=AsyncMock())
        await NovusEwtUntickButton(co).async_press()
        co.async_untick_ewt.assert_awaited_once()


class EnableCheckTest(unittest.TestCase):
    def test_problems_before_enabling(self):
        bus = Bus(write=False)
        self.addCleanup(bus.stop)
        co = bus.co
        self.assertIn("No data from the bus", " ".join(co.xor_write_problems(False)))
        bus.send(clock_frame(0x61))
        self.assertIn("fault 097", " ".join(co.xor_write_problems(False)))
        bus.send(clock_frame(0))
        self.assertIn("Not yet clear who answers at 07", " ".join(co.xor_write_problems(False)))
        bus.send(clock_frame(0), 31)  # 30 s watched, 07 not polled (EWT-Klappe not ticked yet)
        self.assertEqual(co.xor_write_problems(False), [])
        self.assertEqual(co.xor_write_status(True), "Bereit zum Einschalten.")
        bus.send(FOREIGN_REPLY)
        self.assertIn("Another device answers at 07", " ".join(co.xor_write_problems(False)))
        co._transport = SimpleNamespace(realcom=True)
        self.assertIn("REAL_COM", " ".join(co.xor_write_problems(False)))

    def polled(self, gaps, seconds=32):
        """A bus where the master polls 07 with this repeating pattern of gaps, HA silent."""
        bus = Bus(write=False)
        self.addCleanup(bus.stop)
        bus.send(clock_frame(0))
        elapsed, i = 0.0, 0
        while elapsed < seconds:
            gap = gaps[i % len(gaps)]
            bus.send(POLL07, gap)
            elapsed, i = elapsed + gap, i + 1
        return bus.co

    def test_another_responder_without_probes_blocks_unless_forced(self):
        co = self.polled([0.135])  # every poll answered at once: another HA, the GUI tool
        self.assertIn("without the keep-alive's check", " ".join(co.xor_write_problems(False)))
        self.assertEqual(co.xor_write_problems(False, force=True), [])
        co._foreign_07 = True  # replies seen on the bus are never forced away
        self.assertIn("Another device answers", " ".join(co.xor_write_problems(False, force=True)))

    def test_keep_alive_is_recognized_by_its_probe(self):
        co = self.polled([0.135] * 40 + [1.03])  # one skipped poll about every 6 s
        self.assertEqual(co.xor_write_problems(False), [])
        self.assertIn("The keep-alive answers at 07", co.xor_write_status(False))

    def test_unanswered_07_is_no_obstacle(self):
        co = self.polled([1.03])  # nobody answers: the master repeats every 1.03 s
        self.assertEqual(co._answers_07(), "unanswered")
        self.assertEqual(co.xor_write_problems(False), [])

    def test_status_while_enabled(self):
        bus = Bus()
        self.addCleanup(bus.stop)
        self.assertIn("waiting for EWT-Klappe", bus.co.xor_write_status(False))
        bus.join()
        self.assertIn("Active", bus.co.xor_write_status(False))


class OptionsFlowTest(unittest.IsolatedAsyncioTestCase):
    def flow(self, panel="tft", enabled=False):
        co = coordinator()
        co._config = {"hardware_profile": "xor", "xor_panel": panel}
        co.xor_write_problems = Mock(return_value=[])
        co.xor_write_status = Mock(return_value="Ready to enable.")
        co.async_untick_ewt = AsyncMock()
        entry = SimpleNamespace(
            options={"hardware_profile": "xor", **({"xor_write": True} if enabled else {})},
            data={"xor_panel": panel}, runtime_data=co,
        )
        flow = NovusOptionsFlow(entry)
        flow.hass = SimpleNamespace(config=SimpleNamespace(language="en"))
        flow.async_show_form = Mock(side_effect=lambda **kwargs: kwargs)
        flow.async_show_menu = Mock(side_effect=lambda **kwargs: kwargs)
        flow._save = Mock(return_value={"type": "create_entry"})
        return flow, co

    async def test_menu_offers_writing_only_with_the_tft_panel(self):
        flow, _ = self.flow()
        self.assertIn("xor_write", (await flow.async_step_init())["menu_options"])
        flow, _ = self.flow(panel="led")
        self.assertNotIn("xor_write", (await flow.async_step_init())["menu_options"])

    async def test_form_shows_the_status(self):
        flow, _ = self.flow()
        form = await flow.async_step_xor_write()
        self.assertEqual(form["description_placeholders"], {"status": "Ready to enable."})

    async def test_enable_after_the_check(self):
        flow, co = self.flow()
        await flow.async_step_xor_write({"xor_write": True})
        flow._save.assert_called_once_with({"xor_write": True})

    async def test_enable_refused_with_the_reasons(self):
        flow, co = self.flow()
        co.xor_write_problems.return_value = ["The unit shows fault 097: clear it first."]
        form = await flow.async_step_xor_write({"xor_write": True})
        self.assertEqual(form["errors"], {"base": "xor_write_blocked"})
        self.assertIn("fault 097", form["description_placeholders"]["status"])
        flow._save.assert_not_called()

    async def test_enable_anyway_is_passed_on_and_not_stored(self):
        flow, co = self.flow()
        fields = [str(k) for k in (await flow.async_step_xor_write())["data_schema"].schema]
        self.assertEqual(fields, ["xor_write", "xor_write_force"])
        await flow.async_step_xor_write({"xor_write": True, "xor_write_force": True})
        co.xor_write_problems.assert_called_with(False, force=True)
        flow._save.assert_called_once_with({"xor_write": True})
        flow, _ = self.flow(enabled=True)  # only offered while enabling
        fields = [str(k) for k in (await flow.async_step_xor_write())["data_schema"].schema]
        self.assertEqual(fields, ["xor_write"])

    async def test_disable_just_returns_to_read_only(self):
        flow, co = self.flow(enabled=True)
        await flow.async_step_xor_write({"xor_write": False})
        co.async_untick_ewt.assert_not_awaited()
        flow._save.assert_called_once_with({"xor_write": False})


class EntityWriteTest(unittest.IsolatedAsyncioTestCase):
    """Mode select, power switch and boost button on XOR with write access."""

    def setUp(self):
        self.bus = Bus()
        self.addCleanup(self.bus.stop)
        self.bus.join()

    async def run_write(self, call, value, after):
        """Run a coordinator call; play the master: request, grant, panel copy, then `after`."""
        task = asyncio.create_task(call)
        await asyncio.sleep(0.01)
        self.assertEqual(self.bus.send(POLL07)[0][3], 0xB7)
        data = self.bus.send(build(0x07, 0x03, b"\x60\x10"), 0.005)
        self.assertEqual(data, [build(0x01, 0x04, bytes((0x08, value)))])
        record = bytearray(16)
        record[8] = value
        self.bus.send(build(0x02, 0x04, b"\x00" + bytes(record)), 0.05)
        await asyncio.sleep(0.06)
        after()
        await task

    async def test_mode_select_writes_record_00_byte_9(self):
        co = self.bus.co
        for mode, value in (("level_2", 2), ("boost", 4), ("away", 5), ("automatic", 6)):
            with self.subTest(mode=mode):
                await self.run_write(
                    co.async_set_ventilation_mode(mode), value,
                    lambda m=mode: co._values.update(ventilation_mode=m),
                )
        await co.async_restore_settings()  # the select calls it; nothing to restore on XOR

    async def test_power_off_is_standby(self):
        co = self.bus.co
        co._values["run_state"] = "running"
        await self.run_write(
            co.async_set_power(False), 8, lambda: co._values.update(run_state="stopped")
        )

    async def test_power_on_only_confirms_a_running_unit(self):
        co = self.bus.co
        co._values["run_state"] = "running"
        await co.async_set_power(True)
        co._values["run_state"] = "stopped"
        with self.assertRaisesRegex(HomeAssistantError, "Switch it on at the panel"):
            await co.async_set_power(True)
        self.assertEqual(self.bus.port.writes[-1], POLL_REPLY)  # nothing but poll replies

    async def test_unconfirmed_mode_is_an_error(self):
        co = self.bus.co
        with patch("custom_components.novus300bus.coordinator.asyncio.sleep", fast_sleep):
            with self.assertRaisesRegex(HomeAssistantError, "did not report it"):
                await self.run_write(co.async_set_ventilation_mode("level_3"), 3, lambda: None)

    async def test_without_write_access_the_error_points_to_the_option(self):
        co = coordinator()
        co._config = {"hardware_profile": "xor", "xor_panel": "tft"}
        with self.assertRaisesRegex(HomeAssistantError, "enable write access"):
            await co.async_set_ventilation_mode("level_2")
        co._config["xor_panel"] = "led"
        with self.assertRaisesRegex(HomeAssistantError, "read-only"):
            await co.async_set_power(False)

    async def test_boost_button_only_with_write_access(self):
        from custom_components.novus300bus.button import async_setup_entry as setup_buttons

        for write, names in ((True, ["NovusPassiveRecordingButton", "NovusBoostButton", "NovusFilterResetButton",
                                     "NovusEwtUntickButton"]),
                             (False, ["NovusPassiveRecordingButton"])):
            co = coordinator()
            co._config = {"hardware_profile": "xor", "xor_panel": "tft", "xor_write": write}
            entry = SimpleNamespace(data={}, options={}, runtime_data=co)
            added = []
            await setup_buttons(Mock(), entry, added.extend)
            self.assertEqual([type(b).__name__ for b in added], names)


class SettingsWriteTest(unittest.IsolatedAsyncioTestCase):
    """Record 30 settings, filter reset and clock through 07 (live tests 17.12.2026)."""

    def setUp(self):
        self.bus = Bus()
        self.addCleanup(self.bus.stop)
        self.bus.join()
        self.bus.send(clock_frame())  # mode 01, run 01

    def grant(self, flag, page, data_frame, panel_page, record):
        """Play the master: poll -> our request, grant -> our data, then the panel copy."""
        self.assertEqual(self.bus.send(POLL07)[0][3], flag)
        self.assertEqual(self.bus.send(build(0x07, 0x03, bytes((page, 0x10))), 0.005), [data_frame])
        self.bus.send(build(0x02, 0x04, bytes((panel_page,)) + record), 0.05)

    async def drive(self, call, *steps):
        task = asyncio.create_task(call)
        for step in steps:
            await asyncio.sleep(0.01)
            step()
            await asyncio.sleep(0.06)
        await task

    async def test_settings_write_changed_record_30_bytes_only(self):
        co = self.bus.co
        co._values.update(fan_level_1_percentage=54, fan_level_2_percentage=55,
                          fan_level_3_percentage=74, boost_duration_minutes=45)
        record = bytearray.fromhex("36 37 4a 08 00 0e 00 0e 00 2d 2d 5a 02 64 01 00")

        def level_1():
            record[0] = 55  # 17.12.2026: 01 02 04 30 37, request cf, grant 90 10
            self.grant(0xCF, 0x90, build(0x01, 0x04, b"\x30\x37"), 0x30, bytes(record))

        def boost():
            record[9] = 50
            self.grant(0xCF, 0x90, build(0x01, 0x04, b"\x39\x32"), 0x30, bytes(record))

        await self.drive(co.async_write_settings({
            "fan_level_1_percentage": 55, "fan_level_2_percentage": 55,  # unchanged: not written
            "boost_duration_minutes": 50,
        }), level_1, boost)
        self.assertEqual((co._values["fan_level_1_percentage"], co._values["boost_duration_minutes"]), (55, 50))
        self.assertEqual(self.bus.co._responder.stats["writes"], 2)

    async def test_settings_refuse_what_the_xor_bus_cannot_write(self):
        before = len(self.bus.port.writes)
        with self.assertRaisesRegex(HomeAssistantError, "Not writable on the XOR bus"):
            await self.bus.co.async_write_settings({"fan_stage_1_percentage": 20})
        with self.assertRaisesRegex(HomeAssistantError, "not allowed"):
            await self.bus.co.async_write_settings({"fan_level_1_percentage": 10})
        with self.assertRaisesRegex(HomeAssistantError, "not allowed"):
            await self.bus.co.async_write_settings({"fan_level_1_imbalance": 51})
        with self.assertRaisesRegex(HomeAssistantError, "whole number"):
            await self.bus.co.async_write_settings({"fan_level_1_imbalance": 2.5})
        self.assertIsNone(self.bus.co._responder.job)
        self.assertEqual(len(self.bus.port.writes), before)

    async def test_imbalance_goes_as_one_two_byte_write_per_level(self):
        co = self.bus.co
        co._values.update(fan_level_1_percentage=54, fan_level_1_imbalance=8.0,
                          fan_level_2_imbalance=14.0)
        record = bytearray.fromhex("36 37 4a 08 00 0e 00 0e 00 2d 2d 5a 02 64 01 00")

        def level_1():
            record[0] = 55
            self.grant(0xCF, 0x90, build(0x01, 0x04, b"\x30\x37"), 0x30, bytes(record))

        def imbalance_2():  # +14 -> -3 % in one frame: 01 03 04 35 fd ff
            record[5:7] = b"\xfd\xff"
            self.grant(0xCF, 0x90, build(0x01, 0x04, b"\x35\xfd\xff"), 0x30, bytes(record))

        await self.drive(co.async_write_settings({
            "fan_level_1_percentage": 55,
            "fan_level_1_imbalance": 8.0,  # unchanged: not written
            "fan_level_2_imbalance": -3.0,
            "fan_level_3_imbalance": None,  # unknown and not entered: not written
        }), level_1, imbalance_2)
        self.assertEqual(co._responder.stats["writes"], 2)
        self.assertEqual((co._values["fan_level_1_percentage"], co._values["fan_level_2_imbalance"]),
                         (55, -3.0))

    def test_imbalance_whitelist(self):
        from custom_components.novus300bus.xor_responder import check_write
        self.assertIn("imbalance", check_write(0x30, 6, b"\xce\xff"))  # -50
        for byte, data in ((6, b"\xcd\xff"), (6, b"\x33\x00"), (6, b"\x03"), (5, b"\x03\x00")):
            with self.assertRaises(ValueError):
                check_write(0x30, byte, data)

    async def test_filter_reset_is_confirmed_by_the_cleared_counter(self):
        # 17.12.2026: data 01 02 04 23 01; the panel copy has byte 4 = 00 again, days 5a, counter 0
        after = bytes.fromhex("01 01 5a 00 7f 00 00 01 00 00 00 00 01 01 00 00")
        await self.drive(self.bus.co.async_reset_filter(), lambda: self.grant(
            0xC7, 0x80, build(0x01, 0x04, b"\x23\x01"), 0x20, after))

    async def test_clock_record_is_built_at_the_grant(self):
        from datetime import datetime

        moments = iter([datetime(2026, 12, 17, 19, 7, 0), datetime(2026, 12, 17, 19, 7, 40)])
        sent = bytes.fromhex("01 28 07 13 03 11 0c 1a 01 01 00 00 00 00 00 00")  # test D
        with patch("custom_components.novus300bus.coordinator.dt_util.now", lambda: next(moments)):
            await self.drive(self.bus.co.async_sync_clock(), lambda: self.grant(
                0xB7, 0x60, build(0x01, 0x04, b"\x00" + sent), 0x00, sent))

    async def test_clock_needs_a_clock_frame(self):
        bus = Bus()
        self.addCleanup(bus.stop)
        bus.join()
        with self.assertRaisesRegex(HomeAssistantError, "no clock frame"):
            await bus.co.async_sync_clock()

    async def test_without_write_access_these_stay_read_only(self):
        co = coordinator()
        co._config = {"hardware_profile": "xor", "xor_panel": "tft"}
        for call in (co.async_reset_filter(), co.async_sync_clock(),
                     co.async_write_settings({"fan_level_1_percentage": 55})):
            with self.assertRaisesRegex(HomeAssistantError, "enable write access"):
                await call


class RestoreTest(unittest.IsolatedAsyncioTestCase):
    async def test_xor_does_not_restore_a_stored_imbalance(self):
        stored = {"fan_level_1_imbalance": 0.5, "operating_time": 100.0}
        for profile, expected in (("xor", None), ("crc16", 0.5)):
            co = coordinator()
            co._config = {"hardware_profile": profile}
            co._counter_store.async_load = AsyncMock(return_value=dict(stored))
            co.async_set_updated_data = Mock()
            await co._async_restore_counters()
            self.assertEqual(co._values.get("fan_level_1_imbalance"), expected, profile)
            self.assertEqual(co._values["operating_time"], 100.0)


class XorSettingsFlowTest(unittest.IsolatedAsyncioTestCase):
    def flow(self, write=True):
        co = coordinator()
        co._config = {"hardware_profile": "xor", "xor_panel": "tft", "xor_write": write}
        co._values.update(fan_level_1_percentage=54, fan_level_2_percentage=55,
                          fan_level_3_percentage=74, boost_duration_minutes=45,
                          away_duration_minutes=45)
        co.async_write_settings = AsyncMock()
        entry = SimpleNamespace(options={"hardware_profile": "xor"}, data={"xor_panel": "tft"},
                                runtime_data=co)
        flow = NovusOptionsFlow(entry)
        flow.hass = SimpleNamespace(config=SimpleNamespace(language="en"))
        flow.async_show_form = Mock(side_effect=lambda **kwargs: kwargs)
        flow._save = Mock(return_value={"type": "create_entry"})
        return flow, co

    @staticmethod
    def form_input(l1=54, l2=55, l3=74, boost="45", away="45"):
        return {"hardware_profile": "xor", "daily_time_sync": True,
                "fan_level_1": {"fan_level_1_percentage": l1},
                "fan_level_2": {"fan_level_2_percentage": l2},
                "fan_level_3": {"fan_level_3_percentage": l3},
                "boost_duration_minutes": boost, "away_duration_minutes": away}

    async def test_form_shows_the_settings_only_with_write_access(self):
        flow, _ = self.flow()
        fields = [str(k) for k in (await flow.async_step_general())["data_schema"].schema]
        self.assertEqual(fields, ["hardware_profile", "daily_time_sync", "fan_level_1",
                                  "fan_level_2", "fan_level_3", "boost_duration_minutes",
                                  "away_duration_minutes"])
        flow, _ = self.flow(write=False)
        fields = [str(k) for k in (await flow.async_step_general())["data_schema"].schema]
        self.assertEqual(fields, ["hardware_profile"])

    async def test_save_writes_the_settings(self):
        flow, co = self.flow()
        await flow.async_step_general(self.form_input(l1=50, boost="50"))
        co.async_write_settings.assert_awaited_once_with({
            "fan_level_1_percentage": 50, "fan_level_2_percentage": 55,
            "fan_level_3_percentage": 74, "boost_duration_minutes": 50,
            "away_duration_minutes": 45})
        saved = flow._save.call_args.args[0]
        self.assertEqual((saved["fan_level_1_percentage"], saved["daily_time_sync"]), (50, True))

    async def test_imbalance_fields_show_the_unit_value(self):
        flow, co = self.flow()
        co._values["fan_level_2_imbalance"] = 14.0
        schema = (await flow.async_step_general())["data_schema"].schema
        sections = {str(k): v for k, v in schema.items()}
        level_2 = {str(k): k for k in sections["fan_level_2"].schema.schema}
        self.assertEqual(level_2["fan_level_2_imbalance"].default(), 14)
        level_1 = {str(k): k for k in sections["fan_level_1"].schema.schema}
        self.assertFalse(callable(level_1["fan_level_1_imbalance"].default))  # unknown: blank

    async def test_save_writes_entered_imbalance_only(self):
        flow, co = self.flow()
        form = self.form_input()
        form["fan_level_2"]["fan_level_2_imbalance"] = -3
        await flow.async_step_general(form)
        written = co.async_write_settings.await_args.args[0]
        self.assertEqual(written["fan_level_2_imbalance"], -3.0)
        self.assertNotIn("fan_level_1_imbalance", written)

    async def test_imbalance_must_be_whole_percent(self):
        flow, co = self.flow()
        for bad in (2.5, 51):
            form = self.form_input()
            form["fan_level_1"]["fan_level_1_imbalance"] = bad
            result = await flow.async_step_general(form)
            self.assertEqual(result["errors"], {"base": "invalid_xor_imbalance"})
        co.async_write_settings.assert_not_awaited()

    async def test_levels_must_rise(self):
        flow, co = self.flow()
        form = await flow.async_step_general(self.form_input(l1=55))  # = level 2
        self.assertEqual(form["errors"], {"base": "levels_order"})
        co.async_write_settings.assert_not_awaited()

    async def test_write_failure_keeps_the_form(self):
        flow, co = self.flow()
        co.async_write_settings.side_effect = HomeAssistantError("no grant after 40 requests")
        form = await flow.async_step_general(self.form_input(l1=50))
        self.assertEqual(form["errors"], {"base": "write_failed"})
        flow._save.assert_not_called()


_real_sleep = asyncio.sleep


async def fast_sleep(_):
    await _real_sleep(0)


class StopTest(unittest.IsolatedAsyncioTestCase):
    async def test_stop_warns_about_fault_97_while_joined(self):
        bus = Bus()
        self.addCleanup(bus.stop)
        bus.join()
        co = bus.co
        co._cancel_time_sync = None
        co._thread = None
        co.async_sync_clock = _noop
        co._counter_store.async_save = _noop
        with self.assertLogs("custom_components.novus300bus", "WARNING") as logs:
            await co.async_stop()
        self.assertIn("fault 097", logs.output[0])


async def _noop(*_):
    return None


if __name__ == "__main__":
    unittest.main()
