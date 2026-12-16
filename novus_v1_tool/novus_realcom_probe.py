#!/usr/bin/env python3
"""Show what the converter adds to the TCP stream in REAL_COM mode. RECEIVE ONLY.

The script never sends a single byte to the converter or the bus.

Capture (same log format as novus_timing.py, so both scripts can read it):
    python3 novus_realcom_probe.py capture 192.168.178.15 4196 --seconds 60 --out realcom.log

Analyse a log, optionally next to a baseline from the transparent mode:
    python3 novus_realcom_probe.py analyze realcom.log --baseline parity_none.log

What it reports
---------------
* the first bytes after connecting (a REAL_COM greeting/registration would show here)
* how many valid Novus XOR frames are found, and which bytes do NOT belong to a frame
  ("junk"), grouped by content and by position (chunk start, mid-chunk, chunk end)
* counts of the suspected REAL_COM / VirCom patterns: FA xx xx headers, lone 00 bytes,
  and the MARK/SPACE markers FC D6 E9 00 / FC D6 E9 01
* frame counts after stripping each suspected pattern, so you can see which
  hypothesis turns the stream back into clean Novus frames
"""

import argparse
import re
import socket
import struct
import sys
import time
from collections import Counter
from functools import reduce
from operator import xor

RECORD = struct.Struct("<dH")  # arrival time in seconds (float64), chunk length
MARKER = re.compile(rb"\xfc\xd6\xe9[\x00\x01]")


def capture(host: str, port: int, seconds: float, out: str) -> None:
    with socket.create_connection((host, port), timeout=5) as sock, open(out, "wb") as log:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.settimeout(0.5)
        start = time.perf_counter()
        chunks = 0
        print(f"Receiving from {host}:{port} for {seconds:.0f} s (receive only) ...")
        while time.perf_counter() - start < seconds:
            try:
                data = sock.recv(4096)
            except socket.timeout:
                continue
            now = time.perf_counter() - start
            if not data:
                print("Connection closed by the converter.")
                break
            log.write(RECORD.pack(now, len(data)) + data)
            chunks += 1
    print(f"Saved {chunks} chunks to {out}\n")


def load(path: str) -> list[tuple[float, bytes]]:
    chunks, raw = [], open(path, "rb").read()
    pos = 0
    while pos + RECORD.size <= len(raw):
        t, n = RECORD.unpack_from(raw, pos)
        pos += RECORD.size
        chunks.append((t, raw[pos : pos + n]))
        pos += n
    return chunks


def split_frames(stream: bytes) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """Return (frames, junk) as lists of (start, end) offsets into the stream."""
    frames, junk, i, junk_start = [], [], 0, None
    while i < len(stream):
        if i + 4 <= len(stream):
            ln = stream[i + 1]
            end = i + ln + 4
            if ln <= 60 and end <= len(stream) and reduce(xor, stream[i:end], 0) == 0xFE:
                if junk_start is not None:
                    junk.append((junk_start, i))
                    junk_start = None
                frames.append((i, end))
                i = end
                continue
        if junk_start is None:
            junk_start = i
        i += 1
    if junk_start is not None:
        junk.append((junk_start, len(stream)))
    return frames, junk


def strip_fa_header(chunks: list[bytes]) -> bytes:
    """Hypothesis: every chunk that starts with FA carries a 3-byte header (FA 01 01)."""
    return b"".join(c[3:] if c[:1] == b"\xfa" and len(c) >= 3 else c for c in chunks)


def strip_lone_zero(chunks: list[bytes]) -> bytes:
    """Hypothesis: a chunk consisting only of 00 is a heartbeat."""
    return b"".join(c for c in chunks if c != b"\x00")


REGISTRATION = re.compile(rb"\xfa\x07\x13\x02\xfa\x02.{6}\xfa\xff", re.S)


def realcom_decode(stream: bytes) -> bytes:
    """Decode as observed on firmware V1.523 in REAL_COM mode (2026-12-15):
    FA 07 13 02 FA 02 <MAC6> FA FF = registration on connect, FA 01 01 = data header
    in front of every TCP chunk, FA 00 = one literal FA data byte."""
    s, out, i = REGISTRATION.sub(b"", stream), bytearray(), 0
    while i < len(s):
        if s[i] == 0xFA and i + 1 < len(s):
            if s[i + 1] == 0x00:
                out.append(0xFA)
                i += 2
                continue
            if s[i + 1] == 0x01 and i + 2 < len(s) and s[i + 2] == 0x01:
                i += 3
                continue
        out.append(s[i])
        i += 1
    return bytes(out)


def report(path: str, show: int) -> dict:
    chunks = load(path)
    if not chunks:
        sys.exit(f"{path}: no data.")
    datas = [d for _, d in chunks]
    stream = b"".join(datas)

    # Map stream offset -> (chunk index, offset in chunk) to classify junk positions.
    bounds, pos = [], 0
    for d in datas:
        bounds.append((pos, pos + len(d)))
        pos += len(d)
    starts = {s for s, _ in bounds}
    ends = {e for _, e in bounds}

    frames, junk = split_frames(stream)
    framed = sum(e - s for s, e in frames)
    duration = chunks[-1][0] - chunks[0][0]

    print(f"== {path}")
    print(f"Duration {duration:.1f} s, {len(chunks)} chunks, {len(stream)} bytes, "
          f"{len(frames)} XOR frames, {len(stream) - framed} bytes outside frames "
          f"({(len(stream) - framed) / max(len(stream), 1) * 100:.2f} %)")
    print(f"First 48 bytes after connect: {stream[:48].hex(' ')}")
    print(f"First chunk ({chunks[0][0] * 1000:.0f} ms): {datas[0][:48].hex(' ')}")

    # Patterns.
    first_bytes = Counter(d[0] for d in datas)
    lone_zero = sum(1 for d in datas if d == b"\x00")
    markers = Counter(m.group() for m in MARKER.finditer(stream))
    fa_start = Counter(d[:3] for d in datas if d[:1] == b"\xfa")
    top_fa = ", ".join(k.hex(" ") + f" x{v}" for k, v in fa_start.most_common(5))
    print(f"Chunks starting with FA: {sum(fa_start.values())}" + (f"  (top: {top_fa})" if fa_start else ""))
    print(f"Chunks that are a single 00 byte: {lone_zero}")
    mark, space = markers.get(b"\xfc\xd6\xe9\x01", 0), markers.get(b"\xfc\xd6\xe9\x00", 0)
    print(f"Marker FC D6 E9 01 (MARK): {mark}, FC D6 E9 00 (SPACE): {space}")
    print(f"Most common first byte of a chunk: "
          + ", ".join(f"{b:02x} x{n}" for b, n in first_bytes.most_common(6)))

    # Junk grouped by content and position.
    groups = Counter()
    where = Counter()
    for s, e in junk:
        key = stream[s:e][:16]
        groups[key] += 1
        pos_label = ("chunk start" if s in starts else "mid") + "/" + ("chunk end" if e in ends else "mid")
        where[pos_label] += 1
    if junk:
        print(f"\nBytes outside frames: {len(junk)} runs. Position (start/end): "
              + ", ".join(f"{k} x{v}" for k, v in where.most_common()))
        print("Most common runs (first 16 bytes shown):")
        for key, n in groups.most_common(show):
            print(f"  x{n:<5} {key.hex(' ')}")

    # Hypotheses.
    print("\nXOR frames found after stripping a suspected pattern:")
    hyps = {
        "nothing stripped": stream,
        "FC D6 E9 00/01 removed": MARKER.sub(b"", stream),
        "FA + 2 bytes at chunk start removed": strip_fa_header(datas),
        "single-00 chunks removed": strip_lone_zero(datas),
        "all three": MARKER.sub(b"", strip_fa_header([d for d in datas if d != b"\x00"])),
        "REAL_COM decode (FA 01 01, FA 00, reg)": realcom_decode(stream),
    }
    result = {}
    for name, s in hyps.items():
        f, j = split_frames(s)
        outside = len(s) - sum(e - b for b, e in f)
        result[name] = (len(f), outside)
        print(f"  {name:<38} {len(f):>7} frames, {outside:>6} bytes outside frames")
    print()
    return {"frames_per_s": len(frames) / max(duration, 1e-9)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    cap = sub.add_parser("capture", help="record the stream (receive only), then analyse")
    cap.add_argument("host")
    cap.add_argument("port", type=int)
    cap.add_argument("--seconds", type=float, default=60)
    cap.add_argument("--out", default="realcom.log")
    cap.add_argument("--baseline", help="earlier log from transparent mode to compare against")
    ana = sub.add_parser("analyze", help="analyse an existing log")
    ana.add_argument("log")
    ana.add_argument("--baseline", help="earlier log from transparent mode to compare against")
    for p in (cap, ana):
        p.add_argument("--show", type=int, default=15, help="how many junk groups to list")
    args = parser.parse_args()

    if args.cmd == "capture":
        capture(args.host, args.port, args.seconds, args.out)
        log = args.out
    else:
        log = args.log
    if args.baseline:
        base = report(args.baseline, args.show)
    now = report(log, args.show)
    if args.baseline:
        print(f"Frames per second: baseline {base['frames_per_s']:.1f}, this log {now['frames_per_s']:.1f}")


if __name__ == "__main__":
    main()
