"""REAL_COM decoder tests; never connect to the bus or a converter."""

import importlib.util
from pathlib import Path
import random
import sys
import unittest

# Load the module by path so the tests run without Home Assistant installed.
spec = importlib.util.spec_from_file_location(
    "novus_realcom",
    Path(__file__).resolve().parents[1] / "custom_components" / "novus300bus" / "realcom.py",
)
realcom = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = realcom  # dataclasses look the module up while loading
spec.loader.exec_module(realcom)

MAC = bytes.fromhex("288c0aa00039")
REGISTRATION = b"\xfa\x07\x13\x02\xfa\x02" + MAC + b"\xfa\xff"
HEADER = b"\xfa\x01\x01"
# Serial data as captured on a Novus 300 bus; contains literal FA bytes.
SERIAL = [
    bytes.fromhex("0200 01fd 0102 0202 10ed".replace(" ", "")),
    bytes.fromhex("0400 01fb 0103 0204 061d e1".replace(" ", "")),
    bytes.fromhex("0500 01fa 0103 0205 0100 fa".replace(" ", "")),
    bytes.fromhex("000a 0000 3345 1601 1512 2601 01b4".replace(" ", "")),
]


def realcom_stream() -> tuple[bytes, bytes]:
    """Return (what the converter sends, the serial bytes it carries)."""
    wire = REGISTRATION + b"".join(HEADER + c.replace(b"\xfa", b"\xfa\x00") for c in SERIAL)
    return wire, b"".join(SERIAL)


class RealComDecoderTest(unittest.TestCase):
    def test_decodes_whole_stream(self):
        wire, serial = realcom_stream()
        dec = realcom.RealComDecoder()
        self.assertEqual(dec.feed(wire), serial)
        self.assertEqual(dec.stats.mac, MAC)
        self.assertEqual(dec.stats.headers, len(SERIAL))
        self.assertEqual(dec.stats.escaped_fa, serial.count(b"\xfa"))
        self.assertEqual(dec.stats.unknown, 0)

    def test_any_split_gives_the_same_result(self):
        wire, serial = realcom_stream()
        for seed in range(300):
            rng = random.Random(seed)
            dec = realcom.RealComDecoder(drop_heartbeats=False)
            out, i = bytearray(), 0
            while i < len(wire):
                n = rng.choice((1, 1, 2, 3, 4, 7, 20))
                out += dec.feed(wire[i : i + n])
                i += n
            with self.subTest(seed=seed):
                self.assertEqual(bytes(out), serial)
                self.assertEqual(dec.stats.registrations, 1)
                self.assertEqual(dec.stats.unknown, 0)

    def test_heartbeat_dropped_only_when_enabled(self):
        self.assertEqual(realcom.RealComDecoder().feed(b"\x00"), b"")
        self.assertEqual(realcom.RealComDecoder(drop_heartbeats=False).feed(b"\x00"), b"\x00")

    def test_unknown_sequence_passes_through_and_is_counted(self):
        dec = realcom.RealComDecoder()
        self.assertEqual(dec.feed(HEADER + b"\x01\xfa\x55\x02"), b"\x01\xfa\x55\x02")
        self.assertEqual(dec.stats.unknown, 1)


class TransportDecoderTest(unittest.TestCase):
    def test_detects_realcom_byte_by_byte(self):
        wire, serial = realcom_stream()
        dec = realcom.TransportDecoder()
        out = b"".join(dec.feed(wire[i : i + 1]) for i in range(len(wire)))
        self.assertTrue(dec.realcom)
        self.assertEqual(out, serial)

    def test_detects_realcom_without_registration(self):
        wire, serial = realcom_stream()
        dec = realcom.TransportDecoder()
        self.assertEqual(dec.feed(wire[len(REGISTRATION) :]), serial)
        self.assertTrue(dec.realcom)

    def test_raw_stream_passes_unchanged(self):
        _, serial = realcom_stream()
        dec = realcom.TransportDecoder()
        out = b"".join(dec.feed(serial[i : i + 1]) for i in range(len(serial)))
        self.assertIs(dec.realcom, False)
        self.assertEqual(out, serial)

    def test_raw_stream_starting_with_fa_is_kept(self):
        dec = realcom.TransportDecoder()
        self.assertEqual(dec.feed(b"\xfa"), b"")
        self.assertEqual(dec.feed(b"\x00\x01\x02"), b"\xfa\x00\x01\x02")
        self.assertIs(dec.realcom, False)


if __name__ == "__main__":
    unittest.main()
