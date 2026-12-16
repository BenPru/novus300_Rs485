#!/usr/bin/env python3
"""Probe a Waveshare RS-485/TCP stream with the novus300bus integration's own parser.

Usage:
    git clone https://github.com/BenPru/novus300_Rs485.git
    python3 novus_probe.py ./novus300_Rs485 192.168.178.15 4196 [seconds]

Stop Home Assistant's connection first (disable the integration) so only this
client talks to the Waveshare.
"""

import importlib.util
import socket
import sys
import time
from collections import Counter
from pathlib import Path

repo, host, port = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])
seconds = int(sys.argv[4]) if len(sys.argv) > 4 else 60

spec = importlib.util.spec_from_file_location(
    "novus_protocol", repo / "custom_components/novus300bus/protocol.py"
)
protocol = importlib.util.module_from_spec(spec)
spec.loader.exec_module(protocol)

raw = bytearray()
with socket.create_connection((host, port), timeout=5) as sock:
    sock.settimeout(1)
    end = time.time() + seconds
    print(f"Reading {host}:{port} for {seconds}s ...")
    while time.time() < end:
        try:
            chunk = sock.recv(4096)
        except socket.timeout:
            continue
        if not chunk:
            break
        raw.extend(chunk)

print(f"\nReceived {len(raw)} bytes")
print("First 64 bytes:", raw[:64].hex(" "))
print("Most common bytes:", [(f"{b:02x}", n) for b, n in Counter(raw).most_common(8)])

# Count CRC16-valid frames the way the parser sees them.
valid = Counter()
for i in range(len(raw) - 6):
    if not 0x80 <= raw[i + 2] <= 0x87:
        continue
    length = (raw[i + 3] & 0x7F) + 6
    frame = bytes(raw[i : i + length])
    if len(frame) == length and length <= 70:
        cand = b"\x01" + frame[1:] if frame[0] == 0 else frame
        if protocol._frame_is_valid(cand):
            valid[f"{frame[0]:02x} {frame[1]:02x} cmd {frame[2]:02x}"] += 1
print("CRC16-valid frames (addr slot cmd: count):", dict(valid) or "NONE")

for dynamic in (False, True):
    parser = protocol.NovusFrameParser(dynamic_bus_addresses=dynamic)
    merged = {}
    for reading in parser.feed(bytes(raw)):
        merged.update(reading)
    print(f"\nDecoded values (dynamic_bus_addresses={dynamic}): {len(merged)}")
    for key in sorted(merged)[:40]:
        print(f"  {key} = {merged[key]}")
