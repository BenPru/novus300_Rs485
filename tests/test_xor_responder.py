"""The 07 responder against a simulated XOR master (virtual time), alone and next to the keep-alive.

The simulated master follows the recordings and the tests on the unit (15.-17.12.2026), like
novus_v1_tool/test_keepalive.py:
  - normal cycle: polls 02/04/05 (they answer), clock, poll 07 (about every 135 ms);
  - poll to 07 unanswered: nothing for 1030 ms, then 07 again; fault 97 after 11 misses
    (07 is then no longer polled);
  - a poll reply with the request flag gets the grant 07 02 03 <page> 10 at once, and the data
    frame from 07 is stored in the master's record;
  - two replies at once (keep-alive and HA): the converter passes both, one after the other;
    the master reads the first (keep-alive first = the worst case for a write), or both collide;
  - power-on: silence, scan (03, 06, 07 three times 19 ms apart, 12-17), pages to 02, then 07
    once a second until it answers (with EWT-Klappe ticked);
  - a page to 07 is repeated every 50 ms until acked, 11 times.
"""

from pathlib import Path
import sys
import unittest

from custom_components.novus300bus.xor_responder import (
    PAGE_ACK,
    POLL_REPLY,
    WRITE_TIMEOUT,
    XorResponder,
    build,
    granted_page,
    request_flag,
    request_page,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "novus_v1_tool"))
from novus_keepalive import KeepAlive  # noqa: E402  (the deployed keep-alive, unchanged)

POLL07 = build(0x07, 0x01)


class Master:
    def __init__(self, ha: XorResponder | None, keepalive: KeepAlive | None = None,
                 ka_first: bool = True, collide: bool = False) -> None:
        self.ha, self.ka = ha, keepalive
        self.ka_first, self.collide = ka_first, collide
        self.ha_alive = True
        self.t = 100.0  # seconds
        self.misses = self.max_misses = 0
        self.fault = False
        self.ewt = True
        self.standby = False
        self.records = {0x00: bytearray(16), 0x40: bytearray(16)}
        self.forwarded: list[bytes] = []  # writes passed on to the panel
        self.ha_replies: list[tuple[float, bytes, bytes]] = []  # (time, frame to 07, reply)
        self.scan_times: list[float] = []

    # what every client on the bus receives
    def _bus(self, frame: bytes) -> tuple[bytes | None, bytes | None]:
        ha = self.ha.feed(frame, self.t) if self.ha and self.ha_alive else None
        ka = self.ka.frame(frame, self.t * 1000) if self.ka else None
        if ha is not None:
            self.ha_replies.append((self.t, frame, ha))
        return ha, ka

    def _ask_07(self, frame: bytes) -> bytes | None:
        """Send a frame to 07; return the reply the master reads (None: missed or collided)."""
        ha, ka = self._bus(frame)
        replies = [r for r in ((ka, ha) if self.ka_first else (ha, ka)) if r is not None]
        if len(replies) == 2 and self.collide:
            return None
        return replies[0] if replies else None

    def _result(self, ok: bool) -> None:
        self.misses = 0 if ok else self.misses + 1
        self.max_misses = max(self.max_misses, self.misses)
        self.fault = self.fault or self.misses >= 11

    def _handle_reply(self, reply: bytes) -> None:
        flag = reply[3]
        if not flag & 0x80:
            return
        page = granted_page(flag)
        self.t += 0.005
        data = self.ha.feed(build(0x07, 0x03, bytes((page, 0x10))), self.t) if self.ha_alive else None
        if self.ka:
            self.ka.frame(build(0x07, 0x03, bytes((page, 0x10))), self.t * 1000)
        if data is None or data[0] != 0x01 or data[2] != 0x04:
            return
        address, payload = data[3], data[4:-1]
        record = (page - 0x60) & 0xFF
        if len(payload) == 16 and address == record:
            self.records.setdefault(record, bytearray(16))[:] = payload
        elif address & 0xF0 == record:
            rec = self.records.setdefault(record, bytearray(16))
            start = address & 0x0F
            rec[start:start + len(payload)] = payload
        else:
            return
        self.forwarded.append(bytes((address,)) + payload)
        self._bus(build(0x02, 0x04, bytes((record,)) + bytes(self.records[record])))

    def _events(self, events: dict) -> None:
        for at in sorted(k for k in events if k <= self.t):
            events.pop(at)()

    def cycle(self, events: dict | None = None) -> None:
        events = {} if events is None else events
        for dest in (0x02, 0x04, 0x05):
            self._bus(build(dest, 0x01))
            self.t += 0.009
            self._bus(build(0x01, 0x02, bytes((dest, 0x10))))
            self.t += 0.018
        self._bus(build(0x00, 0x00, bytes(10)))
        self.t += 0.020
        if not self.ewt or self.standby or self.fault:
            self.t += 0.06
            return
        reply = self._ask_07(POLL07)
        self._result(reply is not None)
        self.t += 0.030
        if reply is not None:
            self._handle_reply(reply)
            return
        while reply is None and not self.fault:  # retry mode: only 07, every 1030 ms
            self.t += 1.0
            self._events(events)
            reply = self._ask_07(POLL07)
            self._result(reply is not None)
            self.t += 0.030
            if reply is not None:
                self._handle_reply(reply)

    def run(self, seconds: float, events=None) -> None:
        end = self.t + seconds
        events = dict(events or {})
        while self.t < end and not self.fault:
            self._events(events)
            self.cycle(events)

    def page_to_07(self) -> bool:
        page = build(0x07, 0x04, bytes((0x60,)) + bytes(16))
        for _ in range(11):
            if self._ask_07(page) == PAGE_ACK:
                return True
            self.t += 0.05
        self.fault = True
        return False

    def power_on(self) -> None:
        self.t += 20.0  # mains off
        self.misses = 0
        for dest in (0x03, 0x06, 0x07, 0x12, 0x13, 0x14, 0x15, 0x16, 0x17):
            for _ in range(3):
                if dest == 0x07:
                    self.scan_times.append(self.t)
                self._bus(build(dest, 0x01))
                self.t += 0.019
        self.t += 0.5
        for page in range(16):
            self._bus(build(0x02, 0x04, bytes((page << 4,)) + bytes(16)))
            self.t += 0.045
        if not self.ewt:
            return
        while not self.fault:  # the master waits for 07, once a second
            reply = self._ask_07(POLL07)
            self._result(reply is not None)
            if reply is not None:
                return
            self.t += 1.03


class FrameTest(unittest.TestCase):
    def test_frames_as_on_the_unit(self):
        self.assertEqual(POLL_REPLY.hex(" "), "01 03 02 07 01 00 f8")
        self.assertEqual(PAGE_ACK.hex(" "), "01 00 0f f0")
        # 16./17.12.2026: request b7, grant 07 02 03 60 10, data 01 02 04 08 0m (mode m).
        self.assertEqual(request_page(0x00), 0x60)
        self.assertEqual(request_flag(0x60), 0xB7)
        self.assertEqual(build(0x07, 0x03, bytes((0x60, 0x10))).hex(" ")[:14], "07 02 03 60 10")
        for record in range(0, 0x100, 0x10):
            self.assertEqual(granted_page(request_flag(request_page(record))), request_page(record))

    def test_write_validation(self):
        ha = XorResponder()
        for args in ((0x05, bytes(16)), (0x00, bytes(15)), (0x00, b"", 1), (0x00, bytes(2), 16),
                     (0x00, b"\x01", 0), (0x00, bytes(16), 1)):
            with self.assertRaises(ValueError):
                ha.request_write(args[0], args[1], 0.0, *args[2:])
        self.assertEqual(ha.request_write(0x40, b"\xd2", 0.0, byte=1).address, 0x40)
        with self.assertRaises(ValueError):  # one write at a time
            ha.request_write(0x00, b"\x02", 0.0, byte=9)

    def test_other_addresses_and_frames_are_never_answered(self):
        ha = XorResponder(resume=True)
        t = 0.0
        for dest in (0x02, 0x03, 0x04, 0x05, 0x06, 0x12, 0x13, 0x14, 0x15, 0x16, 0x17):
            for kind, payload in ((0x01, b""), (0x04, bytes(17)), (0x03, b"\x60\x10")):
                t += 1
                self.assertIsNone(ha.feed(build(dest, kind, payload), t))
        self.assertIsNone(ha.feed(build(0x07, 0x03, b"\x60\x10"), t + 1))  # grant we never asked for


class ResponderTest(unittest.TestCase):
    def test_power_on_scan_is_never_answered_then_joins(self):
        master = Master(XorResponder())
        master.run(2)
        start = master.t
        master.power_on()
        self.assertFalse(master.fault)
        answered = [t for t, frame, _ in master.ha_replies if frame == POLL07 and t > start]
        self.assertTrue(answered)
        self.assertGreater(min(answered), max(master.scan_times) + 0.5)
        self.assertLess(master.max_misses, 5)
        self.assertEqual(master.ha.join_reason, "3 polls to 07 outside the scan")
        master.run(30)
        self.assertFalse(master.fault)
        self.assertEqual(master.max_misses, 3)  # the start-up wait, never again

    def test_ewt_unticked_nothing_is_ever_sent(self):
        master = Master(XorResponder())
        master.ewt = False
        master.power_on()
        master.run(30)
        self.assertEqual(master.ha_replies, [])
        self.assertFalse(master.ha.joined)

    def test_host_restart_while_nobody_answers(self):
        master = Master(None)
        # 07 unanswered (retry mode), HA starts after 3 s
        master.run(33, {master.t + 3: lambda: setattr(master, "ha", XorResponder())})
        self.assertFalse(master.fault)
        self.assertLessEqual(master.max_misses, 6)

    def test_page_to_07_is_acked_and_joins(self):
        ha = XorResponder()
        master = Master(ha)
        self.assertTrue(master.page_to_07())
        self.assertEqual(ha.join_reason, "page to 07")

    def test_mode_write_as_one_byte(self):
        master = Master(XorResponder())
        master.power_on()
        master.run(2)
        job = master.ha.request_write(0x00, b"\x02", master.t, byte=9)
        master.run(1)
        self.assertEqual(job.state, "sent")
        self.assertEqual(job.frame.hex(" ")[:14], "01 02 04 08 02")
        self.assertEqual(master.records[0x00][8], 0x02)
        self.assertEqual(master.forwarded, [b"\x08\x02"])
        requests = [reply for _, _, reply in master.ha_replies if reply[3] & 0x80]
        self.assertEqual(requests, [build(0x01, 0x02, b"\xb7\x01\x00")])

    def test_full_record_write(self):
        master = Master(XorResponder())
        master.power_on()
        record = bytes(range(1, 17))
        job = master.ha.request_write(0x40, record, master.t)
        master.run(1)
        self.assertEqual(job.state, "sent")
        self.assertEqual(bytes(master.records[0x40]), record)

    def test_write_while_07_is_not_polled_fails_in_time(self):
        master = Master(XorResponder())
        master.power_on()
        master.standby = True
        job = master.ha.request_write(0x00, b"\x01", master.t, byte=9)
        master.run(WRITE_TIMEOUT + 1, {master.t + WRITE_TIMEOUT + 0.5: lambda: master.ha.tick(master.t)})
        self.assertEqual(job.state, "failed")
        self.assertIn("07 not polled", job.reason)
        self.assertEqual(master.forwarded, [])

    def test_unexpected_grant_fails_and_sends_nothing(self):
        ha = XorResponder(resume=True)
        ha.feed(POLL07, 1.0)
        job = ha.request_write(0x00, b"\x01", 1.0, byte=9)
        self.assertEqual(ha.feed(POLL07, 1.2)[3], 0xB7)
        self.assertIsNone(ha.feed(build(0x07, 0x03, b"\xa0\x10"), 1.21))
        self.assertEqual((job.state, job.reason), ("failed", "unexpected grant a0 10"))
        self.assertEqual(ha.feed(POLL07, 1.4), POLL_REPLY)

    def test_mains_cycle_needs_a_new_join(self):
        master = Master(XorResponder())
        master.power_on()
        master.run(5)
        self.assertTrue(master.ha.joined)
        before = len(master.ha_replies)
        master.power_on()
        after_scan = [t for t, _, _ in master.ha_replies[before:]]
        self.assertGreater(min(after_scan), max(master.scan_times) + 0.5)
        self.assertFalse(master.fault)

    def test_ha_away_without_keepalive_gives_fault_97(self):
        master = Master(XorResponder())
        master.power_on()
        master.run(3)
        master.ha_alive = False
        master.run(15)
        self.assertTrue(master.fault)  # expected and documented: the user clears it


class KeepAliveTest(unittest.TestCase):
    def setUp(self):
        self.events = []

    def keepalive(self):
        return KeepAlive(self.events.append)

    def test_keepalive_covers_an_ha_restart(self):
        master = Master(XorResponder(), self.keepalive())
        master.power_on()
        master.run(5)
        master.ha_alive = False
        master.run(30)
        master.ha_alive = True
        master.ha = XorResponder()  # a fresh start
        master.run(30)
        self.assertFalse(master.fault)
        self.assertTrue(master.ha.joined)

    def test_write_gets_through_while_the_keepalive_answers_first(self):
        for collide in (False, True):
            with self.subTest(collide=collide):
                master = Master(None, self.keepalive(), ka_first=True, collide=collide)
                master.power_on()
                master.run(5)  # keep-alive alone: active
                master.ha = XorResponder()
                master.run(1)  # HA has joined, the keep-alive has not handed back yet
                self.assertTrue(master.ha.joined)
                job = master.ha.request_write(0x00, b"\x03", master.t, byte=9)
                master.run(WRITE_TIMEOUT)
                master.ha.tick(master.t)
                self.assertEqual(job.state, "sent", job.reason)
                if not collide:  # its plain reply came first until its 5 s probe
                    self.assertGreater(job.tries, 10)
                self.assertLess(job.sent_at - job.created, WRITE_TIMEOUT)
                self.assertEqual(master.records[0x00][8], 0x03)
                self.assertFalse(master.fault)


if __name__ == "__main__":
    unittest.main()
