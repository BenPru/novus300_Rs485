"""Coordinator wiring of the 07 responder: reader-thread replies, echo, foreign 07, write API."""

import asyncio
import unittest
from unittest.mock import patch

from homeassistant.exceptions import HomeAssistantError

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
            ((0x20, 4, b"\x01"), "not supported"),
            ((0x00, 9, b"\x07"), "not allowed"),
            ((0x00, 9, b"\x01\x02"), "not allowed"),
            ((0xA0, 1, b"\x02"), "not allowed"),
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
