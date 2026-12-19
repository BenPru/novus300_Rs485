"""Streaming decoder for the ZLAN / Waveshare REAL_COM protocol (device -> network).

Standard library only, no Home Assistant imports. The same file is used by the
capture scripts in novus_v1_tool/ (novus_v1_tool/novus_realcom.py), so keep both copies equal.

Observed on a Waveshare RS485 TO POE ETH (B), firmware V1.523, Transfer Protocol =
REAL_COM, TCP server (captured 2026-12-15):

    FA 07 13 02 FA 02 <MAC 6 bytes> FA FF   registration, once after connecting
    FA 01 01                                header in front of every TCP chunk
    FA 00                                   one literal data byte FA
    00 (a chunk of exactly one byte)        heartbeat (VirCom drops these; not seen yet)

Everything else is serial data. TCP may split any of these sequences across two
reads, so the decoder keeps an incomplete tail and finishes it with the next feed().

Not covered: the network -> device direction (writes). Whether a literal FA must be
escaped there is still untested.
"""

from __future__ import annotations

from dataclasses import dataclass, field

ESC = 0xFA
REG_PREFIX = b"\xfa\x07\x13\x02\xfa\x02"
REG_LEN = 14  # FA 07 13 02 FA 02 <MAC6> FA FF


@dataclass
class RealComStats:
    headers: int = 0
    escaped_fa: int = 0
    registrations: int = 0
    heartbeats: int = 0
    unknown: int = 0  # FA followed by something unrecognised (passed through as data)
    mac: bytes | None = None
    unknown_samples: list[bytes] = field(default_factory=list)


class RealComDecoder:
    """Feed raw TCP reads in, get serial bytes out."""

    def __init__(self, drop_heartbeats: bool = True) -> None:
        # A heartbeat is recognised as a read of exactly one 00 byte, as VirCom does.
        # The device always sends data with an FA 01 01 header, so that read can't be
        # data, unless the network split a segment there. Tests that re-chunk a
        # stream at random must therefore pass drop_heartbeats=False.
        self._drop_heartbeats = drop_heartbeats
        self._tail = b""
        self.stats = RealComStats()

    def feed(self, data: bytes) -> bytes:
        if self._drop_heartbeats and not self._tail and data == b"\x00":
            self.stats.heartbeats += 1
            return b""
        buf = self._tail + data
        self._tail = b""
        out = bytearray()
        i, n = 0, len(buf)
        while i < n:
            b = buf[i]
            if b != ESC:
                # Copy a run of plain bytes in one go.
                j = buf.find(b"\xfa", i)
                if j < 0:
                    j = n
                out += buf[i:j]
                i = j
                continue
            if i + 1 >= n:
                self._tail = buf[i:]
                break
            cmd = buf[i + 1]
            if cmd == 0x00:
                out.append(ESC)
                self.stats.escaped_fa += 1
                i += 2
            elif cmd == 0x01:
                if i + 2 >= n:
                    self._tail = buf[i:]
                    break
                if buf[i + 2] == 0x01:
                    self.stats.headers += 1
                    i += 3
                else:
                    i = self._unknown(buf, i, out)
            elif cmd == 0x07:
                if i + REG_LEN > n and REG_PREFIX.startswith(buf[i : i + 6]):
                    self._tail = buf[i:]
                    break
                if buf[i : i + 6] == REG_PREFIX and buf[i + 12 : i + 14] == b"\xfa\xff":
                    self.stats.registrations += 1
                    self.stats.mac = bytes(buf[i + 6 : i + 12])
                    i += REG_LEN
                else:
                    i = self._unknown(buf, i, out)
            else:
                i = self._unknown(buf, i, out)
        return bytes(out)

    def _unknown(self, buf: bytes, i: int, out: bytearray) -> int:
        self.stats.unknown += 1
        if len(self.stats.unknown_samples) < 10:
            self.stats.unknown_samples.append(bytes(buf[i : i + 4]))
        out.append(ESC)
        return i + 1


def looks_like_realcom(first_chunk: bytes) -> bool:
    """True if a stream's first TCP read is REAL_COM framed."""
    # Three bytes decide it: registration (FA 07 13 ...) or data header (FA 01 01).
    return first_chunk[:3] in (REG_PREFIX[:3], b"\xfa\x01\x01")


class TransportDecoder:
    """Detect REAL_COM from the first bytes of a connection, then decode if needed.

    Use one instance per TCP connection. Raw (transparent) streams pass through
    unchanged. Reads may be any size, as with pyserial's socket:// handler, so
    heartbeat detection by read size is off here.
    """

    def __init__(self) -> None:
        self.realcom: bool | None = None  # None until the first bytes decided it
        self._pending = b""
        self._decoder = RealComDecoder(drop_heartbeats=False)

    @property
    def stats(self) -> RealComStats:
        return self._decoder.stats

    def feed(self, data: bytes) -> bytes:
        if self.realcom is None:
            self._pending += data
            if self._pending[:1] == b"\xfa" and len(self._pending) < 3:
                return b""
            self.realcom = looks_like_realcom(self._pending)
            data, self._pending = self._pending, b""
        return self._decoder.feed(data) if self.realcom else data
