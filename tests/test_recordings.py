"""Replay every local XOR recording through the integration's decoder.

The recordings are not in Git. They are read from NOVUS_CAPTURES (directories separated
by os.pathsep) or from novus_v1_tool/captures; without them these tests are skipped.

- `*.log`: novus_bus.py / novus_timing.py records (<d time><H length><bytes>), TFT unit
- `*.bin`: raw byte stream, TFT unit
- `*.json`: Home Assistant diagnostics with a passive recording or the raw bus log;
  files in a folder named `issue10` are from the LED unit of issue #10, those in
  `issue10_tft` from the second TFT unit reported there, all others from the first TFT unit.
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
    PANEL_FIRST_EVIDENCE,
    PANEL_LED,
    PANEL_FLAG_BYTE,
    PANEL_FLAGS,
    PANEL_TFT,
    TFT_MODES,
    NovusXorParser,
)
from custom_components.novus300bus.xor_responder import (
    PAGE_ACK, POLL_REPLY, Watch07, XorResponder,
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


def timed_frames(path: Path):
    """Yield (seconds, frame) of a GUI recording (.log: every chunk has its receive time)."""
    frames: list[bytes] = []
    parser = NovusXorParser(on_frame=frames.append)
    transport = TransportDecoder()
    raw, pos = path.read_bytes(), 0
    while pos + RECORD.size <= len(raw):
        t, size = RECORD.unpack_from(raw, pos)
        pos += RECORD.size
        parser.feed(transport.feed(raw[pos : pos + size]))
        pos += size
        for frame in frames:
            yield t, frame
        frames.clear()


class ResponderReplay:
    """Run the 07 responder over a recording (dry run). Just before each grant the master gave
    our GUI at 07, queue a write of the same record, so the recorded grant answers our request."""

    def __init__(self, path: Path) -> None:
        items = list(timed_frames(path))
        grants = {i for i, (_, f) in enumerate(items) if f[0] == 0x07 and f[2] == 0x03}
        # the last poll to 07 before each grant carries the request
        inject = {}
        for g in grants:
            poll = next((i for i in range(g - 1, -1, -1) if items[i][1][:3] == b"\x07\x00\x01"), None)
            if poll is not None:
                inject[poll] = (items[g][1][3] - 0x60) & 0xFF
        # The power-on scan polls 03, 06, 07 and 12-17 three times each within about a second
        # (07 before 12-17): a poll to 07 within 1 s of a poll to 03 or 12-17 is a scan poll.
        others = [t for t, f in items if f[2] == 0x01 and (f[0] == 0x03 or 0x12 <= f[0] <= 0x17)]
        self.scan_polls = [
            t for t, f in items
            if f[:3] == b"\x07\x00\x01" and any(abs(t - o) < 1 for o in others)
        ]
        self.responder = XorResponder()
        self.replies: list[tuple[float, bytes, bytes]] = []
        self.jobs = []  # (job, injected within 3 s after a power-on scan)
        for index, (t, frame) in enumerate(items):
            if index in inject and (self.responder.job is None or self.responder.job.done):
                job = self.responder.request_write(inject[index], b"\x00", t, byte=1)
                self.jobs.append((job, any(0 < t - o < 3 for o in others)))
            self.responder.tick(t)
            reply = self.responder.feed(frame, t)
            if reply is not None:
                self.replies.append((t, frame, reply))
        self.responder.tick(float("inf"))
        self.grants = len(grants)
        self.polls_07 = sum(1 for _, f in items if f[:3] == b"\x07\x00\x01")


def expected_panel(path: Path) -> str:
    return PANEL_LED if LED_FOLDERS & set(path.parts) else PANEL_TFT


class Replay:
    """Decode one recording as the coordinator does (bridge transport, then XOR)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.panel_flags: set[int] = set()  # fan page 00 byte 15
        self.parser = NovusXorParser(on_frame=self._note_panel_flag)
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

    def _note_panel_flag(self, frame: bytes) -> None:
        if frame[:4] == b"\x04\x11\x04\x00":
            self.panel_flags.add(frame[3 + PANEL_FLAG_BYTE])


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
                self.assertLessEqual(set(evidence), {expected_panel(path)}, evidence)
                # Too few signs only in short recordings (3000 bytes hold 1-2 fan pages).
                decided = sum(evidence.values()) >= PANEL_FIRST_EVIDENCE
                self.assertEqual(result.parser.panel, expected_panel(path) if decided else None)
                if not decided:
                    self.assertLess(result.bytes, 5000)

    def test_fan_page_byte_15_always_names_the_panel(self):
        seen = set()
        for path in recordings():
            with self.subTest(recording=path.name):
                flags = replay(path).panel_flags
                self.assertLessEqual({PANEL_FLAGS.get(f) for f in flags}, {expected_panel(path)})
                seen |= flags
        self.assertEqual(seen, set(PANEL_FLAGS))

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
            self.assertEqual([last[f"fan_level_{n}_imbalance"] for n in (1, 2, 3)], [9, 15, 17])

    def test_labelled_tft_recordings(self):
        cases = {
            "novus_timing_lan_2.log": (
                "ventilation_mode", {"automatic", "away", "boost", "level_1", "level_2"},
            ),
            "join03_send_20261216-120141.log": ("ventilation_mode", {"boost", "level_1", "standby"}),
            "gui_20261216-183844.log": ("run_state", {"running", "starting", "stopped"}),
        }
        self._check_labelled(cases)
        if path := find("status15-level2.json"):  # second TFT unit, fan status 15
            last = replay(path).last
            self.assertEqual(last["ventilation_mode"], "level_2")
            self.assertEqual([last[f"fan_level_{n}_percentage"] for n in (1, 2, 3)], [28, 54, 68])
            self.assertEqual([last[f"fan_level_{n}_imbalance"] for n in (1, 2, 3)], [0, -2, -4])
            self.assertEqual(last["xor_filter_interval_days"], 120)
            self.assertEqual(last["xor_filter_runtime"], 120 * 86400)  # due, counter capped
        if path := find("tick_ewt.log"):
            last = replay(path).last
            self.assertEqual([last[f"fan_level_{n}_percentage"] for n in (1, 2, 3)], [38, 55, 74])
            self.assertEqual([last[f"fan_level_{n}_imbalance"] for n in (1, 2, 3)], [8, 14, 14])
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


@unittest.skipUnless([p for p in recordings() if p.suffix == ".log"], "no timed recordings")
class ResponderDryRunTest(unittest.TestCase):
    """The 07 responder over every GUI recording: what would Home Assistant have sent?"""

    @classmethod
    def setUpClass(cls):
        cls.runs = {p.name: ResponderReplay(p) for p in recordings() if p.suffix == ".log"}

    def test_only_07_is_answered_and_never_a_scan_poll(self):
        for name, run in self.runs.items():
            with self.subTest(recording=name):
                for t, frame, reply in run.replies:
                    self.assertEqual(frame[0], 0x07)
                    self.assertNotIn(t, run.scan_polls)
                    self.assertEqual(reply[0], 0x01)  # every reply goes to the master
                    if frame[2] == 0x04:
                        self.assertEqual(reply, PAGE_ACK)

    def test_silent_where_ewt_is_not_ticked(self):
        # 07 only polled in power-on scans and sent no page (EWT-Klappe not ticked): silent.
        quiet = [
            name for name, run in self.runs.items()
            if run.polls_07 == len(run.scan_polls) and not run.responder.stats["pages"]
        ]
        self.assertGreaterEqual(len(quiet), 5)
        for name in quiet:
            with self.subTest(recording=name):
                self.assertEqual(self.runs[name].replies, [])
                self.assertFalse(self.runs[name].responder.joined)

    def test_answers_where_the_gui_answered(self):
        for name in ("ack07_0100.log", "gui_20261216-164627.log", "gui_20261217-131203.log"):
            if run := self.runs.get(name):
                with self.subTest(recording=name):
                    self.assertTrue(run.responder.joined)
                    polls = [r for _, f, r in run.replies if f[2] == 0x01]
                    self.assertGreater(len(polls), 0.9 * (run.polls_07 - len(run.scan_polls) - 3))

    def test_recorded_grants_answer_our_requests(self):
        runs = [run for run in self.runs.values() if run.grants]
        self.assertGreaterEqual(sum(run.grants for run in runs), 30)
        wake = []
        for run in runs:
            for job, after_scan in run.jobs:
                if after_scan:
                    # The GUI's power-on wake wrote on the first poll after the scan; the
                    # responder answers from the third (open decision: wake at power-on).
                    wake.append(job)
                    continue
                with self.subTest(record=f"{job.record:02x}"):
                    self.assertEqual(job.state, "sent", job.reason)
                    self.assertEqual(job.frame[:4], bytes((0x01, 0x02, 0x04, job.record)))
        failed = [job for job in wake if job.state != "sent"]
        self.assertTrue(all(job.record == 0x00 for job in failed))  # only the wake (record 00)
        self.assertLessEqual(len(failed), 1)
        sent = sum(job.state == "sent" for run in runs for job, _ in run.jobs)
        self.assertGreaterEqual(sent, 35)


class Watch07RecordingTest(unittest.TestCase):
    """Who answers 07, judged every 10 s from the master's polls as Home Assistant would."""

    @staticmethod
    def verdicts(path: Path) -> set[str]:
        watch, seen, due = Watch07(), set(), None
        for t, frame in timed_frames(path):
            watch.observe(t, frame[0] == 0x07 and frame[2] == 0x01)
            due = t if due is None else due
            if t >= due:
                seen.add(watch.verdict(t))
                due = t + 10
        return seen - {"watching"}

    def check(self, name: str, expected: set[str]) -> None:
        path = find(name)
        if path is None:
            self.skipTest(f"{name} not available")
        self.assertEqual(self.verdicts(path), expected, name)

    def test_keep_alive_alone_is_recognized_by_its_probe(self):
        self.check("gui_20261217-102400.log", {"keepalive"})  # 6467 s, probe every 5 s

    def test_a_steady_responder_is_never_taken_for_the_keep_alive(self):
        # The GUI answers 07 (and is sometimes off: not polled); pauses give "unclear" at most.
        self.check("gui_20261217-185909.log", {"other"})
        self.check("gui_20261217-124031.log", {"other", "not_polled"})
        self.check("gui_20261216-233038.log", {"other", "not_polled", "unclear"})

    def test_nobody_answering(self):
        self.check("gui_20261216-182106.log", {"unanswered", "not_polled"})

