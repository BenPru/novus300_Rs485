#!/usr/bin/env python3
"""Measure Novus XOR bus timing through a transparent RS-485/TCP converter. RECEIVE ONLY.

The script never sends anything to the converter or the bus.

Capture (records every TCP chunk with its arrival time):
    python3 novus_timing.py capture 192.168.178.15 4196 --seconds 120 --out timing.log

Analyse a capture again later:
    python3 novus_timing.py analyze timing.log

Transfer Protocol REAL_COM on the converter is detected automatically and decoded with
novus_realcom.py (force with --protocol raw|realcom). Timing then uses the decoded serial
bytes per chunk, so header and escape bytes are not counted as time on the wire.

How the gaps are estimated
--------------------------
A transparent converter forwards serial bytes once the line has been idle for its
"packing interval". Each chunk therefore arrives shortly after its last byte left the
wire. At 9600 baud 8M1 (11 bits) one byte takes ~1.146 ms, so the bus idle time in
front of a chunk is roughly:

    gap = (arrival_now - arrival_previous) - bytes_in_chunk * 1.146 ms

The constant network/converter delay cancels out; its jitter does not, so single
values are noisy (Wi-Fi especially). Gaps shorter than the converter's packing interval
are invisible: such frames arrive merged in one chunk. Set the packing interval to its
minimum on the Waveshare for the most detail.
"""

import argparse
import socket
import statistics
import struct
import sys
import time
from collections import defaultdict
from functools import reduce
from operator import xor

from novus_realcom import RealComDecoder, looks_like_realcom

BYTE_MS = 11 / 9600 * 1000  # 8 data bits + MARK parity + start + stop
RECORD = struct.Struct("<dH")  # arrival time in seconds (float64), chunk length


def capture(host: str, port: int, seconds: float, out: str) -> None:
    with socket.create_connection((host, port), timeout=5) as sock, open(out, "xb") as log:  # never overwrite a capture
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
    print(f"Saved {chunks} chunks to {out}")


def load(path: str) -> list[tuple[float, bytes]]:
    chunks, raw = [], open(path, "rb").read()
    pos = 0
    while pos + RECORD.size <= len(raw):
        t, n = RECORD.unpack_from(raw, pos)
        pos += RECORD.size
        chunks.append((t, raw[pos : pos + n]))
        pos += n
    return chunks


def label(frame: bytes) -> str:
    addr, _, kind = frame[:3]
    payload = frame[3:-1]
    if kind == 0x04 and payload:
        return f"{addr:02x}:04 p{payload[0]:02x}"
    if kind == 0x02 and payload:
        return f"{addr:02x}:02 {payload[:1].hex()}"
    return f"{addr:02x}:{kind:02x}"


def decode(chunks: list[tuple[float, bytes]], protocol: str) -> list[tuple[float, bytes]]:
    """Strip REAL_COM framing if needed; drops chunks that carried no serial data."""
    if protocol == "auto":
        protocol = "realcom" if chunks and looks_like_realcom(chunks[0][1]) else "raw"
    if protocol == "raw":
        print("Protocol: raw (transparent)")
        return chunks
    dec = RealComDecoder()
    out = [(t, d) for t, d in ((t, dec.feed(raw)) for t, raw in chunks) if d]
    st = dec.stats
    mac = st.mac.hex(":") if st.mac else "-"
    print(f"Protocol: REAL_COM - {st.headers} headers, {st.escaped_fa} escaped FA, "
          f"{st.registrations} registration (MAC {mac}), {st.heartbeats} heartbeats, "
          f"{st.unknown} unknown FA sequences"
          + (f" e.g. {', '.join(x.hex(' ') for x in st.unknown_samples)}" if st.unknown else ""))
    return out


def analyze(path: str, protocol: str = "auto") -> None:
    chunks = decode(load(path), protocol)
    if len(chunks) < 2:
        sys.exit("Not enough data.")

    # Per-byte estimated end time on the wire (relative; constant delay ignored).
    stream, times, chunk_gaps, sizes = bytearray(), [], [], []
    prev_t = None
    for t, data in chunks:
        n = len(data)  # serial bytes only; REAL_COM framing is already removed
        sizes.append(n)
        if prev_t is not None:
            chunk_gaps.append((t - prev_t) * 1000 - n * BYTE_MS)
        prev_t = t
        for i in range(n):
            times.append(t * 1000 - (n - 1 - i) * BYTE_MS)
        stream.extend(data)

    # Split into XOR frames: [addr][len][type][payload][xor], XOR of all bytes == 0xFE.
    frames, i = [], 0
    while i + 4 <= len(stream):
        ln = stream[i + 1]
        end = i + ln + 4
        if ln <= 60 and end <= len(stream) and reduce(xor, stream[i:end], 0) == 0xFE:
            frames.append((times[i] - BYTE_MS, times[end - 1], bytes(stream[i:end])))
            i = end
        else:
            i += 1

    duration = chunks[-1][0] - chunks[0][0]
    print(f"Duration {duration:.1f} s, {len(chunks)} chunks, {len(stream)} bytes, {len(frames)} frames")
    print(f"Bus load: {len(stream) * BYTE_MS / (duration * 1000) * 100:.0f} % of 9600 baud")
    print(f"Chunk size: median {statistics.median(sizes)} bytes, max {max(sizes)}")
    if chunk_gaps:
        q = statistics.quantiles(chunk_gaps, n=20)
        print(f"Idle before a chunk (ms): min {min(chunk_gaps):.1f}  p5 {q[0]:.1f}  "
              f"median {statistics.median(chunk_gaps):.1f}  p95 {q[-1]:.1f}  max {max(chunk_gaps):.1f}")

    # Gap after each frame type, keyed by (this frame -> next frame).
    gaps = defaultdict(list)
    for (_, end_a, fa), (start_b, _, fb) in zip(frames, frames[1:]):
        gaps[(label(fa), label(fb))].append(start_b - end_a)

    print("\nIdle time between consecutive frames (ms), most frequent transitions first.")
    print("Values near 0 mean merged in one chunk (gap below the packing interval).")
    print(f"{'after':<12} {'before':<12} {'count':>6} {'min':>7} {'median':>7} {'p90':>7} {'max':>7}")
    for (a, b), values in sorted(gaps.items(), key=lambda kv: -len(kv[1]))[:40]:
        values.sort()
        p90 = values[int(len(values) * 0.9)] if len(values) > 1 else values[0]
        print(f"{a:<12} {b:<12} {len(values):>6} {values[0]:>7.1f} {statistics.median(values):>7.1f} "
              f"{p90:>7.1f} {values[-1]:>7.1f}")

    # Polling cycle: time between successive clock frames (address 00, type 00).
    clocks = [start for start, _, f in frames if f[0] == 0 and f[2] == 0]
    if len(clocks) > 2:
        periods = [b - a for a, b in zip(clocks, clocks[1:])]
        print(f"\nClock frame period (ms): median {statistics.median(periods):.1f}, "
              f"min {min(periods):.1f}, max {max(periods):.1f}")

    # Longest idle windows overall, with the frames around them.
    windows = sorted(
        ((start_b - end_a, label(fa), label(fb)) for (_, end_a, fa), (start_b, _, fb) in zip(frames, frames[1:])),
        reverse=True,
    )[:10]
    print("\nLongest idle windows (ms):")
    for gap, a, b in windows:
        print(f"  {gap:7.1f}  after {a:<12} before {b}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    cap = sub.add_parser("capture", help="record chunk arrival times (receive only), then analyse")
    cap.add_argument("host")
    cap.add_argument("port", type=int)
    cap.add_argument("--seconds", type=float, default=120)
    cap.add_argument("--out", default="novus_timing.log")
    ana = sub.add_parser("analyze", help="analyse an existing timing log")
    ana.add_argument("log")
    for p in (cap, ana):
        p.add_argument("--protocol", choices=("auto", "raw", "realcom"), default="auto",
                       help="converter Transfer Protocol (default: detect)")
    args = parser.parse_args()
    if args.cmd == "capture":
        capture(args.host, args.port, args.seconds, args.out)
        analyze(args.out, args.protocol)
    else:
        analyze(args.log, args.protocol)


if __name__ == "__main__":
    main()
