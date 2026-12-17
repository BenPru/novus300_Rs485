"""Replay every local XOR recording through the integration's decoder.

The recordings are not in Git. They are read from NOVUS_CAPTURES (directories separated
by os.pathsep) or from novus_v1_tool/captures; without them these tests are skipped.

- `*.log`: novus_bus.py / novus_timing.py records (<d time><H length><bytes>), TFT unit
- `*.bin`: raw byte stream, TFT unit
- `*.json`: Home Assistant diagnostics with a passive recording or the raw bus log;
  files in a folder named `issue10` are from the LED unit of issue #10, all others from
  the TFT unit.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import struct
import unittest

from custom_components.novus300bus.realcom import TransportDecoder
from custom_components.novus300bus.xor_protocol import (
    FAN_STAGES,
    OPERATING_MODES,
    PANEL_LED,
    PANEL_TFT,
    TFT_MODES,
    NovusXorParser,
)

ROOT = Path(__file__).resolve().parents[1]
LED_FOLDERS = {"issue10"}
RECORD = struct.Struct("<dH")
YEAR = 365 * 86400


def capture_dirs() -> list[Path]:
    configured = os.environ.get("NOVUS_CAPTURES")
    if configured:
        return [Path(p) for p in configured.split(os.pathsep) if p]
    return [ROOT / "novus_v1_tool" / "captures"]


def recordings() -> list[Path]:
    found = []
    for directory in capture_dirs():
        if directory.is_dir():
            found += [
                p for p in sorted(directory.rglob("*"))
                if p.suffix in (".log", ".bin", ".json") and p.is_file()
            ]
    return found


def chunks(path: Path):
    """Yield the received byte chunks of one recording."""
    if path.suffix == ".json":
        data = json.loads(path.read_text())["data"]
        stored = (data.get("passive_recording") or {}).get("chunks") or (
            data.get("raw_bus_log") or {}
        ).get("chunks", [])
        for chunk in stored:
            yield bytes.fromhex(chunk["hex"])
    elif path.suffix == ".bin":
        yield path.read_bytes()
    else:
        raw, pos = path.read_bytes(), 0
        while pos + RECORD.size <= len(raw):
            _, size = RECORD.unpack_from(raw, pos)
            pos += RECORD.size
            yield raw[pos : pos + size]
            pos += size


def expected_panel(path: Path) -> str:
    return PANEL_LED if LED_FOLDERS & set(path.parts) else PANEL_TFT


class Replay:
    """Decode one recording as the coordinator does (bridge transport, then XOR)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.parser = NovusXorParser()
        transport = TransportDecoder()
        self.bytes = 0
        self.seen: dict[str, set] = {}
        self.last: dict = {}
        for chunk in chunks(path):
            self.bytes += len(chunk)
            for reading in self.parser.feed(transport.feed(chunk)):
                for key, value in reading.items():
                    self.seen.setdefault(key, set()).add(value)
                self.last.update(reading)
        self.diagnostics = self.parser.diagnostics()


_CACHE: dict[Path, Replay] = {}


def replay(path: Path) -> Replay:
    if path not in _CACHE:
        _CACHE[path] = Replay(path)
    return _CACHE[path]


def find(name: str) -> Path | None:
    return next((p for p in recordings() if p.name == name), None)


@unittest.skipUnless(recordings(), "no local recordings (set NOVUS_CAPTURES)")
class RecordingReplayTest(unittest.TestCase):
    def test_both_units_are_present(self):
        panels = {expected_panel(p) for p in recordings()}
        self.assertEqual(panels, {PANEL_LED, PANEL_TFT}, "need TFT and LED recordings")

    def test_panel_detection_is_right_and_never_contradicted(self):
        for path in recordings():
            with self.subTest(recording=path.name):
                result = replay(path)
                evidence = result.diagnostics["panel_evidence"]
                if not evidence:
                    continue  # no fan slave or non-03 clock in the file (one short LED log)
                self.assertEqual(result.parser.panel, expected_panel(path))
                self.assertEqual(set(evidence), {expected_panel(path)}, evidence)

    def test_framing_loses_almost_nothing(self):
        for path in recordings():
            with self.subTest(recording=path.name):
                result = replay(path)
                self.assertGreater(result.diagnostics["valid_frames"], 0)
                self.assertLessEqual(result.diagnostics["discarded_bytes"], result.bytes * 0.01)

    def test_decoded_values_are_plausible(self):
        for path in recordings():
            with self.subTest(recording=path.name):
                result = replay(path)
                seen = result.seen
                if result.parser.panel == PANEL_TFT:
                    self.assertLessEqual(seen.get("ventilation_mode", set()), set(TFT_MODES.values()))
                    self.assertNotIn("unknown", seen.get("run_state", set()))
                    self.assertNotIn("xor_operating_mode", seen)
                elif result.parser.panel == PANEL_LED:
                    self.assertNotIn("ventilation_mode", seen)
                    self.assertLessEqual(seen.get("xor_fan_stage", set()), set(FAN_STAGES))
                    self.assertLessEqual(
                        seen.get("xor_operating_mode", set()), set(OPERATING_MODES.values())
                    )
                    self.assertNotIn("stopped", seen.get("run_state", set()))
                for key in ("operating_time", "fan_operating_time"):
                    for value in seen.get(key, ()):
                        self.assertTrue(10 * YEAR < value < 20 * YEAR, (key, value))
                levels = [result.last.get(f"fan_level_{n}_percentage") for n in (1, 2, 3)]
                if None not in levels:
                    self.assertTrue(17 <= levels[0] < levels[1] < levels[2] <= 100, levels)

    def test_labelled_led_recordings(self):
        cases = {
            "fan.stages.json": ("xor_fan_stage", {1, 2, 3}),
            "boost.json": ("xor_operating_mode", {"boost", "supply_extract"}),
            "boost-expiry-stage2.json": ("xor_fan_stage", {2, 7}),
            "boost-extract-supply.json": (
                "xor_operating_mode", {"boost", "extract_only", "supply_only", "supply_extract"},
            ),
        }
        self._check_labelled(cases)
        if path := find("baseline.XOR.json"):
            last = replay(path).last
            self.assertEqual([last[f"fan_level_{n}_percentage"] for n in (1, 2, 3)], [17, 50, 80])
            self.assertEqual(last["boost_duration_minutes"], 15)

    def test_labelled_tft_recordings(self):
        cases = {
            "novus_timing_lan_2.log": (
                "ventilation_mode", {"automatic", "away", "boost", "level_1", "level_2"},
            ),
            "join03_send_20261216-120141.log": ("ventilation_mode", {"boost", "level_1", "standby"}),
            "gui_20261216-183844.log": ("run_state", {"running", "starting", "stopped"}),
        }
        self._check_labelled(cases)
        if path := find("tick_ewt.log"):
            last = replay(path).last
            self.assertEqual([last[f"fan_level_{n}_percentage"] for n in (1, 2, 3)], [38, 55, 74])
            self.assertEqual(last["xor_bypass_upper_temperature"], 21.0)

    def _check_labelled(self, cases):
        for name, (key, expected) in cases.items():
            with self.subTest(recording=name):
                path = find(name)
                if path is None:
                    self.skipTest(f"{name} not available")
                self.assertLessEqual(expected, replay(path).seen.get(key, set()))


if __name__ == "__main__":
    unittest.main()
