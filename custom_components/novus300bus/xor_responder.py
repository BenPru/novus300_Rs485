"""Answer the XOR bus as the EWT-Klappe (address 07): the write access of the TFT unit.

A pure state machine without I/O: feed() gets every valid frame with its receive time and
returns the frame to send at once, or None. It is a reduced novus_v1_tool/novus_bus.Session
(tested on the unit 15.-17.12.2026), playing only the accessory at 07:

- The master polls 07 only while EWT-Klappe is ticked at the panel (and three times in the
  power-on scan). Polls are answered with 07 01 00, pages to 07 are acked with 01 00 0f f0.
- Never answered: the power-on scan (3 polls to 07 about 19 ms apart; answering them joins 07
  the scan way, which ended in a stale registration and fault 093), any other address, and
  anything before the master has shown that EWT-Klappe is ticked: a page to 07, or three polls
  to 07 that are not scan polls (the master waits for 07 once a second at start-up and after
  a host restart; fault 97 only after 11 misses).
- A write is one job: the next poll reply carries the request flag
  0x80 | ((page >> 1) & 0x78) | 07, the master grants with 07 02 03 <page> 10, and the data
  frame goes to the master (01) at once. <page> is 07's own numbering of the record:
  (record + 0x60) & 0xff. The data is a full record (16 bytes, at the record) or a short write
  (1-15 bytes, at the byte address record + byte - 1), e.g. 01 02 04 08 0m = mode m.
  If the master polls 07 again without a grant (another client's reply came first, e.g. the
  keep-alive while it hands back), the request is repeated, for up to WRITE_TIMEOUT seconds.

Times are in seconds (monotonic); the tests run on virtual time.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from functools import reduce
from operator import xor

ADDRESS = 0x07
MASTER = 0x01
POLL = 0x01
GRANT = 0x03
DATA = 0x04
REQUEST_FLAG = 0x80

SILENCE = 3.0  # no frame for this long: mains off (or reconnect); a power-on scan follows
SCAN_GAP = 0.06  # scan polls to 07 come 19 ms apart; answered polls about 135 ms, waiting ~1 s
JOIN_POLLS = 3  # non-scan polls to 07 that show EWT-Klappe is ticked
WRITE_TIMEOUT = 8.0  # the keep-alive keeps answering up to 5 s after a host comes back


# The writes Home Assistant may make: (record, first byte) -> (length, allowed values, what).
# Only writes proven from 07 on the unit (16./17.12.2026); more after their live tests.
XOR_WRITES: dict[tuple[int, int], tuple[int, frozenset[int], str]] = {
    (0x00, 9): (1, frozenset({0, 1, 2, 3, 4, 5, 6, 8}), "mode (0 on, 1-3 levels, 4 boost, 5 away, 6 auto, 8 standby)"),
    (0x40, 1): (1, frozenset(range(150, 256)), "bypass upper threshold, 0.1 degC (low byte; 15.0-25.5)"),
    # Record 30 = fan slave page 10 (live test 17.12.2026, byte 1 54 -> 55 -> 54 %; bytes 2, 3,
    # 10, 11 by the same mechanism). Grids as in the CRC16 settings dialog.
    (0x30, 1): (1, frozenset(range(17, 101)), "fan level 1 supply %"),
    (0x30, 2): (1, frozenset(range(17, 101)), "fan level 2 supply %"),
    (0x30, 3): (1, frozenset(range(17, 101)), "fan level 3 supply %"),
    (0x30, 10): (1, frozenset(range(5, 121, 5)), "boost duration, minutes"),
    (0x30, 11): (1, frozenset({15, 30, 45}), "away duration, minutes per hour"),
    # Record 20 byte 4 bit 0 = filter reset (live test 17.12.2026: 90 days, counter cleared;
    # the master acts on the bit and keeps 00 in the record).
    (0x20, 4): (1, frozenset({0x01}), "filter reset"),
}
# Record 30 bytes 4-5, 6-7, 8-9: fan imbalance of levels 1-3, signed int16 little-endian, whole
# percent (panel-matched: 8/14/14 % = 08 00 0e 00 0e 00). Written only as the full record 30,
# built from the newest copy of the record; see settings_record. Not yet live-tested from 07.
SETTINGS_RECORD = 0x30
IMBALANCE_BYTES = (4, 6, 8)
IMBALANCE_RANGE = range(-50, 51)
# Setting the clock (live test 17.12.2026): the full record 00 with byte 1 = 01, as the panel
# writes it; see clock_record. The master passes it to the panel unchanged.
CLOCK_RECORD = 0x00
# Unticking EWT-Klappe from 07 (16.12.2026, 1524 s): the full record a0 as the master has it,
# with byte 1 = 00 (request 87 01 00, grant 00 10, data 01 11 04 a0 00 32 ...); see untick_record.
EWT_RECORD = 0xA0


def untick_record(current: bytes) -> bytes:
    """Record a0 with EWT-Klappe unticked; raise ValueError unless it is ticked now."""
    if len(current) != 16 or current[0] != 0x02:
        raise ValueError(f"record a0 does not show EWT-Klappe ticked: {current.hex(' ')}")
    return b"\x00" + bytes(current[1:])


def build(dest: int, kind: int, payload: bytes = b"") -> bytes:
    """[dest][len][kind][payload][XOR], the XOR over the whole frame being fe."""
    frame = bytes((dest, len(payload), kind)) + bytes(payload)
    return frame + bytes((reduce(xor, frame, 0xFE),))


POLL_REPLY = build(MASTER, 0x02, bytes((ADDRESS, 0x01, 0x00)))  # 01 03 02 07 01 00 f8
PAGE_ACK = build(MASTER, 0x0F)  # 01 00 0f f0


def clock_record(moment, mode: int, run: int) -> bytes:
    """Record 00 that sets the clock: 01, s m h weekday (Monday 0) d m y in binary, mode, run.

    Mode and run must be the unit's current ones (clock frame bytes 8 and 9).
    """
    return bytes((
        0x01, moment.second, moment.minute, moment.hour, moment.weekday(),
        moment.day, moment.month, moment.year % 100, mode, run,
    )) + bytes(6)


def settings_record(current: bytes, changes: dict[int, int]) -> bytes:
    """Record 30 with `changes` (record byte -> value) applied; raise ValueError otherwise.

    One-byte settings must pass the XOR_WRITES whitelist; an imbalance byte (4, 6, 8) takes
    -50..50 and is written as int16 LE with the following byte. Every other byte stays as in
    `current`, the newest copy of record 30 (fan slave page 10 or the master's panel copy).
    """
    if len(current) != 16:
        raise ValueError(f"record 30 has 16 bytes, not {len(current)}")
    if not all(17 <= current[byte - 1] <= 100 for byte in (1, 2, 3)):
        raise ValueError(f"record 30 does not look like the fan settings: {current.hex(' ')}")
    record = bytearray(current)
    for byte, value in changes.items():
        if byte in IMBALANCE_BYTES:
            if isinstance(value, bool) or value not in IMBALANCE_RANGE:
                raise ValueError(f"fan imbalance {value} not allowed (-50 to 50 %)")
            record[byte - 1 : byte + 1] = int(value).to_bytes(2, "little", signed=True)
        else:
            check_write(SETTINGS_RECORD, byte, bytes((value,)))
            record[byte - 1] = value
    return bytes(record)


def check_write(record: int, byte: int, data: bytes) -> str:
    """Return what a whitelisted write does; raise ValueError for any other write."""
    spec = XOR_WRITES.get((record, byte))
    if spec is None:
        raise ValueError(f"writing record {record:02x} byte {byte} is not supported")
    length, allowed, what = spec
    if len(data) != length or any(value not in allowed for value in data):
        raise ValueError(f"value {data.hex(' ')} not allowed for {what}")
    return what


def write_frames(record: int, byte: int, data: bytes) -> tuple[bytes, bytes]:
    """The poll reply with the request and the data frame such a write sends."""
    request = build(MASTER, 0x02, bytes((request_flag(request_page(record)), 0x01, 0x00)))
    return request, build(MASTER, DATA, bytes((record + byte - 1,)) + bytes(data))


def request_page(record: int) -> int:
    """07's numbering of a master record (16.12.2026: record 00 -> 60, 40 -> a0)."""
    return (record + 0x60) & 0xFF


def request_flag(page: int) -> int:
    """Poll reply byte 0 that asks to write `page`."""
    return REQUEST_FLAG | ((page >> 1) & 0x78) | ADDRESS


def granted_page(flag: int) -> int:
    """The page the master grants for a request flag (the inverse of request_flag)."""
    return (flag & 0x78) << 1


@dataclass
class WriteJob:
    """One write: pending -> requested -> sent, or failed (with a reason)."""

    record: int
    address: int  # data address in the master's numbering: the record, or record + byte - 1
    data: bytes
    created: float
    state: str = "pending"
    tries: int = 0
    reason: str = ""
    sent_at: float | None = None
    frame: bytes = field(default=b"", repr=False)
    # Called at the grant (reader thread) to build the data then, e.g. the current time.
    refresh: Callable[[], bytes] | None = field(default=None, repr=False)

    @property
    def page(self) -> int:
        return request_page(self.record)

    @property
    def done(self) -> bool:
        return self.state in ("sent", "failed")


class XorResponder:
    """The accessory at 07: answers polls and pages, carries one write at a time."""

    def __init__(self, resume: bool = False) -> None:
        # resume: EWT-Klappe known to be ticked (e.g. pages to 07 seen just before a restart).
        self.joined = resume
        self.join_reason = "resume" if resume else ""
        self.job: WriteJob | None = None
        self.last_frame_at: float | None = None
        self.last_poll_at: float | None = None
        self.wait_polls = 0  # non-scan polls to 07 since the last silence
        self.stats = {"polls": 0, "answered": 0, "scan_polls": 0, "pages": 0, "grants": 0, "writes": 0}
        self.last_sent: tuple[bytes, float] | None = None

    # -- writes ---------------------------------------------------------------------------

    def request_write(
        self, record: int, data: bytes, now: float, byte: int | None = None,
        refresh: Callable[[], bytes] | None = None,
    ) -> WriteJob:
        """Queue a write of a full record (byte None, 16 bytes) or of `data` from `byte` (1-16).

        Raises ValueError for a malformed write or while another write is still running.
        """
        if self.job is not None and not self.job.done:
            raise ValueError("another write is still running")
        if record & 0x0F or not 0 <= record <= 0xF0:
            raise ValueError(f"not a record: {record:#x}")
        if byte is None:
            if len(data) != 16:
                raise ValueError("a full record has 16 bytes")
            address = record
        else:
            if not 1 <= byte <= 16 or not 1 <= len(data) <= 16 - byte + 1 or len(data) > 15:
                raise ValueError("a short write is 1-15 bytes inside the record")
            address = record + byte - 1
        self.job = WriteJob(record, address, bytes(data), now, refresh=refresh)
        return self.job

    def tick(self, now: float) -> WriteJob | None:
        """Fail a write that got no grant in time; return it when it just failed."""
        job = self.job
        if job is not None and not job.done and now - job.created > WRITE_TIMEOUT:
            job.state = "failed"
            job.reason = (
                "07 not polled (EWT-Klappe ticked? unit in standby?)" if job.tries == 0
                else f"no grant after {job.tries} requests"
            )
            return job
        return None

    # -- frames ---------------------------------------------------------------------------

    def feed(self, frame: bytes, now: float) -> bytes | None:
        """Process one valid frame; return the frame to send at once, or None."""
        if self.last_frame_at is not None and now - self.last_frame_at > SILENCE:
            # Mains cycle (or reconnect): a power-on scan follows; join again afterwards.
            self.joined, self.join_reason = False, ""
            self.last_poll_at = None
            self.wait_polls = 0
        self.last_frame_at = now
        dest, _, kind = frame[:3]
        if dest != ADDRESS:
            return None
        reply = self._frame_to_us(kind, frame[3:-1], now)
        if reply is not None:
            self.last_sent = (reply, now)
        return reply

    def _frame_to_us(self, kind: int, payload: bytes, now: float) -> bytes | None:
        if kind == POLL:
            return self._poll(now)
        if kind == DATA:
            self.stats["pages"] += 1
            if not self.joined:
                self.joined, self.join_reason = True, "page to 07"
            return PAGE_ACK
        if kind == GRANT:
            return self._grant(payload, now)
        return None

    def _poll(self, now: float) -> bytes | None:
        self.stats["polls"] += 1
        previous, self.last_poll_at = self.last_poll_at, now
        if previous is None or now - previous < SCAN_GAP:
            # The first poll we see may start a scan, and scan polls follow 19 ms apart:
            # never answer them (one unanswered poll otherwise costs ~1 s, no fault).
            self.stats["scan_polls"] += 1
            return None
        if not self.joined:
            self.wait_polls += 1
            if self.wait_polls < JOIN_POLLS:
                return None
            self.joined, self.join_reason = True, f"{JOIN_POLLS} polls to 07 outside the scan"
        self.stats["answered"] += 1
        job = self.job
        if job is not None and job.state in ("pending", "requested"):
            # The first request, or a poll instead of the grant (our request was not seen,
            # e.g. the keep-alive answered first while it hands back): ask (again).
            job.state = "requested"
            job.tries += 1
            return build(MASTER, 0x02, bytes((request_flag(job.page), 0x01, 0x00)))
        return POLL_REPLY

    def _grant(self, payload: bytes, now: float) -> bytes | None:
        self.stats["grants"] += 1
        job = self.job
        if job is None or job.state != "requested":
            return None  # never send data we were not asked for
        if payload != bytes((job.page, 0x10)):
            job.state, job.reason = "failed", f"unexpected grant {payload.hex(' ')}"
            return None
        if job.refresh is not None:
            try:
                data = bytes(job.refresh())
            except Exception as err:  # noqa: BLE001 - never let the reader thread die
                data, job.reason = b"", f"refresh failed: {err}"
            if len(data) != len(job.data):
                job.state = "failed"
                job.reason = job.reason or "refresh changed the length"
                return None
            job.data = data
        job.frame = build(MASTER, DATA, bytes((job.address,)) + job.data)
        job.state, job.sent_at = "sent", now
        self.stats["writes"] += 1
        return job.frame

    def diagnostics(self) -> dict:
        job = self.job
        return {
            "joined": self.joined,
            "join_reason": self.join_reason,
            **self.stats,
            "write": None if job is None else {
                "record": f"{job.record:02x}",
                "address": f"{job.address:02x}",
                "data": job.data.hex(" "),
                "state": job.state,
                "tries": job.tries,
                "reason": job.reason,
            },
        }
