#!/usr/bin/env python3
"""Tests for the accessory addresses 07 (EWT-Klappe) and 06 (Heizregister) in novus_bus.Session.

Nothing is sent. The replay tests need the local recordings in captures/ and are skipped without them.

    .venv/bin/python -m unittest test_accessory -v
"""
from __future__ import annotations

import os
import unittest

from novus_bus import (ACCESSORIES, CAPTURES, PAGE_ACK, RECORD_MASK, Frames, Session, build, own_page, read_recording,
                       request_flag, untick_record)


def session(addr: int, resume: bool = True) -> Session:
    return Session([addr], False, lambda _: None, ack_only=True, poll_reply=bytes((addr, 1, 0)), resume=resume)


class Bus:
    def __init__(self, s: Session) -> None:
        self.s, self.t = s, 0.0

    def __call__(self, frame: bytes, dt: float = 150.0) -> list[str]:
        self.t += dt
        return [r.hex(" ") for r, _ in self.s.feed(frame, self.t, self.t)]


def grant(addr: int, page: int) -> bytes:
    return build(addr, 0x03, bytes((page, 0x10)))


class AccessoryTest(unittest.TestCase):
    def test_numbering(self):
        for addr, acc in ACCESSORIES.items():
            self.assertEqual(own_page(addr, acc.record), 0x00)
        self.assertEqual([own_page(0x06, r) for r in (0x00, 0x20, 0x90, 0xE0)], [0x70, 0x90, 0x00, 0x50])
        self.assertEqual([own_page(0x07, r) for r in (0x00, 0x20, 0xA0, 0xE0)], [0x60, 0x80, 0x00, 0x40])
        self.assertEqual(request_flag(0x02, 0x90), 0xCA)  # as the panel does it
        self.assertEqual((request_flag(0x07, 0x60), request_flag(0x07, 0x00)), (0xB7, 0x87))
        self.assertEqual((request_flag(0x06, 0x70), request_flag(0x06, 0x00)), (0xBE, 0x86))

    def test_untick_keeps_other_settings(self):
        ticked = bytes.fromhex("02 0e 0a f4 01 32 00 05 00 28") + bytes(6)
        self.assertEqual(untick_record(0x06, ticked).hex(" "), "00 00 0a f4 01 32 00 05 00 28 00 00 00 00 00 00")
        self.assertEqual(untick_record(0x06, None), untick_record(0x06, ticked))
        self.assertEqual(untick_record(0x07, None).hex(" "), "00 32 00 dc 00 05 00 00 00 00 00 00 00 00 00 00")

    def test_leave_and_mode_write(self):
        expect = {  # addr: (leave request, leave data, mode request)
            0x06: ("01 03 02 86 01 00 79", "01 11 04 90 00 00 0a f4 01 32 00 05 00 28 00 00 00 00 00 00 9a",
                   "01 03 02 be 01 00 41"),
            0x07: ("01 03 02 87 01 00 78", "01 11 04 a0 00 32 00 dc 00 05 00 00 00 00 00 00 00 00 00 00 a1",
                   "01 03 02 b7 01 00 48"),
        }
        for addr, (leave, data, mode) in expect.items():
            with self.subTest(addr=f"{addr:02x}"):
                s = session(addr)
                bus, acc = Bus(s), ACCESSORIES[addr]
                page = own_page(addr, acc.record)
                s.request_write(addr, page, 0x01, acc.record, untick_record(addr, None), bus.t)
                self.assertEqual(bus(build(addr, 0x01)), [leave])
                self.assertEqual(bus(grant(addr, page)), [data])
                page = own_page(addr, 0x00)
                s.request_write(addr, page, 0x01, 0x08, b"\x02", bus.t)
                self.assertEqual(bus(build(addr, 0x01)), [mode])
                self.assertEqual(bus(grant(addr, page)), ["01 02 04 08 02 f3"])

    def test_power_on_mode_uses_own_numbering(self):
        for addr, flag in ((0x06, 0xBE), (0x07, 0xB7)):
            with self.subTest(addr=f"{addr:02x}"):
                s = session(addr)
                bus, poll = Bus(s), build(addr, 0x01)
                bus(poll)
                s.power_on_mode = 2
                for dt in (20000, 20, 20):  # silence, then the fast scan: never answered
                    self.assertEqual(bus(poll, dt), [])
                self.assertEqual(bus(poll, 1000), [build(0x01, 0x02, bytes((flag, 1, 0))).hex(" ")])
                self.assertEqual(bus(grant(addr, own_page(addr, 0x00))), ["01 02 04 08 00 f1"])

    def test_ewt_tick_at_power_on_only_as_07(self):
        for addr, answered in ((0x06, False), (0x07, True)):
            s = session(addr)
            bus, poll = Bus(s), build(addr, 0x01)
            bus(poll)
            s.power_on_tick = True
            self.assertEqual(bool(bus(poll, 20000)), answered)


class RecordingTest(unittest.TestCase):
    def replay(self, name: str, addr: int) -> tuple[Session, list[tuple[bytes, bytes]]]:
        path = os.path.join(CAPTURES, name)
        if not os.path.exists(path):
            self.skipTest(f"{name} not available")
        s = session(addr, resume=False)
        frames, out = Frames(), []
        for t, chunk in read_recording(path):
            for frame in frames.feed(chunk):
                out += [(frame, r) for r, _ in s.feed(frame, t, t)]
        return s, out

    def check(self, name: str, addr: int, polls: int, pages: int) -> Session:
        s, out = self.replay(name, addr)
        reply = build(0x01, 0x02, bytes((addr, 1, 0)))
        self.assertEqual({(f[2], r) for f, r in out}, {(0x01, reply), (0x04, PAGE_ACK)})
        self.assertEqual((sum(f[2] == 0x01 for f, _ in out), sum(f[2] == 0x04 for f, _ in out)), (polls, pages))
        self.assertEqual(s.tracker.offset[addr], own_page(addr, 0x00))
        self.assertEqual(s.tracker.pages[addr][own_page(addr, RECORD_MASK)][2] & 0x36, 0x36)
        self.assertEqual(s.fault, 0)
        return s

    def test_heizregister_06(self):
        self.check("ack06.log", 0x06, 351, 768)  # every poll answered, three 16 x 16 page dumps acked

    def test_heizregister_06_with_writes(self):
        s = self.check("gui_20261219-153706.log", 0x06, 900, 256)  # GUI: mode 2, then untick, both from 06
        self.assertEqual(s.state, (2, 1))

    def test_ewt_07(self):
        self.check("ack07_0100.log", 0x07, 496, 512)


if __name__ == "__main__":
    unittest.main()
