#!/usr/bin/env python3
"""Novus bus keep-alive: stand in for the EWT-Klappe (address 07) only while nobody else answers.

Runs next to the real 07 responder (the GUI, later Home Assistant) on its own converter connection.
It cannot see the other client's replies (the converter does not echo them), so it watches the
master instead (see docs/novus_panel_settings_reference.md, "Pause test"):

  - a poll to 07 that was answered is followed by other bus traffic within a few ms;
  - a poll to 07 that was NOT answered is followed by nothing for about 1 s, then the next poll
    to 07 (retry every 1.03 s; fault 97 after 11 misses, about 10 s).

So "miss" = a poll to 07 that comes more than MISS_GAP_MS after the previous one with no other
master frame in between (scan polls, 19 ms apart, never count). The same for a data page to 07 that
is repeated with nothing in between (the master repeats an unacked page every 50 ms, 11 times).
Only the master's own frames count (destination not 01): if the converter does pass on the other
client's replies, they must not hide a miss.

States:
  passive   answer nothing. After --misses consecutive misses (default 2, about 2 s): active.
  active    answer every poll to 07 at once (07 01 00) and ack every page to 07. A miss while
            active means our reply was lost, normally because the real client is back and both
            replies collided: back-off.
  back-off  stay silent once. If the master moves on, the real client answered: passive.
            If it misses again: active.
  probe     while active, every --probe seconds (default 5): stay silent on one poll, like back-off.
            Needed because the converter queues two clients' replies one after the other instead of
            letting them collide (17.12.2026: after a GUI pause both answered every poll, no miss),
            so a returning real client is not always seen as a collision. Costs one miss (1 s) per
            probe while the keep-alive is alone; the miss count restarts after every answer.
            5 s tested on the unit (17.12.2026): handback 5 s after an 8 s GUI pause.

The keep-alive never delays a reply, never answers a scan poll or another address, and never asks
to write. Without --send nothing is transmitted (dry run). --replay FILE runs a recording through
the same logic; the recorded master did not hear the keep-alive, so after "active" a replay shows
alternating active/back-off, which is expected.

    .venv/bin/python novus_keepalive.py 192.168.178.15 4196 --send     # keep alive
    .venv/bin/python novus_keepalive.py --replay gui_20261216-233038.log
"""
from __future__ import annotations

import argparse
import signal
import socket
import sys
import time

from novus_join03 import PAGE_ACK, RECORD, Frames, build, out_path, read_recording

ADDR = 0x07
REPLY = build(0x01, 0x02, bytes((ADDR, 0x01, 0x00)))  # 01 03 02 07 01 00 f8, as the GUI answers
MISS_GAP_MS = 700  # a retry poll comes 1030 ms after the missed one; normal 07 polls ~135 ms apart
SILENCE_MS = 3000  # mains off: start over
assert REPLY.hex() == "010302070100f8"


class KeepAlive:
    """The decision logic only: feed frames with their time, get the frames to send."""

    def __init__(self, event, misses: int = 2, miss_gap_ms: float = MISS_GAP_MS, probe_s: float = 5) -> None:
        self.event = event
        self.probe_ms = probe_s * 1000
        self.active_since = 0.0  # time of the last takeover or probe
        self.misses_needed = misses
        self.miss_gap_ms = miss_gap_ms
        self.state = "passive"
        self.misses = 0  # consecutive misses
        self.prev_frame: bytes | None = None  # last frame sent by the master (destination not 01)
        self.prev_poll_t: float | None = None  # time of the last poll to 07
        self.last_t: float | None = None
        self.frames = 0  # all frames seen
        self.polls07 = 0  # polls to 07 seen (scan included)
        self.answered = 0
        self.acked = 0
        self.takeovers = 0
        self.backoffs = 0
        self.probes = 0
        self.probing = False
        self.total_misses = 0

    def _set(self, state: str, now: float, why: str) -> None:
        if state != self.state:
            self.event(f"{self.state} -> {state}: {why}")
            self.state = state
            if state == "active":
                self.active_since = now
            self.takeovers += state == "active"
            self.backoffs += state == "back-off"

    def frame(self, frame: bytes, now: float) -> bytes | None:
        """One frame from the bus; return the reply to send, or None."""
        if self.last_t is not None and now - self.last_t > SILENCE_MS:
            self.event(f"bus silent for {(now - self.last_t) / 1000:.1f} s (mains off?): start over")
            self.misses, self.prev_frame, self.prev_poll_t = 0, None, None
            self._set("passive", now, "after the silence")
        self.last_t = now
        self.frames += 1
        dest, _, kind = frame[:3]
        self.polls07 += dest == ADDR and kind == 0x01
        if dest == 0x01:  # a reply or ack to the master (any device, maybe the real 07 client)
            return None
        prev, self.prev_frame = self.prev_frame, frame
        if dest != ADDR or kind not in (0x01, 0x04):
            return None
        if kind == 0x01:
            miss = (prev is not None and prev[:3] == bytes((ADDR, 0x00, 0x01)) and self.prev_poll_t is not None
                    and now - self.prev_poll_t > self.miss_gap_ms)
            self.prev_poll_t = now
            return self._decide(miss, now, REPLY, "poll", probe_ok=True)
        miss = prev == frame  # the same page again with nothing in between: not acked
        return self._decide(miss, now, PAGE_ACK, f"page {frame[3]:02x}")

    def _decide(self, miss: bool, now: float, reply: bytes, what: str, probe_ok: bool = False) -> bytes | None:
        if miss:
            self.misses += 1
            self.total_misses += 1
        else:
            self.misses = 0
        if self.state == "passive":
            if miss:
                self.event(f"{what} to 07: previous one not answered (miss {self.misses}/{self.misses_needed})")
            if self.misses >= self.misses_needed:
                self._set("active", now, f"{self.misses} misses in a row, nobody answers 07")
        elif self.state == "active":
            if miss:
                self._set("back-off", now, "our last reply was lost (collision: the real client is back?)")
                return None
            if probe_ok and self.probe_ms and now - self.active_since >= self.probe_ms:
                self.probes += 1  # quiet: logged only if the probe finds the real client
                self.state, self.probing = "back-off", True
                return None
        else:  # back-off
            probing, self.probing = self.probing, False
            if miss and probing:
                self.state, self.active_since = "active", now  # still alone: carry on, quietly
            elif miss:
                self._set("active", now, "nobody answered while we were silent")
            else:
                self._set("passive", now, "the master moved on: the real client answers 07"
                          + (" (found by a probe)" if probing else ""))
                return None
        if self.state != "active":
            return None
        if reply is REPLY:
            self.answered += 1
        else:
            self.acked += 1
        return reply

    def status(self) -> str:
        return (f"state {self.state}, frames {self.frames}, polls to 07 {self.polls07}, misses seen {self.total_misses}, takeovers {self.takeovers}, "
                f"back-offs {self.backoffs} (probes {self.probes}), polls answered {self.answered}, pages acked {self.acked}")


def replay(path: str, misses: int) -> KeepAlive:
    clock = {"t": 0.0}

    def event(text: str) -> None:
        print(f"{clock['t'] / 1000:10.3f} s  {text}", flush=True)

    ka = KeepAlive(event, misses)
    frames = Frames()
    event(f"replay of {path} (nothing is sent)")
    for t, data in read_recording(path):
        clock["t"] = t
        for f in frames.feed(data):
            reply = ka.frame(f, t)
            if reply and ka.answered + ka.acked <= 5:
                event(f"would send {reply.hex(' ')}")
    event(ka.status())
    return ka


def live(args) -> None:
    stop = False

    def on_signal(*_):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)
    t0 = time.perf_counter()

    def now_ms() -> float:
        return (time.perf_counter() - t0) * 1000

    base = out_path(args.out or "keepalive_" + time.strftime("%Y%m%d-%H%M%S"))
    ev = open(base + ".txt", "a")
    rawlog = open(base + ".log", "ab") if args.raw else None

    def event(text: str) -> None:
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {now_ms() / 1000:10.3f} s  {text}"
        print(line, flush=True)
        ev.write(line + "\n")
        ev.flush()

    ka = KeepAlive(event, args.misses, probe_s=args.probe)
    event(f"keep-alive for 07 on {args.host}:{args.port}, {'SEND' if args.send else 'DRY RUN (nothing is sent)'}, "
          f"takes over after {args.misses} misses, probes every {args.probe:g} s while active; log {base}.txt")
    last_status = now_ms()
    while not stop:
        try:
            with socket.create_connection((args.host, args.port), timeout=5) as sock:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                sock.settimeout(0.2)
                frames = Frames()
                event("connected")
                check_at, f0, p0 = now_ms() + 10_000, ka.frames, ka.polls07
                while not stop:
                    if check_at and now_ms() >= check_at:
                        check_at = 0
                        nf, np = ka.frames - f0, ka.polls07 - p0
                        event(f"check after 10 s: {nf} frames received"
                              + (" - NO BUS DATA (converter connection limit?)" if not nf else
                                 f", {np} polls to 07" + ("" if np else
                                                          " - 07 not polled (EWT-Klappe unticked or standby): "
                                                          "nothing to keep alive")))
                    if now_ms() - last_status >= args.status * 1000:
                        last_status = now_ms()
                        event(ka.status())
                        if rawlog:
                            rawlog.flush()
                    try:
                        data = sock.recv(4096)
                    except socket.timeout:
                        continue
                    if not data:
                        event("connection closed by the converter")
                        break
                    t = now_ms()
                    if rawlog:
                        rawlog.write(RECORD.pack(t / 1000, len(data)) + data)
                    for f in frames.feed(data):
                        reply = ka.frame(f, t)
                        if reply is not None:
                            if args.send:
                                sock.sendall(reply)
                            if ka.answered + ka.acked <= 3 or (ka.answered + ka.acked) % 1000 == 0:
                                event(("sent " if args.send else "would send ") + reply.hex(" "))
        except OSError as e:
            event(f"connection error: {e}")
        if not stop:
            time.sleep(2)  # reconnect
    event("stopping: " + ka.status())


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("host", nargs="?", default="192.168.178.15")
    ap.add_argument("port", nargs="?", type=int, default=4196)
    ap.add_argument("--send", action="store_true", help="really answer on the bus (default: dry run)")
    ap.add_argument("--misses", type=int, default=2, help="consecutive misses before taking over (1-8, default 2)")
    ap.add_argument("--probe", type=float, default=5,
                    help="while active, stay silent on one poll every N s to detect the real client (0 = off)")
    ap.add_argument("--status", type=float, default=600, help="status line every N seconds (default 600)")
    ap.add_argument("--raw", action="store_true", help="also keep a raw bus log (.log)")
    ap.add_argument("--out", help="log name (default keepalive_<time>, in captures/)")
    ap.add_argument("--replay", metavar="FILE", help="run a recording through the logic, send nothing")
    args = ap.parse_args()
    if not 1 <= args.misses <= 8:
        ap.error("--misses must be 1-8 (fault 97 comes after 11)")
    if args.replay:
        path = args.replay if "/" in args.replay or args.replay.startswith(".") else out_path(args.replay)
        replay(path, args.misses)
    else:
        live(args)


if __name__ == "__main__":
    main()
