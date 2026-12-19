#!/usr/bin/env python3
"""Step B: join the Novus 300 XOR bus as a second panel (default address 03). NO mode commands.

The script only ever sends two kinds of frame, both copied from what the real panel
(address 02) sends, with its own address (--addr, default 03; examples below use 03):

    poll reply   01 02 02 03 10 ec   answer to the master's poll 03 00 01 fc
    page ack     01 00 0f f0         answer to every data page the master sends to 03

It never sets the "data pending" flag (0x80), so the master never grants it a write.

Without --send nothing is transmitted (dry run): the script shows what it would send and
how fast it would react. With --send it really answers on the bus. A dry run is a passive
recording, so it also serves to watch for writes by other devices (e.g. a natural boost expiry).

What is logged besides the join (see docs/novus_panel_settings_reference.md):
  - write requests: any poll reply with the 0x80 flag (panel 82/92, fan slave 84 ...), the
    page its grant will name ((flag & 0x78) << 1; sender = flag & 0x07), the grant itself (page, length), and the
    data frame the granted device sends next;
  - data pages: first sight and every later change of each destination's page (except the
    minute counters and the 5-s toggle in fan-slave p40);
  - page offset per destination: pages sent to 02, 03, 06, ... are matched against the known
    panel records (fan-slave/defroster copies, 0e 55 55 ...), giving "page = record + offset";
  - connected-devices mask (panel record e0, byte 3): which addresses the master has registered,
    and whether a joined address is among them.

Replay (--replay FILE, nothing is sent, host/port not needed) runs the same analysis offline on
    *.log   novus_timing.py / novus_bus.py format (timestamped chunks)
    *.bin   raw bus bytes (times estimated from the byte count, 9600 baud)
    *.json  Home Assistant diagnostics with passive_recording chunks (issue #10 recordings)

CAUTION (2026-12-15): joining 06+07 hung the master's start-up (fan modules 04/05 no longer
polled, TFT error 093). The master keeps joined devices in RAM across standby -> on; only a
mains reset clears them. So: one address per --send test, mains reset afterwards, then a dry
run to check that 04/05 are polled again. The status line shows fan polls per second.

BLOCKED for --send (2026-12-16): addresses 12-17. They are 02-07 with bit 0x10 set (a second
device group). Answering at 12 made the master send pages to 14/15 too; nobody acked them and
the master stalled ("Kommunikationsfehler Defroster"). Dry runs and replays as 12-17 still work.

Procedure (Waveshare: Transfer Protocol = None, Max Interval 2 ms):
    1. Dry run, then at the panel: standby -> wait 10 s -> on. Expect 3 "would reply".
         python3 novus_bus.py 192.168.178.15 4196 --seconds 60
       (without --seconds the script runs until Ctrl+C)
    2. Real run, same panel action:
         python3 novus_bus.py 192.168.178.15 4196 --send --seconds 300
       Joined = the master keeps polling 03 after the scan and sends pages to 03.
    3. Stop with Ctrl+C (or let it time out). Then IMMEDIATELY switch the unit off at the
       mains for 30 s. Do NOT use standby -> on: the master keeps 03 registered across it,
       retries its pages without an ack and stalls (fan modules no longer polled, error 093).
    4. After the mains reset, dry run again and check that 04:01 and 05:01 are polled.

Accessory ack mode (--ack-only, only for 06 = Heizregister or 07 = EWT-Klappe, one address):
the script sends ONLY page acks (01 00 0f f0) for pages to that address. Polls to it are logged
("NOT answered") but never answered, so it does not join via the scan. Purpose: once the
accessory is ticked in Setup, the master sends its config page there (07: record a0, 06: record
90); an ack should stop the communication fault (code 97 / 96). The question is whether the
master then polls the address regularly (a poll slot = a way to request writes later).
    1. Start:  python3 novus_bus.py 192.168.178.15 4196 --send --addr 07 --ack-only --out ack07
    2. At the panel: Setup -> tick EWT-Klappe, save. Watch for "page 00 to 07 -> ack", polls to
       07, and "fault code". Leave it a few minutes.
    3. If a fault code appears or 04/05 stop being polled: untick EWT-Klappe (clears it at once).
    4. End: FIRST untick EWT-Klappe at the panel, THEN Ctrl+C. Afterwards mains reset and a dry
       run check as above, in case the master kept 07 registered.
Result 16.12.2026 (ack07): the acks were accepted (16 full dumps to 07), then the master polled
07 once a second, 11 times; unanswered -> fault 97. --poll-reply HEX also answers those polls,
to test candidate replies, e.g. --poll-reply '07 01 00' (module style, like the defroster's
05 01 00) or '07 10' (panel style). Same procedure; untick EWT-Klappe if fault 97 appears.

Logs: <out>.log (all received chunks, novus_timing.py format), <out>.txt (events) and
<out>.pages (every page sent to a joined address, plus first sight and changes of all other
pages: time, destination, page, data). Default <out> is join<addrs>_<send|dry>_<YYYYmmdd-HHMMSS>;
a bare name (no folder) is written to captures/ next to this script;
the script refuses to overwrite existing logs. Replay writes files only with --out.
Events and a once-per-second bus status line are printed live to stderr.
"""

from __future__ import annotations

import argparse
import os
import datetime
import json
import signal
import socket
import struct
import sys
import time
from collections import Counter
from functools import reduce
from operator import xor
from typing import NamedTuple

from novus_realcom import looks_like_realcom

RECORD = struct.Struct("<dH")
SCAN_ADDRS = (0x03, 0x06, 0x07, 0x12, 0x13, 0x14, 0x15, 0x16, 0x17)  # polled in the power-on scan
NO_SEND_ADDRS = (0x12, 0x13, 0x14, 0x15, 0x16, 0x17)  # second group (bit 0x10): never answer these
# Data frames (04) carry a byte address and 1-16 bytes: a full page is address + 16 bytes (len 17); the fan
# slave writes single bytes, e.g. 01 02 04 28 05 = byte 9 of record 20 := 05 (frost fault, 17.12.2026).
LENGTHS = {0x00: (10,), 0x01: (0,), 0x02: (2, 3), 0x03: (2,), 0x04: tuple(range(2, 18)), 0x0F: (0,)}
BYTE_MS = 11 / 9600 * 1000  # one byte on the wire (start + 8 data + parity + stop)

# Panel records (numbering of the power-on dump to 02) whose content is known from elsewhere.
RECORD_TIMESTAMP, RECORD_MASK, RECORD_COUNTERS = 0x00, 0xE0, 0xF0
COPIES = {0x20 + 0x10 * k: (0x04, 0x10 * k) for k in range(6)}  # records 20-70 = fan-slave p00-p50
COPIES[0x80] = (0x05, 0x00)  # record 80 = defroster p00
SIGNATURE_10 = bytes.fromhex("0e5555555555555555")  # record 10 starts like this on every capture


def build(dest: int, kind: int, payload: bytes = b"") -> bytes:
    data = bytes((dest, len(payload), kind)) + payload
    return data + bytes((reduce(xor, data, 0xFE),))


PAGE_ACK = build(0x01, 0x0F)  # 01 00 0f f0
assert build(0x01, 0x02, bytes((0x03, 0x10))).hex() == "0102020310ec"
assert PAGE_ACK.hex() == "01000ff0"


FAULT_DEVICES = {0x03: "second panel 03", 0x05: "defroster", 0x06: "Heizregister", 0x07: "EWT-Klappe"}


# Fault codes that are not "0x5a + address" (user-confirmed meaning).
FAULT_CODES = {0x05: "Fehler Zuluft.temp zu niedrig: supply air too cold, fans stopped (frost protection)"}


def fault_text(code: int) -> str:
    """Clock frame byte 0: 0 = no fault, else 0x5a + address of the device that does not answer
    (seen: 93 = 03, 95 = defroster, 96 = Heizregister 06, 97 = EWT-Klappe 07)."""
    if code == 0:
        return "00 (no fault)"
    if code in FAULT_CODES:
        return f"{code:02x} = {code} ({FAULT_CODES[code]})"
    addr = code - 0x5A
    name = FAULT_DEVICES.get(addr, f"address {addr:02x}" if 0 <= addr < 8 else "unknown")
    return f"{code:02x} = {code} (communication fault, missing device: {name})"


# Record 00 mode byte (byte 9) as written by the TFT panel; numbers as in the integration's TFT_MODES.
# Seen on the bus: 1, 4, 8 (byte 10 = 01) and 0 with byte 10 = 00 when switching on from standby.
MODES = {1: "level 1", 2: "level 2", 3: "level 3", 4: "boost", 5: "away", 6: "automatic", 8: "standby",
         0: "on (leave standby, resume)"}


def bcd(b: int) -> int:
    return (b >> 4) * 10 + (b & 0x0F)


def mode_record(clock: bytes, mode: int) -> bytes:
    """Record 00 (16 data bytes) as the panel writes it for a mode change: 02, then the bus clock
    in binary (s m h weekday d m y), then mode and 01 (00 00 for "on from standby"), then zeros.
    `clock` is the clock broadcast payload (BCD, byte 0 = fault code)."""
    s, mi, h, wd, d, mo, y = (bcd(b) for b in clock[1:8])
    tail = (0, 0) if mode == 0 else (mode, 1)
    return bytes((0x02, s, mi, h, wd, d, mo, y) + tail) + bytes(6)


def mode_fan_record(rec20: bytes, mode: int) -> bytes:
    """Record 20 (copy of the fan slave's p00) with the mode set, for an immediate switch: byte 1 =
    mode (for 0 = on: the last stage, byte 8), byte 8 = mode for 1-6, filter reset bit (byte 4 bit 0)
    cleared. Seen 16.12.2026: the master passes byte 1 to the fan slave at once, byte 8 not."""
    d = bytearray(rec20)
    d[0] = d[7] if mode == 0 else mode
    if 1 <= mode <= 6:
        d[7] = mode
    d[3] &= 0xFE
    return bytes(d)


def mode_record_now(mode: int) -> bytes:
    """Record 00 like mode_record(), with the host's local time (used when the bus clock is stale,
    e.g. right after power-on). Weekday byte: Monday = 0, as on the bus (Wed 16.12.2026 = 02)."""
    t = time.localtime()
    tail = (0, 0) if mode == 0 else (mode, 1)
    return bytes((0x02, t.tm_sec, t.tm_min, t.tm_hour, t.tm_wday, t.tm_mday, t.tm_mon, t.tm_year % 100) + tail) + bytes(6)


A0_DEFAULT = bytes.fromhex("02 32 00 dc 00 05") + bytes(10)  # record a0 as seen 16.12.2026, EWT-Klappe ticked


A90_DEFAULT = bytes.fromhex("00 00 0a f4 01 32 00 05 00 28") + bytes(6)  # record 90, Heizregister unticked


class Accessory(NamedTuple):
    """An accessory the panel can tick in Setup and this tool can answer for."""
    name: str
    record: int  # its config record (panel numbering) = page 00 in its own numbering
    default: bytes  # that record as seen on the unit
    off: bytes  # first bytes of the record when unticked
    tick: str  # menu entry to tick


ACCESSORIES = {
    0x07: Accessory("EWT-Klappe", 0xA0, A0_DEFAULT, b"\x00", "EWT-Klappe"),
    0x06: Accessory("Heizregister", 0x90, A90_DEFAULT, b"\x00\x00", "Nachheizung: Elektroheizregister"),
}


def own_page(writer: int, record: int) -> int:
    """Page number of a panel record in the writer's own numbering (07 and 03: + 60, 06: + 70, 02: + 00)."""
    return (record + {0x02: 0x00, 0x03: 0x60, 0x06: 0x70, 0x07: 0x60}[writer]) & 0xFF


def request_flag(writer: int, page: int) -> int:
    """First byte of a poll reply that asks to write `page` (writer's own numbering)."""
    return 0x80 | ((page >> 1) & 0x78) | writer


def untick_record(addr: int, cur: bytes | None) -> bytes:
    """The accessory's config record with the tick removed, its other settings kept."""
    acc = ACCESSORIES[addr]
    cur = cur if cur and len(cur) == 16 else acc.default
    return acc.off + cur[len(acc.off):]


def ewt_record(cur: bytes | None, ticked: bool) -> bytes:
    """Record a0 (accessory setup) with byte 1 = 02 (EWT-Klappe ticked) or 00 (unticked)."""
    cur = cur if cur and len(cur) == 16 else A0_DEFAULT
    return bytes((0x02 if ticked else 0x00,)) + cur[1:]


def mask_addresses(mask: int) -> str:
    return " ".join(f"{bit:02x}" for bit in range(8) if mask >> bit & 1) or "none"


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


class PageTracker:
    """Page contents per destination, page offsets against the panel numbering, device mask."""

    def __init__(self, event) -> None:
        self.event = event
        self.pages: dict[int, dict[int, bytes]] = {}  # dest -> page -> 16 data bytes
        self.offset: dict[int, int] = {}  # dest -> page number minus panel record number
        self.mask_reported: dict[int, int] = {}
        self.masks_seen: list[int] = []

    def store(self, dest: int, page: int, data: bytes) -> tuple[bool, bool]:
        """Remember a page; return (first sight, changed)."""
        old = self.pages.setdefault(dest, {}).get(page)
        self.pages[dest][page] = data
        if dest not in (0x04, 0x05):
            self.analyse(dest)
        else:  # a copy may have arrived before its original
            for other in [d for d in self.pages if d not in (0x04, 0x05) and d not in self.offset]:
                self.analyse(other)
        return old is None, old is not None and old != data

    def record_of(self, dest: int, page: int) -> int | None:
        return None if dest not in self.offset else (page - self.offset[dest]) & 0xFF

    def page_of(self, dest: int, record: int) -> int:
        return (record + self.offset[dest]) & 0xFF

    def analyse(self, dest: int) -> None:
        if dest not in self.offset:
            votes = Counter()
            for page, data in self.pages[dest].items():
                if data.startswith(SIGNATURE_10):
                    votes[(page - 0x10) & 0xFF] += 1
                for record, (src, src_page) in COPIES.items():
                    copy = self.pages.get(src, {}).get(src_page)
                    if copy and any(copy) and copy == data:
                        votes[(page - record) & 0xFF] += 1
            if not votes:
                return
            offset, n = votes.most_common(1)[0]
            self.offset[dest] = offset
            self.event(f"page offset of {dest:02x}: page = panel record + {offset:02x} "
                       f"(page 00 = record {-offset & 0xFF:02x}; time/mode record 00 = page {offset:02x}, "
                       f"fan-slave p00 copy = page {(0x20 + offset) & 0xFF:02x}; {n} matching pages)")
        mask_page = self.pages[dest].get(self.page_of(dest, RECORD_MASK))
        if mask_page is not None and self.mask_reported.get(dest) != mask_page[2]:
            self.mask_reported[dest] = mask_page[2]
            self.masks_seen.append(mask_page[2])
            self.event(f"device mask in page {self.page_of(dest, RECORD_MASK):02x} to {dest:02x}: "
                       f"{mask_page[2]:02x} = addresses {mask_addresses(mask_page[2])}")

    def quiet_change(self, dest: int, page: int) -> bool:
        """Changes that happen all the time and would flood the log."""
        if dest == 0x04 and page == 0x40:
            return True  # byte 9 toggles every ~5 s
        return self.record_of(dest, page) == RECORD_COUNTERS or (dest == 0x02 and page == 0xF0)


class Session:
    """The bus logic, shared by live mode and --replay."""

    def __init__(self, addrs: list[int], send: bool, event, pages_out=None, ack_only: bool = False,
                 poll_reply: bytes | None = None, resume: bool = False) -> None:
        self.resume = resume  # accessory already ticked (host restart): answer polls without waiting for pages
        self.pause_until = 0.0  # test: answer nothing (polls, pages, grants) until this time (ms)
        self.pause_missed = 0
        self.power_on_mode: int | None = None  # armed: wake with mode 0 at power-on, then set this stage (0 = none)
        self.byte_writes = True  # power-on wake/stage as one-byte writes of record 00 byte 9 (17.12.2026); False: full records
        self.t03_reply: bytes | None = None  # test: answer 03 (scan polls and later) with this poll-reply payload
        self.t03_joined = False  # 03 answered once: keep answering/acking until the next mains reset
        self.t03_last_poll = None
        self.power_on_tick = False  # armed: tick EWT-Klappe (record a0) from a power-on scan poll to us
        self.after_on_stage: int | None = None  # stage to set once the clock shows run 1 after the power-on wake
        self.after_silence = False
        self.last_rx = None
        self.last_poll_t = None
        self.slow_polls = 0  # polls to us more than 0.5 s apart (a waiting master, not the scan)
        self.unsolicited: dict | None = None  # test: one data frame without request/grant, see send_unsolicited()
        self.mine = {a: build(0x01, 0x02, bytes((a, 0x10))) for a in addrs}  # poll replies
        if poll_reply is not None:  # --poll-reply: custom reply payload for the single ack-only address
            self.mine = {addrs[0]: build(0x01, 0x02, poll_reply)}
        self.poll_reply = poll_reply
        self.reply_payload = {a: (poll_reply if poll_reply is not None else bytes((a, 0x10))) for a in addrs}
        self.frame_hook = None  # optional callable(frame, now) for every frame (GUI)
        self.write_job: dict | None = None  # one pending write, see request_write()
        self.write_queue: list[dict] = []  # further writes, started one by one after each "sent"
        self.addrs = addrs
        self.ack_only = ack_only  # answer pages only, never polls (accessory ack mode)
        self.send = send
        self.event = event
        self.pages_out = pages_out
        self.frames = Frames()
        self.stats: Counter = Counter()
        self.pages_by: Counter = Counter()
        self.reaction_ms: list[float] = []
        self.tracker = PageTracker(event)
        self.scan_seen: set[int] = set()
        self.state = None  # (mode, run) from the clock frame
        self.last_clock = "-"
        self.clock_payload: bytes | None = None  # last clock broadcast: fault s m h wd d m y mode run (BCD)
        self.fault = 0  # clock frame byte 0: 0 = no fault, else 0x5a + address of the missing device
        self.expected_grant: int | None = None
        self.granted: int | None = None  # destination of the last grant, until its data frame
        self.requests = 0
        self.fan_total = 0
        self.quiet_seconds = 0
        self.clock_total = 0
        self.frames_total = 0
        self.silent_seconds = 0

    def polls_of(self, a: int) -> int:
        return self.stats[f"{a:02x}:01"]

    def request_write(self, writer: int, req_page: int, dest: int, data_page: int, data: bytes, now: float,
                      queue: bool = False) -> None:
        """Queue one write: at the next poll of `writer` set the 0x80 flag with req_page (writer's own
        numbering of the record); on the matching grant send `data` to `dest` at address data_page
        (destination's numbering): 16 bytes = a full record, 1-15 bytes = a short write at that byte
        address, as the fan slave does (01 02 04 28 05). States: pending -> requested -> sent, or failed."""
        if writer not in self.mine or not 1 <= len(data) <= 16:
            raise ValueError("writer must be one of our addresses and data 1-16 bytes")
        job = dict(state="pending", writer=writer, req_page=req_page, dest=dest,
                   data_page=data_page, data=bytes(data), t=now)
        if queue:
            self.write_queue.append(job)
            self.event(f"WRITE queued after the current one: request page {req_page:02x}, then page "
                       f"{data_page:02x} to {dest:02x}: {data.hex(' ')}")
            return
        self.write_queue.clear()
        self.write_job = job
        self.event(f"WRITE queued: as {writer:02x}, request page {req_page:02x}, then page {data_page:02x} "
                   f"to {dest:02x}: {data.hex(' ')}")

    def send_unsolicited(self, mode: str, dest: int, page: int, data: bytes) -> None:
        """Test whether the master takes data without a grant. mode "poll": instead of the next poll
        reply of our address (our own slot, no collision). mode "gap": right after the next clock
        frame, only in standby (about 960 ms idle then); cancelled otherwise."""
        if mode not in ("poll", "gap") or len(data) != 16:
            raise ValueError("mode poll or gap, 16 data bytes")
        self.unsolicited = dict(mode=mode, frame=build(dest, 0x04, bytes((page,)) + data))
        self.event(f"UNSOLICITED queued ({'next poll to us' if mode == 'poll' else 'after the next clock frame'}): "
                   f"{self.unsolicited['frame'].hex(' ')}")

    def pause(self, seconds: float, now: float) -> None:
        """Test the master's tolerance: answer nothing for `seconds`, as if the host were restarting."""
        self.pause_until, self.pause_missed = now + seconds * 1000, 0
        self.event(f"PAUSE: not answering for {seconds:g} s")

    def _drop_queue(self) -> None:
        if self.write_queue:
            self.event(f"WRITE: {len(self.write_queue)} queued write(s) dropped")
            self.write_queue.clear()

    def tick(self, now: float, print_status: bool) -> None:
        """Once per second: status line, write timeouts and the error-093 watchdog."""
        job = self.write_job
        if job and job["state"] in ("pending", "requested") and now - job["t"] > 3000:
            self.event(f"WRITE FAILED: no {'poll' if job['state'] == 'pending' else 'grant'} within 3 s")
            job.update(state="failed", t=now)
            self._drop_queue()
        fan = self.stats["04:01"] + self.stats["05:01"]
        fan_new, self.fan_total = fan - self.fan_total, fan
        clock = self.stats["00:00"]
        clock_new, self.clock_total = clock - self.clock_total, clock
        frames = sum(self.stats.values())
        frames_new, self.frames_total = frames - self.frames_total, frames
        if print_status:
            per = " ".join(f"{a:02x}={self.polls_of(a)}/{self.pages_by[a]}" for a in self.addrs)
            print(f"{now:10.1f} ms  bus: {sum(self.stats.values())} frames, clock {self.last_clock}, "
                  f"polls/pages {per}, fan polls/s {fan_new}, discarded bytes: {self.frames.discarded}",
                  file=sys.stderr, flush=True)
        # A silent bus means the unit is switched off (mains), not stuck.
        if frames_new:
            if self.silent_seconds >= 3:
                self.event(f"bus active again after {self.silent_seconds} s of silence")
            self.silent_seconds = 0
        else:
            self.silent_seconds += 1
            if self.silent_seconds == 3:
                self.event("bus silent for 3 s (unit switched off at the mains?)")
        # Fan modules 04/05 are polled ~20x/s while the unit runs or starts. None for 10 s
        # while the clock broadcast still arrives and says it is not in standby = the 093
        # hang seen on 2026-12-15. Without clock frames the bus is dead (mains off): no warning.
        stuck = not fan_new and clock_new and self.state is not None and self.state[0] != 8
        self.quiet_seconds = self.quiet_seconds + 1 if stuck else 0
        if self.quiet_seconds == 10:
            self.event("WARNING: fan modules 04/05 not polled for 10 s although the unit is not in "
                       "standby - master start-up may be stuck (error 093). Stop, mains reset, dry-run check.")

    def log_page(self, now: float, dest: int, page: int, data: bytes, note: str = "") -> None:
        if self.pages_out:
            self.pages_out.write(f"{now:10.1f} {dest:02x} {page:02x} {data.hex(' ')}{note}\n")

    def feed(self, data: bytes, t_rx: float, now) -> list[tuple[bytes, str]]:
        """Process received bytes; return the replies to send (always computed, sent only with --send)."""
        replies = []
        if self.last_rx is not None and now - self.last_rx > 3000:
            self.after_silence = True  # mains off/on (or converter reconnect)
            if self.t03_reply is not None:  # a mains cycle clears the 03 registration: end the test
                self.event("03 TEST ended by the bus silence (mains off clears the registration): "
                           "03 no longer answered")
                self.t03_reply, self.t03_joined, self.t03_last_poll = None, False, None
            self.last_poll_t = None  # poll gaps count from the first poll after the silence
        self.last_rx = now
        for frame in self.frames.feed(data):
            dest, _, kind = frame[:3]
            payload = frame[3:-1]
            self.stats[f"{dest:02x}:{kind:02x}"] += 1
            if self.frame_hook:
                self.frame_hook(frame, now)
            if dest == 0x03 and self.t03_reply is not None and dest not in self.mine:
                reply = self.frame_03(frame, now)
                if reply:
                    replies.append(reply)
                continue
            if dest in self.mine:
                reply = self.mine_frame(frame, now)
                if reply:
                    replies.append(reply)
                continue
            if kind == 0x00 and dest == 0x00:
                clock = f"{payload[3]:02x}:{payload[2]:02x}:{payload[1]:02x} mode {payload[8]} run {payload[9]}"
                self.clock_payload = bytes(payload)
                if (payload[8], payload[9]) != self.state:
                    self.state = (payload[8], payload[9])
                    self.event(f"clock {clock}")
                self.last_clock = clock
                if payload[0] != self.fault:
                    self.fault = payload[0]
                    self.event(f"fault code {fault_text(payload[0])}")
                if self.after_on_stage and payload[9] == 1 and not (
                        self.write_job and self.write_job["state"] in ("pending", "requested")):
                    stage, self.after_on_stage = self.after_on_stage, None
                    writer = next(iter(self.mine))
                    self.event(f"POWER-ON: running (run 1), setting stage {stage}")
                    if self.byte_writes:  # record 00 byte 9 := stage; the master keeps time and run state
                        self.request_write(writer, own_page(writer, 0x00), 0x01, 0x08, bytes((stage,)), now)
                    else:
                        self.request_write(writer, own_page(writer, 0x00), 0x01, 0x00, mode_record(bytes(payload), stage), now)
                        fan = self.tracker.pages.get(0x04, {}).get(0x00)
                        if fan:
                            self.request_write(writer, own_page(writer, 0x20), 0x01, 0x20, mode_fan_record(fan, stage), now, queue=True)
                job = self.unsolicited
                if job and job["mode"] == "gap":
                    self.unsolicited = None
                    if payload[8] == 8:  # standby: ~960 ms idle after the clock frame
                        self.event(f"UNSOLICITED: after clock frame (standby) -> {job['frame'].hex(' ')}")
                        replies.append((job["frame"], ""))
                    else:
                        self.event(f"UNSOLICITED cancelled: not in standby (clock mode {payload[8]}), "
                                   "the gaps are too short while running")
            elif kind == 0x02 and payload[0] & 0x80:
                self.requests += 1
                flag = payload[0]
                self.expected_grant = (flag & 0x78) << 1
                self.event(f"WRITE REQUEST from {flag & 0x07:02x}: poll reply {payload.hex(' ')} "
                           f"(flag {flag:02x}, expected grant page {self.expected_grant:02x})")
            elif kind == 0x03:
                self.granted = dest
                note = ("" if self.expected_grant in (None, payload[0])
                        else f"  NOTE: request said page {self.expected_grant:02x}")
                self.expected_grant = None
                self.event(f"grant to {dest:02x}: page {payload[0]:02x}, {payload[1]} bytes  ({frame.hex(' ')}){note}")
            elif kind == 0x04:
                self.data_frame(dest, payload, now)
            elif kind == 0x01 and dest not in (0x02, 0x04, 0x05) and dest not in self.scan_seen:
                self.scan_seen.add(dest)
                self.event(f"scan poll to {dest:02x} (no device expected)")
        return replies

    def data_frame(self, dest: int, payload: bytes, now: float) -> None:
        page, data = payload[0], payload[1:]
        if len(data) != 16:  # short write: byte address + 1-15 bytes
            who = self.granted
            self.granted = None
            src = "" if who is None else (" from panel" if who == 0x02 else f" from device {who:02x}")
            self.event(f"SHORT DATA{src} to {dest:02x}: address {page:02x} (record {page & 0xF0:02x} byte "
                       f"{(page & 0x0F) + 1}) := {data.hex(' ')}")
            self.log_page(now, dest, page, data, "  # short write")
            return
        after_grant = self.granted
        self.granted = None
        old = self.tracker.pages.get(dest, {}).get(page)
        first, changed = self.tracker.store(dest, page, data)
        if after_grant is not None:
            who = "panel" if after_grant == 0x02 else f"device {after_grant:02x}"
            self.event(f"DATA from {who} (granted) to {dest:02x}, page {page:02x}: {data.hex(' ')}")
            self.log_page(now, dest, page, data, "  # after grant to %02x" % after_grant)
        elif dest == 0x01:
            self.event(f"data to master, page {page:02x} (no grant seen): {data.hex(' ')}")
            self.log_page(now, dest, page, data, "  # to master")
        elif first:
            self.log_page(now, dest, page, data, "  # first")
        elif changed and not self.tracker.quiet_change(dest, page):
            diff = " ".join(f"{i + 1}:{a:02x}>{b:02x}" for i, (a, b) in enumerate(zip(old, data)) if a != b)
            self.event(f"page {page:02x} to {dest:02x} changed: {diff}")
            self.log_page(now, dest, page, data, "  # changed")

    def arm_03(self, payload: bytes | None) -> None:
        """Test: answer 03 with `payload` (e.g. 03 01 00) from its next (scan) poll on. Once answered,
        03 is registered with the master and must keep answering until the next mains reset."""
        if payload is None and self.t03_joined:
            raise ValueError("03 has answered already: it must keep answering until the next mains reset")
        if payload is not None and (len(payload) not in (2, 3) or payload[0] != 0x03):
            raise ValueError("03 reply: 2 or 3 bytes, first byte 03")
        self.t03_reply = payload
        self.event(f"03 type test {'ARMED: reply ' + payload.hex(' ') if payload else 'disarmed'}")

    def frame_03(self, frame: bytes, now: float) -> tuple[bytes, str] | None:
        kind = frame[2]
        if kind == 0x01:
            n = self.polls_of(0x03)
            gap = None if self.t03_last_poll is None else now - self.t03_last_poll
            self.t03_last_poll = now
            if not self.t03_joined:
                self.event(f"03 TEST: poll 03 answered with {self.t03_reply.hex(' ')} - 03 now registered, "
                           "keep the tool running until the next mains reset")
            elif gap is not None and gap > 500 and (n <= 20 or n % 100 == 0):
                self.event(f"03 TEST: poll 03 #{n} {gap / 1000:.1f} s after the last one - "
                           "03 IS POLLED AFTER THE SCAN")
            self.t03_joined = True
            reply = build(0x01, 0x02, self.t03_reply)
            return reply, (f"poll 03 -> reply {reply.hex(' ')}  (poll #{n})" if n <= 6 or n % 100 == 0 else "")
        if kind == 0x04:
            page, data = frame[3], frame[4:-1]
            self.pages_by[0x03] += 1
            if len(data) == 16:
                self.tracker.store(0x03, page, data)
            self.log_page(now, 0x03, page, data)
            return PAGE_ACK, f"page {page:02x} to 03 -> ack 01 00 0f f0  [{frame[3:-1].hex(' ')}]  (page #{self.pages_by[0x03]})"
        self.event(f"03 TEST: UNEXPECTED frame to 03, not answered: {frame.hex(' ')}")
        return None

    def mine_frame(self, frame: bytes, now: float) -> tuple[bytes, str] | None:
        dest, _, kind = frame[:3]
        d = f"{dest:02x}"
        n = self.polls_of(dest)
        if self.pause_until:
            if now < self.pause_until:
                self.pause_missed += kind == 0x01
                return None
            self.event(f"PAUSE ended: {self.pause_missed} polls to us not answered; answering again")
            self.pause_until = 0.0
        if kind == 0x01 and self.ack_only and self.poll_reply is None:
            if n <= 6 or n % 50 == 0:
                self.event(f"poll {d} #{n}: NOT answered (--ack-only)")
            return None
        if kind == 0x01:
            slow = self.last_poll_t is not None and now - self.last_poll_t > 500
            self.slow_polls += slow
            self.last_poll_t = now
            busy = self.write_job is not None and self.write_job["state"] in ("pending", "requested")
            # after a silence the first polls to us are the fast power-on scan (03, 06, 07, 12-17,
            # polled even with EWT unticked): ask to write record a0 with EWT ticked in it
            if self.after_silence and self.power_on_tick and dest == 0x07 and not slow and not busy:
                self.power_on_tick = False
                data = ewt_record(self.tracker.pages.get(0x02, {}).get(0xA0), True)
                self.event("POWER-ON SCAN: poll to us after a silence, requesting EWT-Klappe tick "
                           "(record a0 byte 1 = 02, up to 3 scan polls)")
                self.request_write(dest, own_page(dest, 0xA0), 0x01, 0xA0, data, now)
                self.write_job.update(tick=True, retries=2)
            job = self.write_job
            if job and job["state"] == "requested" and job.get("retries", 0) > 0 and now - job["t"] < 3000:
                job["retries"] -= 1  # polled again instead of granted: ask again in this reply
                job["state"] = "pending"
                self.event(f"WRITE: poll {d} again without a grant, repeating the request")
            # after a silence, wait for the first poll that is not part of the fast power-on scan
            if self.after_silence and slow:
                self.after_silence = False
                if self.power_on_mode is not None and not (self.write_job and self.write_job["state"] in ("pending", "requested")):
                    stage, self.power_on_mode = self.power_on_mode, None
                    # 16.12.2026: a stage alone left the unit "mode 1, run 0" (fans off); "on" (mode 0) starts
                    # it, but the master then shows mode 0 (panel: off) until a stage is written.
                    self.after_on_stage = stage if 1 <= stage <= 6 else None
                    self.event(f"POWER-ON: first poll after a silence, requesting on (mode 0)"
                               + (f", then stage {stage} after run 1" if self.after_on_stage else ""))
                    if self.byte_writes:  # record 00 byte 9 := 00 (on); time and run byte stay as the master has them
                        self.request_write(dest, own_page(dest, 0x00), 0x01, 0x08, b"\x00", now)
                    else:
                        self.request_write(dest, own_page(dest, 0x00), 0x01, 0x00, mode_record_now(0), now)
        if (kind == 0x01 and self.ack_only and self.pages_by[dest] == 0 and not self.resume
                and self.poll_reply is not None and self.slow_polls >= 3):
            self.resume = True  # the master keeps polling us (start-up wait), not a scan: answer from now on
            self.event(f"poll {d}: the master keeps polling us ({self.slow_polls} slow polls) - answering from now on")
        pending = self.write_job is not None and self.write_job["state"] == "pending"
        # after a silence, polls before the first slow one are the power-on scan (after_silence still set)
        scan = kind == 0x01 and self.after_silence
        if kind == 0x01 and self.ack_only and (scan or (self.pages_by[dest] == 0 and not self.resume)) and not pending:
            # Accessory mode: answer polls only after the master has sent us pages (EWT ticked) or with
            # resume, and never a power-on scan poll: that would join us the scan way (stale registration).
            if n <= 6 or n % 50 == 0:
                self.event(f"poll {d} #{n}: NOT answered " + ("(power-on scan)" if scan else
                                                              "yet (no page received in this session)"))
            return None
        if kind == 0x01 and self.unsolicited and self.unsolicited["mode"] == "poll":
            frame_out = self.unsolicited["frame"]
            self.unsolicited = None
            self.event(f"UNSOLICITED: poll {d} -> data instead of a poll reply: {frame_out.hex(' ')}")
            return frame_out, ""
        job = self.write_job
        if kind == 0x01 and job and job["state"] == "pending":
            payload = self.reply_payload[dest]
            flag = request_flag(dest, job["req_page"])
            reply = build(0x01, 0x02, bytes((flag,)) + payload[1:])
            job.update(state="requested", t=now)
            self.event(f"WRITE: poll {d} -> request {reply.hex(' ')} (page {job['req_page']:02x}), "
                       f"waiting for grant")
            return reply, ""
        if kind == 0x03 and job and job["state"] == "requested":
            if frame[3:5] == bytes((job["req_page"], 0x10)):
                data_frame = build(job["dest"], 0x04, bytes((job["data_page"],)) + job["data"])
                job.update(state="sent", t=now)
                self.event(f"WRITE: grant {frame.hex(' ')} -> data {data_frame.hex(' ')}")
                if job.get("tick") and not self.resume:
                    self.resume = True  # EWT now ticked: we are the accessory, answer its polls
                    self.event("POWER-ON SCAN: EWT-Klappe tick granted and sent - answering 07 polls from now on")
                if self.write_queue:  # next write goes into the next poll reply
                    self.write_job = self.write_queue.pop(0)
                    self.write_job["t"] = now
                return data_frame, ""
            job.update(state="failed", t=now)
            self._drop_queue()
            self.event(f"WRITE FAILED: unexpected grant {frame.hex(' ')}, expected page {job['req_page']:02x}")
            return None
        if kind == 0x01:
            reply = self.mine[dest]
            label = f"poll {d} -> reply {reply.hex(' ')}"
        elif kind == 0x04:
            reply = PAGE_ACK
            page, data = frame[3], frame[4:-1]
            self.pages_by[dest] += 1
            if len(data) == 16:
                self.tracker.store(dest, page, data)
            self.log_page(now, dest, page, data)
            label = f"page {page:02x} to {d} -> ack 01 00 0f f0  [{frame[3:-1].hex(' ')}]"
        else:
            self.event(f"UNEXPECTED frame to {d}, not answered: {frame.hex(' ')}"
                       + ("  <-- GRANT although we never requested one" if kind == 0x03 else ""))
            return None
        if kind == 0x04 or n <= 6 or n % 50 == 0:
            label += f"  (page #{self.pages_by[dest]})" if self.ack_only and kind == 0x04 else f"  (poll #{n})"
            return reply, label
        return reply, ""

    def summary(self) -> None:
        print()
        print("Per address: polls (up to 3 = scan only, more = kept after the scan) / pages")
        for a in self.addrs:
            print(f"  {a:02x}: polls {self.polls_of(a)}, pages {self.pages_by[a]}")
        if self.reaction_ms:
            r = sorted(self.reaction_ms)
            print(f"Host reaction (receive -> send call): median {r[len(r) // 2]:.2f} ms, max {r[-1]:.2f} ms")
        print(f"Discarded bytes: {self.frames.discarded}")
        print(f"Write requests (0x80 flag) seen: {self.requests}")
        for dest, offset in sorted(self.tracker.offset.items()):
            mask = self.tracker.mask_reported.get(dest)
            print(f"  page offset {dest:02x}: page = record + {offset:02x}"
                  + (f", last device mask {mask:02x} = {mask_addresses(mask)}" if mask is not None else ""))
        # The mask copy in a joiner's own dump can predate its registration (06/07: 36 to them,
        # f6 to the panel), so any mask seen counts.
        masks = set(self.tracker.masks_seen)
        for a in self.addrs:
            if a >= 8:
                print(f"  {a:02x}: not in the 8-bit device mask")
            elif masks:
                seen = any(m >> a & 1 for m in masks)
                print(f"  {a:02x} registered by the master (device mask): {'YES' if seen else 'no'}")
        print("Frames by destination:type:", dict(self.stats.most_common()))


def read_recording(path: str):
    """Yield (time in ms from the start, bytes) from a .log, .bin or diagnostics .json file."""
    if path.endswith(".json"):
        chunks = json.load(open(path))["data"]["passive_recording"]["chunks"]
        t0 = None
        for c in chunks:
            t = datetime.datetime.fromisoformat(c["time"]).timestamp() * 1000
            t0 = t if t0 is None else t0
            yield t - t0, bytes.fromhex(c["hex"])
    elif path.endswith(".bin"):
        raw = open(path, "rb").read()
        for i in range(0, len(raw), 64):
            yield i * BYTE_MS, raw[i:i + 64]
    else:
        raw = open(path, "rb").read()
        pos, t0 = 0, None
        while pos + RECORD.size <= len(raw):
            t, n = RECORD.unpack_from(raw, pos)
            pos += RECORD.size
            t0 = t if t0 is None else t0
            yield (t - t0) * 1000, raw[pos:pos + n]
            pos += n


def parse_addrs(ap: argparse.ArgumentParser, text: str) -> list[int]:
    if text == "all":
        return list(SCAN_ADDRS)
    try:
        addrs = sorted({int(a, 16) for a in text.split(",")})
    except ValueError:
        ap.error("--addr: hex addresses, comma separated, e.g. 06,07")
    bad = [a for a in addrs if a not in SCAN_ADDRS]
    if bad:
        ap.error("--addr must be ones the master scans: " + " ".join(f"{a:02x}" for a in SCAN_ADDRS))
    return addrs


CAPTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "captures")


def out_path(out: str) -> str:
    """A bare log name (no folder) goes to captures/ next to this script."""
    if os.path.dirname(out):
        return out
    os.makedirs(CAPTURES, exist_ok=True)
    return os.path.join(CAPTURES, out)


def open_outputs(out: str):
    return open(out + ".log", "xb"), open(out + ".txt", "x"), open(out + ".pages", "x")


def replay(args, addrs: list[int]) -> None:
    if args.out:
        args.out = out_path(args.out)
    ev = open(args.out + ".txt", "x") if args.out else None
    pages = open(args.out + ".pages", "x") if args.out else None
    clock = {"now": 0.0}

    def event(text: str) -> None:
        line = f"{clock['now']:10.1f} ms  {text}"
        print(line, flush=True)
        if ev:
            ev.write(line + "\n")

    session = Session(addrs, False, event, pages, args.ack_only, args.poll_reply_bytes, args.resume)
    event(f"replay of {args.replay} as {','.join(f'{a:02x}' for a in addrs)} (nothing is sent)")
    next_tick = 1000.0
    for t, data in read_recording(args.replay):
        while t >= next_tick:
            clock["now"] = next_tick
            session.tick(next_tick, False)
            next_tick += 1000
        clock["now"] = t
        for _, label in session.feed(data, t, t):
            if label:
                event("would send: " + label)
    session.summary()


def live(args, addrs: list[int]) -> None:
    me = ",".join(f"{a:02x}" for a in addrs)
    args.out = args.out or "join{}_{}_{}".format(
        "_".join(f"{a:02x}" for a in addrs), "send" if args.send else "dry", time.strftime("%Y%m%d-%H%M%S"))
    stop = False

    def on_sigint(*_):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, on_sigint)
    t0 = time.perf_counter()

    def now_ms() -> float:
        return (time.perf_counter() - t0) * 1000

    args.out = out_path(args.out)
    rawlog, ev, pages = open_outputs(args.out)
    with socket.create_connection((args.host, args.port), timeout=5) as sock, rawlog, ev, pages:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.settimeout(0.2)

        def event(text: str) -> None:
            line = f"{now_ms():10.1f} ms  {text}"
            print(line, file=sys.stderr, flush=True)
            ev.write(line + "\n")
            ev.flush()

        session = Session(addrs, args.send, event, pages, args.ack_only, args.poll_reply_bytes, args.resume)
        mode_extra = ""
        if args.ack_only:
            mode_extra = (f", ACK-ONLY + poll reply {session.mine[addrs[0]].hex(' ')}" if args.poll_reply_bytes
                          else ", ACK-ONLY (page acks only, polls never answered)")
        event(f"connected as {me}, mode {'SEND' if args.send else 'DRY RUN (nothing is sent)'}{mode_extra}; "
              f"do standby -> on at the panel now")
        last_status = 0.0
        first = True
        while not stop and (args.seconds is None or now_ms() < args.seconds * 1000):
            if now_ms() - last_status >= 1000:
                last_status = now_ms()
                session.tick(last_status, True)
                rawlog.flush()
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
            for reply, label in session.feed(data, t_rx, now_ms()):
                if args.send:
                    sock.sendall(reply)
                session.reaction_ms.append(now_ms() - t_rx)
                if label:
                    event(("" if args.send else "would send: ") + label
                          + f"  (host reaction {session.reaction_ms[-1]:.2f} ms)")
            pages.flush()

        event(f"stopping; no more replies from {me}")
        session.summary()
        joined = [f"{a:02x}" for a in addrs if session.polls_of(a) > 3]
        if args.send and joined:
            print(f"\nJoined: {' '.join(joined)}. Now: standby -> on at the panel so the master rescans "
                  f"without them, then a mains reset (see CAUTION).")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("host", nargs="?")
    ap.add_argument("port", type=int, nargs="?")
    ap.add_argument("--send", action="store_true", help="really answer on the bus (default: dry run)")
    ap.add_argument("--ack-only", action="store_true",
                    help="accessory ack mode: only ack pages to --addr 06 or 07, never answer polls")
    ap.add_argument("--poll-reply", metavar="HEX",
                    help="with --ack-only: also answer polls with this reply payload, 2 or 3 bytes, first "
                         "byte = the address without flags, e.g. '07 01 00' (sent as 01 03 02 07 01 00 xx)")
    ap.add_argument("--resume", action="store_true",
                    help="with --poll-reply: the accessory is already ticked (restart of this tool), answer "
                         "polls at once instead of waiting for the master's pages")
    ap.add_argument("--seconds", type=float, default=None,
                    help="stop after this many seconds (default: run until Ctrl+C)")
    ap.add_argument("--addr", default="03",
                    help="bus address(es) to join, hex, comma separated, or 'all'; only the scan "
                         "addresses 03 06 07 12-17 are allowed, and 12-17 not with --send (default 03)")
    ap.add_argument("--out", help="log file base name (live default join<addrs>_<send|dry>_<date-time>; "
                                  "replay: no files unless given); existing files are never overwritten")
    ap.add_argument("--replay", metavar="FILE", help="analyse a recording (.log, .bin, .json) offline; sends nothing")
    args = ap.parse_args()
    addrs = parse_addrs(ap, args.addr)
    blocked = [a for a in addrs if a in NO_SEND_ADDRS]
    if args.send and blocked:
        ap.error("--send refuses " + " ".join(f"{a:02x}" for a in blocked) + ": 12-17 are a second device "
                 "group; answering there stalled the master (defroster fault). Dry run or --replay only.")
    if args.ack_only and (len(addrs) != 1 or addrs[0] not in (0x06, 0x07)):
        ap.error("--ack-only needs exactly one accessory address: --addr 07 (EWT-Klappe) or 06 (Heizregister)")
    if args.resume and args.poll_reply is None:
        ap.error("--resume only works together with --ack-only --poll-reply")
    args.poll_reply_bytes = None
    if args.poll_reply is not None:
        if not args.ack_only:
            ap.error("--poll-reply only works together with --ack-only")
        try:
            pr = bytes.fromhex(args.poll_reply)
        except ValueError:
            ap.error("--poll-reply: hex bytes, e.g. '07 01 00'")
        if len(pr) not in (2, 3):
            ap.error("--poll-reply: 2 or 3 bytes (panel style '07 10' or module style '07 01 00')")
        if pr[0] != addrs[0]:
            ap.error(f"--poll-reply: first byte must be the address {addrs[0]:02x} with no flags "
                     "(0x80 would request a write, bits 3-6 a page)")
        args.poll_reply_bytes = pr
    if args.replay and not os.path.exists(args.replay) and os.path.exists(os.path.join(CAPTURES, args.replay)):
        args.replay = os.path.join(CAPTURES, args.replay)  # bare name of a file in captures/
    if args.replay:
        if args.send:
            ap.error("--send cannot be combined with --replay")
        replay(args, addrs)
    else:
        if not args.host or not args.port:
            ap.error("host and port are required (or use --replay FILE)")
        live(args, addrs)


if __name__ == "__main__":
    main()
