#!/usr/bin/env python3
"""Step B: join the Novus 300 XOR bus as a second panel (default address 03). NO mode commands.

The script only ever sends two kinds of frame, both copied from what the real panel
(address 02) sends, with its own address (--addr, default 03; examples below use 03):

    poll reply   01 02 02 03 10 ec   answer to the master's poll 03 00 01 fc
    page ack     01 00 0f f0         answer to every data page the master sends to 03

It never sets the "data pending" flag (0x80), so the master never grants it a write.

Without --send nothing is transmitted (dry run): the script shows what it would send and
how fast it would react. With --send it really answers on the bus.

CAUTION (2026-12-15): joining 06+07 hung the master's start-up (fan modules 04/05 no longer
polled, TFT error 093). The master keeps joined devices in RAM across standby -> on; only a
mains reset clears them. So: one address per --send test, mains reset afterwards, then a dry
run to check that 04/05 are polled again. The status line shows fan polls per second.

Procedure (Waveshare: Transfer Protocol = None, Max Interval 2 ms):
    1. Dry run, then at the panel: standby -> wait 10 s -> on. Expect 3 "would reply".
         python3 novus_join03.py 192.168.178.15 4196 --seconds 60
    2. Real run, same panel action:
         python3 novus_join03.py 192.168.178.15 4196 --send --seconds 300
       Joined = the master keeps polling 03 after the scan and sends pages to 03.
    3. Stop with Ctrl+C (or let it time out). Then standby -> on at the panel once more, so
       the master scans again without 03. If the unit shows a fault: switch it off at the
       mains for 30 s.

Logs: <out>.log (all received chunks, novus_timing.py format) and <out>.txt (events).
Default <out> is join<addrs>_<send|dry>_<YYYYmmdd-HHMMSS>; the script refuses to overwrite existing logs.
Events and a once-per-second bus status line are printed live to stderr.
"""

from __future__ import annotations

import argparse
import signal
import socket
import struct
import sys
import time
from collections import Counter
from functools import reduce
from operator import xor

from novus_realcom import looks_like_realcom

RECORD = struct.Struct("<dH")
SCAN_ADDRS = (0x03, 0x06, 0x07, 0x12, 0x13, 0x14, 0x15, 0x16, 0x17)  # polled in the power-on scan
LENGTHS = {0x00: (10,), 0x01: (0,), 0x02: (2, 3), 0x03: (2,), 0x04: (17,), 0x0F: (0,)}


def build(dest: int, kind: int, payload: bytes = b"") -> bytes:
    data = bytes((dest, len(payload), kind)) + payload
    return data + bytes((reduce(xor, data, 0xFE),))


PAGE_ACK = build(0x01, 0x0F)  # 01 00 0f f0
assert build(0x01, 0x02, bytes((0x03, 0x10))).hex() == "0102020310ec"
assert PAGE_ACK.hex() == "01000ff0"


class Frames:
    """Incremental XOR frame splitter; yields complete frames as soon as they end."""

    def __init__(self) -> None:
        self.buf = bytearray()
        self.discarded = 0

    def feed(self, data: bytes):
        self.buf += data
        while len(self.buf) >= 4:
            ln, kind = self.buf[1], self.buf[2]
            if ln in LENGTHS.get(kind, ()):
                size = ln + 4
                if len(self.buf) < size:
                    return
                frame = bytes(self.buf[:size])
                if reduce(xor, frame, 0) == 0xFE:
                    del self.buf[:size]
                    yield frame
                    continue
            del self.buf[0]
            self.discarded += 1


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("host")
    ap.add_argument("port", type=int)
    ap.add_argument("--send", action="store_true", help="really answer on the bus (default: dry run)")
    ap.add_argument("--seconds", type=float, default=60)
    ap.add_argument("--addr", default="03",
                    help="bus address(es) to join, hex, comma separated, or 'all'; only the scan "
                         "addresses 03 06 07 12-17 are allowed (default 03)")
    ap.add_argument("--out", help="log file base name (default join<addrs>_<send|dry>_<date-time>); "
                                  "existing files are never overwritten")
    args = ap.parse_args()
    if args.addr == "all":
        addrs = list(SCAN_ADDRS)
    else:
        try:
            addrs = sorted({int(a, 16) for a in args.addr.split(",")})
        except ValueError:
            ap.error("--addr: hex addresses, comma separated, e.g. 06,07")
    bad = [a for a in addrs if a not in SCAN_ADDRS]
    if bad:
        ap.error("--addr must be ones the master scans: " + " ".join(f"{a:02x}" for a in SCAN_ADDRS))
    mine = {a: build(0x01, 0x02, bytes((a, 0x10))) for a in addrs}  # poll replies
    me = ",".join(f"{a:02x}" for a in addrs)
    args.out = args.out or "join{}_{}_{}".format(
        "_".join(f"{a:02x}" for a in addrs), "send" if args.send else "dry", time.strftime("%Y%m%d-%H%M%S"))
    pages_by: Counter = Counter()

    def polls_of(a: int) -> int:
        return stats[f"{a:02x}:01"]

    stop = False

    def on_sigint(*_):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, on_sigint)

    frames = Frames()
    stats = Counter()
    reaction_ms: list[float] = []
    after_scan_polls = 0
    pages_to_me: list[str] = []
    t0 = time.perf_counter()

    def now_ms() -> float:
        return (time.perf_counter() - t0) * 1000

    with socket.create_connection((args.host, args.port), timeout=5) as sock, \
            open(args.out + ".log", "xb") as rawlog, open(args.out + ".txt", "x") as ev:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.settimeout(0.2)

        def event(text: str) -> None:
            line = f"{now_ms():10.1f} ms  {text}"
            print(line, file=sys.stderr, flush=True)
            ev.write(line + "\n")
            ev.flush()

        last_status = 0.0
        last_clock = "-"
        scan_seen = set()

        def status() -> None:
            per = " ".join(f"{a:02x}={polls_of(a)}/{pages_by[a]}" for a in addrs)
            fan = stats["04:01"] + stats["05:01"]
            fan_new, status.fan = fan - getattr(status, "fan", 0), fan
            print(f"{now_ms():10.1f} ms  bus: {sum(stats.values())} frames, clock {last_clock}, "
                  f"polls/pages {per}, fan polls/s {fan_new}, discarded bytes: {frames.discarded}",
                  file=sys.stderr, flush=True)
            # Fan modules 04/05 are polled ~12x/s while the unit runs or starts. None for
            # 10 s while the clock says it is not in standby = the 093 hang seen on 2026-12-15.
            state = getattr(status, "state", None)
            status.quiet = 0 if fan_new or state is None or state[0] == 8 else getattr(status, "quiet", 0) + 1
            if status.quiet == 10:
                event("WARNING: fan modules 04/05 not polled for 10 s although the unit is not in "
                      "standby - master start-up may be stuck (error 093). Stop, mains reset, dry-run check.")

        event(f"connected as {me}, mode {'SEND' if args.send else 'DRY RUN (nothing is sent)'}; "
              f"do standby -> on at the panel now")
        first = True
        while not stop and now_ms() < args.seconds * 1000:
            if now_ms() - last_status >= 1000:
                last_status = now_ms()
                status()
            try:
                data = sock.recv(4096)
            except socket.timeout:
                continue
            t_rx = now_ms()
            if not data:
                event("connection closed by the converter")
                break
            rawlog.write(RECORD.pack(t_rx / 1000, len(data)) + data)
            if first:
                first = False
                if looks_like_realcom(data):
                    event("converter is in REAL_COM mode; set Transfer Protocol to None and retry")
                    return
            for frame in frames.feed(data):
                dest, _, kind = frame[:3]
                stats[f"{dest:02x}:{kind:02x}"] += 1
                if dest not in mine:
                    # Context for the log: clock, panel commands, grants, scan polls.
                    if kind == 0x00 and dest == 0x00:
                        p = frame[3:-1]
                        clock = f"{p[3]:02x}:{p[2]:02x}:{p[1]:02x} mode {p[8]} run {p[9]}"
                        if (p[8], p[9]) != getattr(status, "state", None):
                            status.state = (p[8], p[9])
                            event(f"clock {clock}")
                        last_clock = clock
                    elif dest == 0x01 and kind == 0x04:
                        event(f"panel command to master: {frame[3:-1].hex(' ')}")
                    elif kind == 0x03:
                        event(f"grant to {dest:02x}: {frame.hex(' ')}")
                    elif kind == 0x01 and dest not in (0x02, 0x04, 0x05) and dest not in scan_seen:
                        scan_seen.add(dest)
                        event(f"scan poll to {dest:02x} (no device expected)")
                    continue
                d = f"{dest:02x}"
                n = polls_of(dest)
                is_poll = kind == 0x01
                if is_poll:
                    reply = mine[dest]
                    label = f"poll {d} -> reply {reply.hex(' ')}"
                    if n > 3:
                        after_scan_polls += 1
                elif kind == 0x04:
                    reply = PAGE_ACK
                    pages_to_me.append(d + ": " + frame[3:-1].hex(" "))
                    pages_by[dest] += 1
                    label = f"page {frame[3]:02x} to {d} -> ack 01 00 0f f0  [{frame[3:-1].hex(' ')}]"
                else:
                    event(f"UNEXPECTED frame to {d}, not answered: {frame.hex(' ')}")
                    continue
                if args.send:
                    sock.sendall(reply)
                reaction_ms.append(now_ms() - t_rx)
                if not is_poll or n <= 6 or n % 50 == 0:
                    event(("" if args.send else "would send: ") + label
                          + f"  (host reaction {reaction_ms[-1]:.2f} ms, poll #{n})")

        event(f"stopping; no more replies from {me}")
        print()
        print("Per address: polls (up to 3 = scan only, more = kept after the scan) / pages")
        for a in addrs:
            print(f"  {a:02x}: polls {polls_of(a)}, pages {pages_by[a]}")
        if reaction_ms:
            reaction_ms.sort()
            print(f"Host reaction (receive -> send call): median {reaction_ms[len(reaction_ms)//2]:.2f} ms, "
                  f"max {reaction_ms[-1]:.2f} ms")
        print(f"Discarded bytes: {frames.discarded}")
        print("Frames by destination:type:", dict(stats.most_common()))
        joined = [f"{a:02x}" for a in addrs if polls_of(a) > 3]
        if args.send and joined:
            print(f"\nJoined: {' '.join(joined)}. Now: standby -> on at the panel so the master rescans without them.")


if __name__ == "__main__":
    main()
