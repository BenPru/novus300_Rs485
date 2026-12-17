#!/usr/bin/env python3
"""Tests for novus_keepalive.KeepAlive against a simulated master (virtual time, no network).

The simulated master follows what the recordings show:
  - normal cycle: clock, polls 02/04/05 (they answer), poll 07; 07 is polled about every 135 ms;
  - poll to 07 not answered (or two replies that collide): nothing for 1030 ms, then poll 07
    again; fault 97 after 11 misses in a row (then 07 is no longer polled);
  - power-on: silence, scan (3 polls to 07, 19 ms apart), then poll 07 once a second until it answers;
  - a page to 07 that is not acked is repeated every 50 ms with nothing in between, 11 times;
    then the master gives up (counted as fault here).

    .venv/bin/python -m unittest test_keepalive -v
"""
from __future__ import annotations

import unittest

from novus_join03 import PAGE_ACK, build
from novus_keepalive import REPLY, KeepAlive

POLL07 = build(0x07, 0x01)


class RealClient:
    """The GUI / Home Assistant responder: answers every poll and page to 07 while alive."""

    def __init__(self) -> None:
        self.alive = True

    def frame(self, frame: bytes) -> bytes | None:
        if not self.alive or frame[0] != 0x07:
            return None
        return REPLY if frame[2] == 0x01 else PAGE_ACK if frame[2] == 0x04 else None


class Master:
    def __init__(self, ka: KeepAlive, client: RealClient, clean_overlay: bool = False,
                 client_visible: bool = False) -> None:
        self.ka, self.client = ka, client
        self.clean_overlay = clean_overlay  # two identical replies at once arrive intact
        self.client_visible = client_visible  # the keep-alive sees the real client's replies
        self.t = 0.0
        self.misses = 0
        self.max_misses = 0
        self.fault = False
        self.sent_by_ka = 0
        self.collisions = 0
        self.pending_page: bytes | None = None

    def _see(self, frame: bytes) -> None:
        """A frame on the bus that is not for 07 (or a reply the keep-alive can see)."""
        self.ka.frame(frame, self.t)

    def _ask_07(self, frame: bytes) -> bool:
        """Send a poll or page to 07; return True if exactly one valid answer came back."""
        ka_reply = self.ka.frame(frame, self.t)
        cl_reply = self.client.frame(frame)
        self.sent_by_ka += ka_reply is not None
        replies = [r for r in (ka_reply, cl_reply) if r is not None]
        if cl_reply is not None and self.client_visible:
            self.t += 5
            self._see(cl_reply)
            if ka_reply is not None:
                self._see(ka_reply)
        if len(replies) == 2:
            self.collisions += 1
            return self.clean_overlay and replies[0] == replies[1]
        return len(replies) == 1

    def _result(self, ok: bool) -> None:
        if ok:
            self.misses = 0
            return
        self.misses += 1
        self.max_misses = max(self.max_misses, self.misses)
        if self.misses >= 11:
            self.fault = True

    def run(self, ms: float, events=None) -> None:
        """Run the normal cycle for `ms`; events = {time: callable} applied once when reached."""
        end = self.t + ms
        events = dict(events or {})
        while self.t < end and not self.fault:
            for at in sorted(k for k in events if k <= self.t):
                events.pop(at)()
            for dest in (0x02, 0x04, 0x05):  # other devices answer, the keep-alive sees it all
                self._see(build(dest, 0x01))
                self.t += 9
                self._see(build(0x01, 0x02, bytes((dest, 0x10))))
                self.t += 18
            self._see(build(0x00, 0x00, bytes(10)))
            self.t += 20
            if self.pending_page is not None:
                for _ in range(11):
                    ok = self._ask_07(self.pending_page)
                    self.t += 50
                    if ok:
                        break
                self.fault = self.fault or not ok
                self.pending_page = None if ok else self.pending_page
                continue
            ok = self._ask_07(POLL07)
            self._result(ok)
            self.t += 30
            while not ok and not self.fault:  # retry mode: only 07, every 1030 ms
                self.t += 1000
                for at in sorted(k for k in events if k <= self.t):
                    events.pop(at)()
                ok = self._ask_07(POLL07)
                self._result(ok)
                self.t += 30

    def power_on(self, ewt_ticked: bool = True) -> None:
        self.t += 20000  # mains off
        for _ in range(3):  # scan: 07 polled 3x, 19 ms apart, never waits
            r = self.ka.frame(POLL07, self.t)
            self.sent_by_ka += r is not None
            self.t += 19
        self._see(build(0x12, 0x01))
        self.t += 500
        for _ in range(16):
            self._see(build(0x02, 0x04, bytes(17)))
            self.t += 45
        if not ewt_ticked:
            return
        while not self.fault:  # wait for 07, once a second
            ok = self._ask_07(POLL07)
            self._result(ok)
            if ok:
                return
            self.t += 1030


class KeepAliveTest(unittest.TestCase):
    def make(self, **kw):
        self.log = []
        ka = KeepAlive(self.log.append, misses=2)
        client = RealClient()
        return ka, client, Master(ka, client, **kw)

    def test_real_client_alive_keepalive_silent(self):
        ka, client, m = self.make()
        m.run(120_000)
        self.assertEqual(m.sent_by_ka, 0)
        self.assertEqual(m.max_misses, 0)
        self.assertEqual(ka.state, "passive")

    def test_takeover_and_handback(self):
        ka, client, m = self.make()
        m.run(10_000)
        m.run(60_000, {m.t + 5_000: lambda: setattr(client, "alive", False)})
        self.assertFalse(m.fault)
        self.assertEqual(m.max_misses, 2)  # 2 misses, then the keep-alive answers
        self.assertEqual(ka.state, "active")
        answered = ka.answered
        self.assertGreater(answered, 100)
        m.misses = m.max_misses = 0
        m.run(60_000, {m.t + 5_000: lambda: setattr(client, "alive", True)})
        self.assertFalse(m.fault)
        self.assertLessEqual(m.max_misses, 2)  # one collision (plus a probe miss just before it)
        self.assertEqual(m.collisions, 1)
        self.assertEqual(ka.state, "passive")
        self.assertLess(ka.answered - answered, 50)  # silent again after the handback

    def test_handback_when_keepalive_sees_the_client(self):
        ka, client, m = self.make(client_visible=True)
        client.alive = False
        m.run(30_000)
        self.assertEqual(ka.state, "active")
        m.misses = m.max_misses = 0
        m.run(30_000, {m.t + 2_000: lambda: setattr(client, "alive", True)})
        self.assertFalse(m.fault)
        self.assertLessEqual(m.max_misses, 2)  # a probe miss right before the collision miss
        self.assertEqual(ka.state, "passive")

    def test_clean_overlay_probe_finds_the_client(self):
        """Seen 17.12.2026: the converter queues both replies, no collision. The probe hands back."""
        ka, client, m = self.make(clean_overlay=True)
        client.alive = False
        m.run(20_000)
        self.assertEqual(ka.state, "active")
        client.alive = True
        m.misses = m.max_misses = 0
        m.run(40_000)  # both answer without a miss until the next probe (<= 30 s)
        self.assertEqual(m.max_misses, 0)
        self.assertEqual(ka.state, "passive")
        self.assertTrue(any("found by a probe" in line for line in self.log))
        client.alive = False
        m.run(20_000)  # the client leaves again: takeover as usual
        self.assertFalse(m.fault)
        self.assertEqual(ka.state, "active")

    def test_probe_while_alone_costs_one_miss(self):
        ka, client, m = self.make()
        client.alive = False
        m.run(200_000)
        self.assertFalse(m.fault)
        self.assertEqual(m.max_misses, 2)  # the takeover; each probe adds a single miss
        self.assertGreaterEqual(ka.probes, 5)
        self.assertEqual(ka.state, "active")
        self.assertLess(len(self.log), 10)  # probes are quiet

    def test_probe_off(self):
        ka = KeepAlive(lambda _: None, misses=2, probe_s=0)
        client = RealClient()
        m = Master(ka, client, clean_overlay=True)
        client.alive = False
        m.run(10_000)
        client.alive = True
        m.run(60_000)
        self.assertEqual(ka.state, "active")  # without probes it never notices the client

    def test_power_on_without_client(self):
        ka, client, m = self.make()
        m.run(5_000)
        client.alive = False
        m.power_on()
        self.assertFalse(m.fault)
        self.assertEqual(m.max_misses, 2)
        m.run(30_000)
        self.assertFalse(m.fault)
        self.assertNotIn(True, ["scan" in line for line in self.log])

    def test_power_on_with_client_and_scan_never_answered(self):
        ka, client, m = self.make()
        m.power_on()
        self.assertEqual(m.sent_by_ka, 0)
        self.assertEqual(m.max_misses, 0)

    def test_ewt_unticked_scan_only(self):
        ka, client, m = self.make()
        client.alive = False
        m.power_on(ewt_ticked=False)
        self.assertEqual(m.sent_by_ka, 0)
        self.assertEqual(ka.state, "passive")

    def test_page_to_07_while_client_down(self):
        ka, client, m = self.make()
        client.alive = False
        m.run(10_000)
        self.assertEqual(ka.state, "active")
        m.pending_page = build(0x07, 0x04, bytes(17))
        m.run(5_000)
        self.assertIsNone(m.pending_page)
        self.assertGreaterEqual(ka.acked, 1)
        self.assertFalse(m.fault)

    def test_page_retries_count_as_misses(self):
        ka, client, m = self.make()
        client.alive = False
        m.pending_page = build(0x07, 0x04, bytes(17))
        m.run(5_000)
        self.assertIsNone(m.pending_page)
        self.assertFalse(m.fault)

    def test_without_keepalive_fault_97(self):
        """Sanity check of the simulator: no responder at all gives fault 97."""
        ka, client, m = self.make()
        ka.misses_needed = 99
        m.run(5_000)
        client.alive = False
        m.run(30_000)
        self.assertTrue(m.fault)

    def test_misses_option(self):
        for n in (1, 3, 5):
            ka = KeepAlive(lambda _: None, misses=n)
            client = RealClient()
            m = Master(ka, client)
            client.alive = False
            m.run(30_000)
            self.assertFalse(m.fault)
            self.assertEqual(m.max_misses, n)


if __name__ == "__main__":
    unittest.main()
