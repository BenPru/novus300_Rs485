"""Passive decoder for the XOR bus of Novus units up to serial number 14999.

One decoder for both panels. The LED/button panel (issue #10) and the TFT panel share the
framing, the unit pages 10-50, the operating counters and the clock. They differ only in
where the fan slave's page 00 keeps the mode, so the panel is detected from the bus
(see `panel_evidence`) and then kept by the integration.
"""

from collections import Counter, OrderedDict
from collections.abc import Callable
from datetime import datetime
from functools import reduce
from operator import xor
from threading import Lock
from time import monotonic

from .protocol import NovusValue, VENTILATION_MODES

# Only type/length combinations actually present in the recordings.
FRAME_LENGTHS = {0x00: (10,), 0x01: (0,), 0x02: (2, 3), 0x03: (2,), 0x04: tuple(range(2, 18)), 0x0F: (0,)}  # 04: address + 1-16 bytes

PANEL_LED = "led"
PANEL_TFT = "tft"
PANELS = (PANEL_LED, PANEL_TFT)
# The first decision needs this many agreeing and no contradicting signs; a saved panel
# is replaced only after PANEL_SWITCH_EVIDENCE contradicting and no supporting signs.
PANEL_FIRST_EVIDENCE = 3
PANEL_SWITCH_EVIDENCE = 20

# LED panel: unit 04 page 00, offsets in the data after the page byte.
FAN_STAGE_OFFSET = 12
FAN_STAGES = range(1, 8)
CAPTURE_CONFIRMED_STAGES = (1, 2, 3, 7)
OPERATING_MODE_OFFSET = 13
OPERATING_MODES = {
    1: "supply_extract",
    2: "extract_only",
    3: "supply_only",
    4: "boost",
}

# TFT panel: mode numbers match the CRC16 VENTILATION_MODES, except standby, which is 8 here.
# Byte offsets below count the page byte as byte 0.
TFT_MODES = {**{k: v for k, v in VENTILATION_MODES.items() if k}, 8: "standby"}
TFT_MODE_VALUES = {name: value for value, name in TFT_MODES.items()}  # for writing record 00 byte 9
TFT_MODE_BYTE = 1  # unit 04 page 00; the clock frame carries the same value in byte 8
TFT_LAST_STAGE_BYTE = 8  # unit 04 page 00: last manual stage, kept during standby

# Unit 04 page 00 byte 15: 01 with the LED panel, 00 with the TFT panel (all recordings to
# 19.12.2026, and the independent github.com/arduinoProjz/paulFanSpeed). Only three units
# recorded, so it is used only where the page's other bytes do not tell the panel.
PANEL_FLAG_BYTE = 15
PANEL_FLAGS = {0x00: PANEL_TFT, 0x01: PANEL_LED}

# Both panels: unit 04 page 10 (panel-confirmed on the TFT unit, same layout on the LED unit).
SETTINGS = {
    1: "fan_level_1_percentage",
    2: "fan_level_2_percentage",
    3: "fan_level_3_percentage",
    10: "boost_duration_minutes",
    11: "away_duration_minutes",
}
# page 10 bytes 4-5, 6-7, 8-9: fan imbalance per level, int16 LE signed, whole percent (panel:
# 8/14/14 % = 08 00 0e 00 0e 00; LED #10: 9/15/17)
IMBALANCE = {4: "fan_level_1_imbalance", 6: "fan_level_2_imbalance", 8: "fan_level_3_imbalance"}
BYPASS = {1: "xor_bypass_upper_temperature", 3: "xor_bypass_lower_temperature"}  # page 20
COUNTERS = {3: "operating_time", 8: "fan_operating_time"}  # address 02 page f0

# Both panels, unit 04 page 00 (17.12.2026, all recordings): byte 3 = whole filter days left
# (90 after a reset, 0 when due), bytes 10-11 = run time since the filter reset in 3-minute
# steps, capped at the interval (43200 = 90 days). Page 10 byte 12 is the filter interval in
# days: 90 on two units; 120 on a third, whose counter is capped at 57600 = 120 days. Not
# panel-confirmed, so it is used only while it agrees with byte 3.
FILTER_DAYS_BYTE = 3
FILTER_COUNTER_BYTES = slice(10, 12)
FILTER_COUNTER_STEP = 180  # seconds
FILTER_INTERVAL_BYTE = 12  # page 10

# Clock byte 0 (both units, 16./17.12.2026): 0 = no message, 05 = supply air too cold (frost
# stop), 90 + X (0x5a + X) = bus fault: the expected device X does not answer (the panel shows
# e.g. 097); the master then stalls and no longer polls the fan modules.
FAULT_DEVICE_BASE = 0x5A
BUS_DEVICE_NAMES = {
    0x02: "Bedienteil",
    0x03: "zweites Bedienteil",
    0x04: "Lüfterslave",
    0x05: "Defroster",
    0x06: "Heizregister",
    0x07: "EWT-Klappe",
}
BUS_FAULT_PREFIX = "bus_fault_"
FAULT_MESSAGES = {0x00: "none", 0x05: "supply_air_too_low"}

# Panel record a0 byte 1 (panel -> master after a grant to 02, master -> panel): accessories
# ticked in the panel menu; 02 = EWT-Klappe (the write access via 07), 00 = none.
ACCESSORY_RECORD = 0xA0
ACCESSORY_EWT = 0x02
EWT_ADDRESS = 0x07


def fault_device(code: int) -> int | None:
    """Return the bus address X of a bus fault 90 + X, else None."""
    address = code - FAULT_DEVICE_BASE
    return address if 0 < address < 0x20 else None


def bus_device(address: int) -> str:
    """Return "X (name)", or just "X" when the device at that address is not known."""
    name = BUS_DEVICE_NAMES.get(address)
    return f"{address} ({name})" if name else str(address)


def bus_fault_text(address: int) -> str:
    """Return the message text of a bus fault, e.g. "Busfehler Gerät 7 (EWT-Klappe)"."""
    return f"Busfehler Gerät {bus_device(address)}"


def fault_message(code: int) -> str:
    """Return the message key for clock byte 0 (bus_fault_<X>, unknown codes code_<decimal>)."""
    address = fault_device(code)
    if address is not None:
        return f"{BUS_FAULT_PREFIX}{address}"
    return FAULT_MESSAGES.get(code, f"code_{code}")


def _duration_seconds(raw: bytes) -> int:
    """[minute, hour, days lo, days hi, years], as in the CRC16 counters."""
    minute, hour, days_low, days_high, years = raw
    days = days_low | days_high << 8
    return (((years * 365 + days) * 24 + hour) * 60 + minute) * 60


def panel_evidence(frame: bytes) -> tuple[str, str] | None:
    """Return (panel, reason) if this frame tells the panel type, else None.

    Fan page 00 with bytes 1/8 = 03 and 13/14 = 01/01 (TFT stage 3 or LED stage 1 with
    supply and extract) is told apart by byte 15 only. The clock with mode 03 tells nothing.
    The fan slave's poll status (`04 06 xx`) is no sign: 15 comes from the LED unit and from
    a TFT unit (issue #10, 19.12.2026), where it blocked the decision.
    """
    address, _, kind = frame[:3]
    payload = frame[3:-1]
    if kind == 0x04 and address == 0x04 and len(payload) == 17 and payload[0] == 0x00:
        if payload[TFT_MODE_BYTE] != 0x03:
            return PANEL_TFT, f"fan page 00 byte 1 = {payload[TFT_MODE_BYTE]:02x}"
        stage, mode = payload[1 + FAN_STAGE_OFFSET], payload[1 + OPERATING_MODE_OFFSET]
        if (stage, mode) != (0x01, 0x01):
            return PANEL_LED, f"fan page 00 bytes 13/14 = {stage:02x}/{mode:02x}"
        flag = payload[PANEL_FLAG_BYTE]
        if flag in PANEL_FLAGS:
            return PANEL_FLAGS[flag], f"fan page 00 byte 15 = {flag:02x}"
    elif kind == 0x00 and address == 0x00 and payload[8] != 0x03:
        return PANEL_TFT, f"clock mode {payload[8]:02x}"
    elif kind == 0x02 and address == 0x01:
        if payload[0] == 0x82:
            return PANEL_TFT, "panel writes record 00 (time and mode)"
    return None


class NovusXorParser:
    """Validate XOR frames and decode the known pages for the detected panel."""

    def __init__(
        self, panel: str | None = None, on_frame: Callable[[bytes], bool | None] | None = None
    ) -> None:
        if panel is not None and panel not in PANELS:
            raise ValueError(f"Unknown XOR panel: {panel}")
        self._panel = panel
        self._panel_reason = "saved" if panel else None
        self._evidence: Counter[str] = Counter()
        self._buffer = bytearray()
        self._lock = Lock()
        self._counts: Counter[str] = Counter()
        self._pages: OrderedDict[str, str] = OrderedDict()
        self._last_fan_page: bytes | None = None
        self._filter_interval_days: int | None = None
        self._last_clock_payload: bytes | None = None
        self._clock: str | None = None
        self._frames = 0
        self._discarded = 0
        self._checksum_errors = 0
        self._last_update = float("-inf")
        # Called with every valid frame in the reader thread (the 07 responder hooks in here);
        # returning True marks the frame as our own echo, which is then not decoded.
        self.on_frame = on_frame
        self._fault: int | None = None
        self._ewt_enabled: bool | None = None
        self._granted: int | None = None  # address of the last grant: sender of the next data
        self._last_poll: dict[int, float] = {}
        self._poll_replies: Counter[int] = Counter()

    @property
    def panel(self) -> str | None:
        """Return the detected (or saved) panel type, None while undecided."""
        return self._panel

    @staticmethod
    def _size(data: bytes | bytearray, offset: int) -> int | None:
        length, kind = data[offset + 1 : offset + 3]
        return length + 4 if length in FRAME_LENGTHS.get(kind, ()) else None

    def feed(self, data: bytes) -> list[dict[str, NovusValue]]:
        """Accept arbitrary TCP/serial chunks, including partial frames."""
        readings = []
        with self._lock:
            self._buffer.extend(data)
            while len(self._buffer) >= 4:
                size = self._size(self._buffer, 0)
                if size is not None and len(self._buffer) < size:
                    # A payload can itself contain a valid-looking short frame.
                    break
                elif size is not None:
                    frame = bytes(self._buffer[:size])
                    if reduce(xor, frame, 0) == 0xFE:
                        del self._buffer[:size]
                        self._frames += 1
                        self._counts[f"{frame[0]:02x}:{frame[2]:02x}"] += 1
                        if self.on_frame is not None and self.on_frame(frame):
                            continue  # our own frame, echoed by the adapter: not bus traffic
                        values = self._track_bus(frame)
                        values.update(self._detect(frame))
                        values.update(self._decode(frame))
                        now = monotonic()
                        if values or now - self._last_update >= 1:
                            self._last_update = now
                            readings.append({"xor_frames_received": self._frames, **values})
                        continue
                    self._checksum_errors += 1
                del self._buffer[0]
                self._discarded += 1
        return readings

    def _track_bus(self, frame: bytes) -> dict[str, NovusValue]:
        """Polls, replies, grants and the panel's accessory record (EWT-Klappe ticked)."""
        address, _, kind = frame[:3]
        payload = frame[3:-1]
        values: dict[str, NovusValue] = {}
        if kind == 0x01:
            self._last_poll[address] = monotonic()
        elif kind == 0x02 and address == 0x01:
            # The converter does not echo our own transmissions: a reply from 07 seen here
            # comes from another device (an EWT damper, a second HA, ...).
            # Reply byte 0: the replying address, with 0x80 | page bits for a write request.
            self._poll_replies[payload[0] & 0x07] += 1
            if payload[0] & 0x07 == EWT_ADDRESS and self._poll_replies[EWT_ADDRESS] == 1:
                values["xor_foreign_07"] = True
        elif kind == 0x03:
            self._granted = address
        elif kind == 0x04 and len(payload) == 17 and payload[0] == ACCESSORY_RECORD and (
            address == 0x02 or (address == 0x01 and self._granted == 0x02)
        ):
            enabled = bool(payload[1] & ACCESSORY_EWT)
            if enabled != self._ewt_enabled:
                self._ewt_enabled = enabled
                values["xor_ewt_enabled"] = enabled
            values["xor_accessories_raw"] = payload[1]
        return values

    def last_poll_age(self, address: int) -> float | None:
        """Seconds since the master last polled an address, None if never seen."""
        last = self._last_poll.get(address)
        return None if last is None else monotonic() - last

    def _decode_fault(self, code: int) -> dict[str, NovusValue]:
        if code == self._fault:
            return {}
        self._fault = code
        return {"message": fault_message(code), "message_code": code, "xor_fault_code": code}

    def _detect(self, frame: bytes) -> dict[str, NovusValue]:
        """Count panel evidence; decide (or correct a saved panel) and re-decode."""
        evidence = panel_evidence(frame)
        if evidence is None:
            return {}
        panel, reason = evidence
        self._evidence[panel] += 1
        if panel == self._panel:
            return {}
        if self._panel is None:
            others = sum(n for p, n in self._evidence.items() if p != panel)
            if others or self._evidence[panel] < PANEL_FIRST_EVIDENCE:
                return {}
        elif self._evidence[self._panel] or self._evidence[panel] < PANEL_SWITCH_EVIDENCE:
            return {}
        self._panel, self._panel_reason = panel, reason
        values: dict[str, NovusValue] = {"xor_panel": panel}
        # Pages seen before the decision are decoded again for the now known panel.
        if self._last_fan_page is not None:
            values.update(self._decode_fan_page(self._last_fan_page))
        if self._last_clock_payload is not None:
            values.update(self._decode_run_state(self._last_clock_payload))
        return values

    def _decode(self, frame: bytes) -> dict[str, NovusValue]:
        address, _, kind = frame[:3]
        payload = frame[3:-1]
        if kind == 0x04 and len(payload) != 17:
            return {}  # short write (byte address + 1-15 bytes), e.g. the fan slave's frost code
        if kind == 0x04:
            key = f"{address:02x}:{payload[0]:02x}"
            value = payload[1:].hex()
            old = self._pages.pop(key, None)
            self._pages[key] = value
            if len(self._pages) > 64:
                self._pages.popitem(last=False)
            values: dict[str, NovusValue] = {}
            if old != value:
                values.update({"xor_last_page": key, "xor_last_page_data": value})
            values.update(self._decode_page(address, payload))
            return values
        if kind == 0x00 and address == 0:
            # BCD time; bytes 8/9 are mode and run flag.
            bcd = [payload[index] for index in (1, 2, 3, 5, 6, 7)]
            if any(value & 0x0F > 9 or value >> 4 > 9 for value in bcd):
                return {}
            second, minute, hour, day, month, year = [
                (value >> 4) * 10 + (value & 0x0F) for value in bcd
            ]
            try:
                clock = datetime(2000 + year, month, day, hour, minute, second).isoformat()
            except ValueError:
                return {}
            self._last_clock_payload = payload
            values = self._decode_fault(payload[0])
            if clock != self._clock:
                self._clock = clock
                values.update({"xor_clock": clock, "clock": clock, **self._decode_run_state(payload)})
            return values
        return {}

    @property
    def last_clock_payload(self) -> bytes | None:
        """The last clock frame payload (byte 0 fault, 1-7 BCD time, 8 mode, 9 run)."""
        return self._last_clock_payload

    def _decode_run_state(self, payload: bytes) -> dict[str, NovusValue]:
        """Clock bytes 8/9: mode and run flag (0 while stopped or starting).

        On the LED unit byte 8 is always 03 and only "running" has been recorded.
        """
        mode, running = payload[8], payload[9]
        if running == 1:
            state = "running"
        elif running == 0 and self._panel == PANEL_TFT:
            state = "stopped" if mode == 8 else "starting"
        else:
            state = "unknown"
        return {"run_state": state, "run_state_raw": running}

    def _decode_page(self, address: int, payload: bytes) -> dict[str, NovusValue]:
        """Decode the pages both panels share; page 00 depends on the panel."""
        page = payload[0]
        values: dict[str, NovusValue] = {}
        if address == 0x04 and page == 0x00:
            self._last_fan_page = payload
            values.update(self._decode_filter(payload))
            values.update(self._decode_fan_page(payload))
        elif address == 0x04 and page == 0x10:
            values.update({key: payload[offset] for offset, key in SETTINGS.items()})
            values.update({
                key: float(int.from_bytes(payload[offset : offset + 2], "little", signed=True))
                for offset, key in IMBALANCE.items()
            })
            interval = payload[FILTER_INTERVAL_BYTE]
            values["xor_filter_interval_days"] = interval
            if interval != self._filter_interval_days:
                self._filter_interval_days = interval
                if self._last_fan_page is not None:
                    values.update(self._decode_filter(self._last_fan_page))
        elif address == 0x04 and page == 0x20:
            for offset, key in BYPASS.items():
                raw = int.from_bytes(payload[offset : offset + 2], "little", signed=True)
                values[key] = raw / 10
        elif address == 0x02 and page == 0xF0:
            for offset, key in COUNTERS.items():
                values[key] = _duration_seconds(payload[offset : offset + 5])
            values["xor_counter_tail"] = payload[13:17].hex(" ")
        return values

    def _decode_filter(self, payload: bytes) -> dict[str, NovusValue]:
        """Filter time left: to the 3 minutes from the run-time counter, else whole days."""
        days = payload[FILTER_DAYS_BYTE]
        steps = int.from_bytes(payload[FILTER_COUNTER_BYTES], "little")
        remaining = days * 86400
        interval = self._filter_interval_days
        if interval:
            precise = max(0, interval * 86400 - steps * FILTER_COUNTER_STEP)
            if abs(-(-precise // 86400) - days) <= 1:  # whole days left, rounded up
                remaining = precise
        return {
            "filter_time_remaining": remaining,
            "xor_filter_days": days,
            "xor_filter_runtime": steps * FILTER_COUNTER_STEP,
        }

    def _decode_fan_page(self, payload: bytes) -> dict[str, NovusValue]:
        """Fan slave page 00: TFT mode bytes 1/8, LED stage/air mode bytes 13/14."""
        if self._panel == PANEL_TFT:
            mode = payload[TFT_MODE_BYTE]
            stage = payload[TFT_LAST_STAGE_BYTE]
            return {
                "ventilation_mode": TFT_MODES.get(mode, "unknown"),
                "ventilation_mode_raw": mode,
                "xor_fan_stage": stage if stage in (1, 2, 3) else "unknown",
                "xor_fan_stage_raw": stage,
            }
        if self._panel == PANEL_LED:
            stage = payload[1 + FAN_STAGE_OFFSET]
            mode = payload[1 + OPERATING_MODE_OFFSET]
            return {
                "xor_fan_stage": stage if stage in FAN_STAGES else "unknown",
                "xor_fan_stage_raw": stage,
                "xor_operating_mode": OPERATING_MODES.get(mode, "unknown"),
                "xor_operating_mode_raw": mode,
            }
        return {}  # panel not known yet: decoded again once it is

    def diagnostics(self) -> dict:
        """Return a consistent, bounded snapshot while the reader is active."""
        with self._lock:
            return {
                "framing": "[address][payload length][type][payload][XOR]; XOR(all bytes)=fe",
                "panel": self._panel,
                "panel_reason": self._panel_reason,
                "panel_evidence": dict(self._evidence),
                "fault_code": self._fault,
                "fault": None if self._fault is None else (
                    f"{self._fault} = {bus_fault_text(fault_device(self._fault))}"
                    if fault_device(self._fault) is not None else fault_message(self._fault)
                ),
                "ewt_enabled": self._ewt_enabled,
                "seconds_since_poll": {
                    f"{address:02x}": round(monotonic() - at, 1)
                    for address, at in sorted(self._last_poll.items())
                },
                "poll_replies_seen": {f"{a:02x}": n for a, n in sorted(self._poll_replies.items())},
                "valid_frames": self._frames,
                "discarded_bytes": self._discarded,
                "checksum_errors": self._checksum_errors,
                "buffered_bytes": len(self._buffer),
                "frames_by_address_type": dict(self._counts),
                "pages": dict(self._pages),
                "fan_stage_interpretation": {
                    "source": "LED: 04:00, zero-based data offset 12; TFT: 04:00 byte 8 (last stage)",
                    "meaning": "Selected stage, not measured speed or boost status",
                    "led_supported_range": [1, 7],
                    "led_capture_confirmed": list(CAPTURE_CONFIRMED_STAGES),
                    "led_inferred": [s for s in FAN_STAGES if s not in CAPTURE_CONFIRMED_STAGES],
                    "other_values": "Unknown; raw byte retained",
                },
                "operating_mode_interpretation": {
                    "led": {"source": "04:00, zero-based data offset 13", "values": dict(OPERATING_MODES)},
                    "tft": {"source": "04:00 byte 1 (= clock byte 8)", "values": dict(TFT_MODES)},
                },
            }
