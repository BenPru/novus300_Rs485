"""Offline tests for alternative framing and strictly passive recordings."""

from functools import reduce
from operator import xor
import unittest
from unittest.mock import patch

from homeassistant.exceptions import HomeAssistantError

from custom_components.novus300bus.capture import PassiveRecording
from custom_components.novus300bus.protocol import NovusFrameParser
from custom_components.novus300bus.xor_protocol import NovusXorParser
from custom_components.novus300bus.xor_writer import NovusXorWriter, WRITE_GRANT, WRITE_REQUEST

HEARTBEAT = bytes.fromhex("020001fd")
PAGE = bytes.fromhex("0411041011325009000f0011000f0f5a02640100a6")
CLOCK = bytes.fromhex("000a0000315920002311260301aa")


def frame(address, kind, payload):
    data = bytes((address, len(payload), kind)) + payload
    return data + bytes((reduce(xor, data, 0xFE),))


class XorProtocolTest(unittest.TestCase):
    def test_recorded_stage_changes_ignore_request_echoes_and_bad_checksums(self):
        stage_2 = bytes.fromhex("04110400030157007f00000300c505000201010004")
        stage_1 = bytes.fromhex("04110400030157007f00000300c505000101010007")
        request = bytes.fromhex("01110420030157007f00000300c505000201010021")
        bad = stage_2[:-1] + bytes((stage_2[-1] ^ 1,))
        stream = stage_1 + request + bad + stage_2 + stage_1
        for size in (1, 7, len(stream)):
            with self.subTest(size=size):
                parser = NovusXorParser()
                stages = [
                    reading["xor_fan_stage"]
                    for offset in range(0, len(stream), size)
                    for reading in parser.feed(stream[offset:offset + size])
                    if "xor_fan_stage" in reading
                ]
                self.assertEqual(stages, [1, 2, 1])

    def test_all_seven_stages_and_unmapped_values_replace_previous_stage(self):
        parser = NovusXorParser()
        for stage in (1, 2, 3, 4, 5, 6, 7, 0, 8, 255, 1):
            payload = bytearray(17)
            payload[13] = stage
            readings = parser.feed(frame(4, 4, payload))
            self.assertEqual(readings[-1]["xor_fan_stage_raw"], stage)
            self.assertEqual(
                readings[-1]["xor_fan_stage"],
                stage if 1 <= stage <= 7 else "unknown",
            )
        diagnostics = parser.diagnostics()["fan_stage_interpretation"]
        self.assertEqual(diagnostics["capture_confirmed"], [1, 2, 3, 7])
        self.assertEqual(diagnostics["inferred"], [4, 5, 6])
        self.assertFalse(any(
            "xor_fan_stage" in reading
            for reading in parser.feed(frame(4, 4, b"\x10" + bytes(16)))
        ))

    def test_recorded_modes_ignore_requests_and_bad_checksums(self):
        normal = bytes.fromhex("04110400030155007f0000030072090001010100be")
        boost = bytes.fromhex("04110400030155007f0000030072090007040100bd")
        extract = bytes.fromhex("04110400030155007f0000030072090001020100bd")
        supply = bytes.fromhex("04110400030155007f0000030072090001030100bc")
        request = bytes.fromhex("01110420030155007f000003007209000704010098")
        bad = boost[:-1] + bytes((boost[-1] ^ 1,))
        stream = normal + request + bad + boost + normal + extract + normal + supply + normal
        for size in (1, 7, len(stream)):
            with self.subTest(size=size):
                parser = NovusXorParser()
                modes = [
                    reading["xor_operating_mode"]
                    for offset in range(0, len(stream), size)
                    for reading in parser.feed(stream[offset:offset + size])
                    if "xor_operating_mode" in reading
                ]
                self.assertEqual(modes, [
                    "supply_extract", "boost", "supply_extract", "extract_only",
                    "supply_extract", "supply_only", "supply_extract",
                ])

    def test_unknown_modes_replace_prior_mode_and_stage_seven_is_not_boost(self):
        parser = NovusXorParser()
        payload = bytearray(17)
        payload[13] = 7
        for mode in (4, 0, 5, 255, 1):
            payload[14] = mode
            reading = parser.feed(frame(4, 4, payload))[-1]
            self.assertEqual(reading["xor_fan_stage"], 7)
            self.assertEqual(reading["xor_operating_mode_raw"], mode)
            self.assertEqual(reading["xor_operating_mode"], {
                1: "supply_extract", 4: "boost",
            }.get(mode, "unknown"))
        for address, page in ((1, 0x20), (2, 0x20), (4, 0x40)):
            payload[0] = page
            self.assertFalse(any(
                "xor_operating_mode" in reading
                for reading in parser.feed(frame(address, 4, payload))
            ))

    def test_public_frames_survive_every_chunk_boundary_and_deduplicate(self):
        stream = HEARTBEAT + CLOCK + PAGE + PAGE
        for size in (1, 2, 3, 7, len(stream)):
            with self.subTest(size=size):
                parser = NovusXorParser()
                readings = []
                for offset in range(0, len(stream), size):
                    readings.extend(parser.feed(stream[offset : offset + size]))
                values = {key: value for reading in readings for key, value in reading.items()}
                self.assertEqual(values["xor_clock"], "2026-11-23T20:59:31")
                self.assertEqual(values["xor_last_page"], "04:10")
                self.assertEqual(values["xor_last_page_data"], PAGE[4:-1].hex())
                self.assertEqual(parser.diagnostics()["valid_frames"], 4)
                self.assertEqual(parser.diagnostics()["discarded_bytes"], 0)
                self.assertEqual(len([v for v in readings if "xor_last_page" in v]), 1)
                self.assertNotIn("outdoor_air_temperature", values)
                self.assertEqual(NovusFrameParser(dynamic_bus_addresses=True).feed(stream), [])

    def test_checksum_noise_false_header_and_incomplete_tail_are_bounded(self):
        parser = NovusXorParser()
        bad = PAGE[:-1] + bytes((PAGE[-1] ^ 1,))
        parser.feed(b"\xff\xff\xff" + bad + HEARTBEAT + CLOCK + PAGE[:8])
        diagnostics = parser.diagnostics()
        self.assertEqual(diagnostics["valid_frames"], 2)
        self.assertGreaterEqual(diagnostics["checksum_errors"], 1)
        self.assertEqual(diagnostics["buffered_bytes"], 8)
        parser.feed(PAGE[8:])
        self.assertEqual(parser.diagnostics()["valid_frames"], 3)
        parser.feed(b"\xff" * 10000)
        self.assertLessEqual(parser.diagnostics()["buffered_bytes"], 20)
        parser.feed(b"\x04\x11\x04" + HEARTBEAT + b"\xff" * 21)
        self.assertEqual(parser.diagnostics()["valid_frames"], 4)

    def test_partial_payload_may_contain_a_complete_short_frame(self):
        parser = NovusXorParser()
        packet = frame(4, 4, b"\x10" + HEARTBEAT + bytes(12))
        parser.feed(packet[:10])
        self.assertEqual(parser.diagnostics()["valid_frames"], 0)
        parser.feed(packet[10:])
        self.assertEqual(parser.diagnostics()["valid_frames"], 1)
        self.assertEqual(parser.diagnostics()["pages"]["04:10"], packet[4:-1].hex())

    def test_invalid_clock_is_not_published_and_raw_pages_stay_bounded(self):
        for payload in (
            bytes.fromhex("0031592000231a260301"),
            bytes.fromhex("00315920003102260301"),
        ):
            readings = NovusXorParser().feed(frame(0, 0, payload))
            self.assertFalse(any("xor_clock" in reading for reading in readings))
        parser = NovusXorParser()
        for page in range(100):
            parser.feed(frame(4, 4, bytes((page,)) + bytes(16)))
        self.assertEqual(len(parser.diagnostics()["pages"]), 64)
        self.assertNotIn("04:00", parser.diagnostics()["pages"])

    def test_heartbeat_only_stream_updates_count_at_most_once_per_second(self):
        parser = NovusXorParser()
        with patch("custom_components.novus300bus.xor_protocol.monotonic", return_value=0):
            self.assertEqual(len(parser.feed(HEARTBEAT * 100)), 1)
        with patch("custom_components.novus300bus.xor_protocol.monotonic", return_value=1):
            self.assertEqual(parser.feed(HEARTBEAT), [{"xor_frames_received": 101}])


class XorWriteTest(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.now = 10.0
        self.clock = patch(
            "custom_components.novus300bus.xor_writer.monotonic",
            side_effect=lambda: self.now,
        )
        self.clock.start()
        self.addCleanup(self.clock.stop)
        self.writer = NovusXorWriter(self.sent.append)
        self.parser = NovusXorParser()
        self.normal = bytes.fromhex("04110400030155007f0000030072090001010100be")
        self.receive(self.normal)

    def receive(self, data, size=1, received_at=None):
        self.now += 0.1
        timestamp = self.now if received_at is None else received_at
        for i in range(0, len(data), size):
            self.parser.feed(
                data[i:i + size], lambda f: self.writer.receive(f, timestamp)
            )

    def feedback(self, stage, mode):
        block = bytearray(self.normal[3:-1])
        block[13], block[14] = stage, mode
        return frame(4, 4, block)

    def test_fragmented_handshake_preserves_opaque_bytes_and_requires_feedback(self):
        command = self.writer.begin(stage=2)
        self.assertEqual(self.sent, [WRITE_REQUEST])
        bad = WRITE_GRANT[:-1] + bytes((WRITE_GRANT[-1] ^ 1,))
        self.receive(bad)
        self.assertEqual(len(self.sent), 1)
        self.receive(WRITE_GRANT)
        expected = bytes.fromhex("01110420030155007f000003007209000201010098")
        self.assertEqual(self.sent[-1], expected)
        self.assertFalse(command.done.is_set())
        self.receive(expected)  # A request echo is not controller feedback.
        self.assertTrue(command.done.is_set())
        self.assertIn("echo", command.error)
        command = self.writer.begin(stage=2)
        self.receive(WRITE_GRANT)
        self.receive(self.feedback(2, 1))
        self.assertTrue(command.done.is_set())
        self.assertIsNone(command.error)
        self.assertEqual(len(self.sent), 4)

    def test_all_stages_modes_and_boost_restore_only_change_control_bytes(self):
        for stage in range(1, 8):
            command = self.writer.begin(stage=stage)
            self.receive(WRITE_GRANT)
            block = self.sent[-1][4:-1]
            self.assertEqual(block[:12], self.normal[4:16])
            self.assertEqual(block[14:], self.normal[18:-1])
            self.assertEqual(block[12:14], bytes((stage, 1)))
            self.receive(self.feedback(stage, 1))
            self.assertIsNone(command.error)
        self.receive(self.feedback(2, 1))
        for mode, raw, stage in (
            ("extract_only", 2, 2), ("supply_only", 3, 2),
            ("boost", 4, 7), ("supply_extract", 1, 2),
        ):
            command = self.writer.begin(mode=mode)
            self.receive(WRITE_GRANT)
            self.assertEqual(self.sent[-1][16:18], bytes((stage, raw)))
            self.receive(self.feedback(stage, raw))
            self.assertIsNone(command.error)

    def test_stale_unknown_or_disconnected_blocks_and_unknown_boost_restore(self):
        for stage, mode in ((0, 1), (1, 255)):
            self.receive(self.feedback(stage, mode))
            with self.assertRaisesRegex(HomeAssistantError, "Unknown"):
                self.writer.begin(stage=2)
        self.receive(self.normal)
        self.now += 121
        with self.assertRaisesRegex(HomeAssistantError, "fresh"):
            self.writer.begin(stage=2)
        self.writer.reset()
        with self.assertRaisesRegex(HomeAssistantError, "fresh"):
            self.writer.begin(stage=2)
        self.receive(self.feedback(7, 4))
        with self.assertRaisesRegex(HomeAssistantError, "Pre-boost"):
            self.writer.begin(mode="supply_extract")
        with self.assertRaisesRegex(HomeAssistantError, "Leave boost"):
            self.writer.begin(stage=2)
        self.assertEqual(self.sent, [])

    def test_conflicts_cancellation_timeout_and_disconnect_never_retry(self):
        for event in ("competing", "changed", "cancel", "timeout", "disconnect"):
            self.receive(self.normal)
            command = self.writer.begin(stage=2)
            with self.assertRaisesRegex(HomeAssistantError, "pending"):
                self.writer.begin(stage=3)
            before = len(self.sent)
            if event == "competing":
                self.receive(WRITE_REQUEST)
            elif event == "changed":
                self.receive(self.feedback(3, 1))
            elif event == "cancel":
                self.writer.cancel(command)
            elif event == "disconnect":
                self.writer.reset()
            else:
                self.now += 16
            self.receive(WRITE_GRANT)
            self.assertTrue(command.done.is_set())
            self.assertIsNotNone(command.error)
            self.assertEqual(len(self.sent), before)

    def test_old_buffered_frames_cannot_grant_or_confirm_new_transmissions(self):
        command = self.writer.begin(stage=2)
        self.receive(WRITE_GRANT, received_at=command.sent_at)
        self.assertEqual(self.sent, [WRITE_REQUEST])
        self.receive(WRITE_GRANT)
        self.receive(self.feedback(2, 1), received_at=command.sent_at)
        self.assertFalse(command.done.is_set())
        self.receive(self.feedback(2, 1))
        self.assertIsNone(command.error)
        self.assertTrue(command.done.is_set())

    def test_invalid_input_and_transmission_failure_are_explicit(self):
        for kwargs in (
            {"stage": True}, {"stage": 1.5}, {"stage": 0}, {"stage": 8},
            {"mode": "automatic"}, {}, {"stage": 2, "mode": "boost"},
        ):
            with self.assertRaises(HomeAssistantError):
                self.writer.begin(**kwargs)
        self.assertEqual(self.sent, [])

        def broken_send(_):
            raise OSError("converter disconnected")

        self.writer._send = broken_send
        command = self.writer.begin(stage=2)
        self.assertTrue(command.done.is_set())
        self.assertIn("converter disconnected", command.error)
        self.assertIn("no automatic retry", command.error)

    def test_expired_or_buffered_changed_blocks_block_grant_and_wrong_feedback_fails(self):
        self.now += 119
        command = self.writer.begin(stage=2)
        self.now += 2
        self.receive(WRITE_GRANT)
        self.assertIn("expired", command.error)
        self.assertEqual(self.sent, [WRITE_REQUEST])
        self.receive(self.normal)
        command = self.writer.begin(stage=2)
        self.receive(self.feedback(3, 1), received_at=command.sent_at)
        self.receive(WRITE_GRANT)
        self.assertIn("changed", command.error)
        self.assertEqual(len(self.sent), 2)
        self.receive(self.normal)
        command = self.writer.begin(stage=2)
        self.receive(WRITE_GRANT)
        self.receive(self.feedback(3, 1))
        self.assertIn("did not confirm", command.error)


class PassiveRecordingTest(unittest.TestCase):
    def test_manual_start_coalesces_bytes_and_completes_even_without_new_input(self):
        now = [0.0]
        with patch("custom_components.novus300bus.capture.monotonic", side_effect=lambda: now[0]):
            capture = PassiveRecording()
            capture.feed(b"ignored", "before")
            capture.start()
            with self.assertRaisesRegex(ValueError, "already running"):
                capture.start()
            capture.feed(b"\x01", "first")
            now[0] = 0.05
            capture.feed(b"\x02", "second")
            now[0] = 0.2
            capture.feed(b"\x03", "third")
            snapshot = capture.snapshot()
            snapshot["chunks"][0]["hex"] = "changed"
            now[0] = 121
            capture.feed(b"late", "late")
            snapshot = capture.snapshot()
            self.assertEqual(snapshot["status"], "complete")
            self.assertEqual(snapshot["received_bytes"], 3)
            self.assertEqual(snapshot["chunks"], [
                {"time": "first", "hex": "0102"}, {"time": "third", "hex": "03"}
            ])
            self.assertIsNotNone(snapshot["ended_at"])
            capture.start()
            now[0] = 242
            self.assertEqual(capture.snapshot()["status"], "complete")
            self.assertEqual(capture.snapshot()["received_bytes"], 0)

    def test_byte_and_chunk_limits_report_truncation_without_dropping_retained_bytes(self):
        with patch("custom_components.novus300bus.capture.CAPTURE_MAX_BYTES", 5):
            capture = PassiveRecording()
            capture.start()
            capture.feed(b"123456789", "first")
            capture.feed(b"ignored", "later")
            snapshot = capture.snapshot()
            self.assertEqual(snapshot["status"], "truncated")
            self.assertEqual(snapshot["received_bytes"], 5)
            self.assertEqual(snapshot["chunks"][0]["hex"], b"12345".hex())
        with patch("custom_components.novus300bus.capture.CAPTURE_MAX_CHUNKS", 1):
            with patch("custom_components.novus300bus.capture.monotonic", return_value=0):
                capture = PassiveRecording()
                capture.start()
                capture.feed(b"first", "first")
            with patch("custom_components.novus300bus.capture.monotonic", return_value=1):
                capture.feed(b"later", "later")
                self.assertEqual(capture.snapshot()["status"], "truncated")
                self.assertEqual(capture.snapshot()["received_bytes"], 5)
