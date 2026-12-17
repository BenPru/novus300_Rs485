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
    fault_device,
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
        # Values from the moment the panel is decided; before that a run flag 0 is
        # "unknown" for a few frames until the third panel sign has arrived.
        self.seen: dict[str, set] = {}
        self.last: dict = {}
        self.filter: list[tuple[int, int, int]] = []  # (seconds left, days byte, run time)
        self.faults: list[int] = []  # clock byte 0, each change
        self.ewt: list[bool] = []  # EWT-Klappe ticked, each change
        decided = False
        for chunk in chunks(path):
            self.bytes += len(chunk)
            for reading in self.parser.feed(transport.feed(chunk)):
                decided = decided or "xor_panel" in reading
                if decided:
                    for key, value in reading.items():
                        self.seen.setdefault(key, set()).add(value)
                if "xor_fault_code" in reading:
                    self.faults.append(reading["xor_fault_code"])
                if "xor_ewt_enabled" in reading:
                    self.ewt.append(reading["xor_ewt_enabled"])
                if "filter_time_remaining" in reading:
                    item = (
                        reading["filter_time_remaining"],
                        reading["xor_filter_days"],
                        reading["xor_filter_runtime"],
                    )
                    if not self.filter or self.filter[-1] != item:
                        self.filter.append(item)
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

    def test_filter_time_counts_down_and_matches_the_days_byte(self):
        for path in recordings():
            with self.subTest(recording=path.name):
                result = replay(path)
                if not result.filter:
                    continue
                for remaining, days, runtime in result.filter:
                    self.assertTrue(0 <= remaining <= 180 * 86400, remaining)
                    self.assertLessEqual(abs(-(-remaining // 86400) - days), 1)
                # Counts down, except at a filter reset (back to the interval).
                for (before, _, run_before), (after, _, run_after) in zip(result.filter, result.filter[1:]):
                    if run_after >= run_before:
                        self.assertLessEqual(after, before)

    def test_fault_codes_are_known_and_never_a_foreign_07(self):
        for path in recordings():
            with self.subTest(recording=path.name):
                result = replay(path)
                for code in result.faults:
                    self.assertTrue(code in (0x00, 0x05) or fault_device(code) in range(2, 8), code)
                # Our own tools answered 07 in many sessions; the converter never echoed it.
                self.assertNotIn("07", result.diagnostics["poll_replies_seen"])
                self.assertNotIn("xor_foreign_07", result.last)

    def test_labelled_faults_and_ewt_tick(self):
        expected = {
            "ack07.log": ([0, 97, 0], [True, False]),  # 07 silent -> 97, unticked -> cleared
            "join06_07.log": ([0, 93], None),  # joined as 03, then stopped answering
            "join03.log": ([95, 0], None),
            "baseline.json": ([94], None),  # LED unit: fan slave missing, hence no fan data
            "gui_20261216-233038.log": ([0, 97, 0], None),
        }
        for name, (faults, ewt) in expected.items():
            if path := find(name):
                with self.subTest(recording=name):
                    result = replay(path)
                    self.assertEqual(result.faults, faults)
                    if ewt is not None:
                        self.assertEqual(result.ewt, ewt)
        if path := find("gui_20261217-011500.log"):  # frost stops, user-confirmed
            self.assertEqual(set(replay(path).faults), {0, 5})
            self.assertIn("supply_air_too_low", replay(path).seen["message"])

    def test_labelled_filter_values(self):
        # LED: filter reset on 21.11.2026 about 16:50; 05.12. 14:00 = 76.2 days left (byte 77).
        if path := find("boost-expiry-stage2.json"):
            remaining, days, _ = replay(path).filter[-1]  # after page 10 (interval)
            self.assertEqual(days, 77)
            self.assertAlmostEqual(remaining / 86400, 76.22, places=2)
        # TFT: filter reset during tick_ewt (0 days, counter at 90 days, then 90 days).
        if path := find("tick_ewt.log"):
            values = replay(path).filter
            self.assertEqual(values[0], (0, 0, 90 * 86400))
            self.assertEqual(values[-1][:2], (90 * 86400, 90))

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
