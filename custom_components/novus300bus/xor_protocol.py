"""Passive decoder for the alternative protocol observed in issue #10."""

from collections import Counter, OrderedDict
from datetime import datetime
from functools import reduce
from operator import xor
from threading import Lock
from time import monotonic

from .protocol import NovusValue, VENTILATION_MODES

# Only type/length combinations actually present in the supplied recordings.
FRAME_LENGTHS = {0x00: (10,), 0x01: (0,), 0x02: (2, 3), 0x03: (2,), 0x04: tuple(range(2, 18)), 0x0F: (0,)}  # 04: address + 1-16 bytes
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


# Layout "tft": XOR unit with TFT panel (SWZ.0015/0016, ETA.0017, ST0.0040), decoded
# from owner-labelled captures (2026-12). Mode numbers match the CRC16 VENTILATION_MODES,
# except standby, which is 8 here. Byte offsets count the page byte as byte 0.
TFT_MODES = {**{k: v for k, v in VENTILATION_MODES.items() if k}, 8: "standby"}
TFT_MODE_BYTE = 1  # unit 04 page 00; the clock frame carries the same value in byte 8
TFT_LAST_STAGE_BYTE = 8  # unit 04 page 00: last manual stage, kept during standby
TFT_SETTINGS = {  # unit 04 page 10, panel-confirmed
    1: "fan_level_1_percentage",
    2: "fan_level_2_percentage",
    3: "fan_level_3_percentage",
    10: "boost_duration_minutes",
    11: "away_duration_minutes",
}
TFT_BYPASS = {1: "xor_bypass_upper_temperature", 3: "xor_bypass_lower_temperature"}  # page 20
TFT_COUNTERS = {3: "operating_time", 8: "fan_operating_time"}  # address 02 page f0


def _duration_seconds(raw: bytes) -> int:
    """[minute, hour, days lo, days hi, years], as in the CRC16 counters."""
    minute, hour, days_low, days_high, years = raw
    days = days_low | days_high << 8
    return (((years * 365 + days) * 24 + hour) * 60 + minute) * 60


class NovusXorParser:
    """Validate XOR frames without assigning speculative register meanings."""

    def __init__(self, layout: str = "issue10") -> None:
        if layout not in ("issue10", "tft"):
            raise ValueError(f"Unknown XOR layout: {layout}")
        self._layout = layout
        self._buffer = bytearray()
        self._lock = Lock()
        self._counts: Counter[str] = Counter()
        self._pages: OrderedDict[str, str] = OrderedDict()
        self._clock: str | None = None
        self._frames = 0
        self._discarded = 0
        self._checksum_errors = 0
        self._last_update = float("-inf")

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
                        values = self._decode(frame)
                        now = monotonic()
                        if values or now - self._last_update >= 1:
                            self._last_update = now
                            readings.append({"xor_frames_received": self._frames, **values})
                        continue
                    self._checksum_errors += 1
                del self._buffer[0]
                self._discarded += 1
        return readings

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
            if self._layout == "tft":
                values.update(self._decode_tft_page(address, payload))
                return values
            if address == 0x04 and payload[0] == 0x00:
                stage = payload[1 + FAN_STAGE_OFFSET]
                mode = payload[1 + OPERATING_MODE_OFFSET]
                values.update({
                    "xor_fan_stage": stage if stage in FAN_STAGES else "unknown",
                    "xor_fan_stage_raw": stage,
                    "xor_operating_mode": OPERATING_MODES.get(mode, "unknown"),
                    "xor_operating_mode_raw": mode,
                })
            return values
        elif kind == 0x00 and address == 0:
            # BCD layout inferred from the dated captures, not yet panel-confirmed.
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
            if clock != self._clock:
                self._clock = clock
                if self._layout == "tft":
                    return {"xor_clock": clock, "clock": clock, **self._decode_tft_clock(payload)}
                return {"xor_clock": clock}
        return {}

    @staticmethod
    def _decode_tft_clock(payload: bytes) -> dict[str, NovusValue]:
        """Clock bytes 8/9: mode and run flag (0 while stopped or starting)."""
        mode, running = payload[8], payload[9]
        if running == 1:
            state = "running"
        elif running == 0:
            state = "stopped" if mode == 8 else "starting"
        else:
            state = "unknown"
        return {"run_state": state, "run_state_raw": running}

    @staticmethod
    def _decode_tft_page(address: int, payload: bytes) -> dict[str, NovusValue]:
        """Map the TFT unit's pages onto the keys the CRC16 entities use."""
        page = payload[0]
        values: dict[str, NovusValue] = {}
        if address == 0x04 and page == 0x00:
            mode = payload[TFT_MODE_BYTE]
            values["ventilation_mode"] = TFT_MODES.get(mode, "unknown")
            values["ventilation_mode_raw"] = mode
            stage = payload[TFT_LAST_STAGE_BYTE]
            values["xor_fan_stage"] = stage if stage in (1, 2, 3) else "unknown"
            values["xor_fan_stage_raw"] = stage
        elif address == 0x04 and page == 0x10:
            values.update({key: payload[offset] for offset, key in TFT_SETTINGS.items()})
        elif address == 0x04 and page == 0x20:
            for offset, key in TFT_BYPASS.items():
                raw = int.from_bytes(payload[offset : offset + 2], "little", signed=True)
                values[key] = raw / 10
        elif address == 0x02 and page == 0xF0:
            for offset, key in TFT_COUNTERS.items():
                values[key] = _duration_seconds(payload[offset : offset + 5])
            values["xor_counter_tail"] = payload[13:17].hex(" ")
        return values

    def diagnostics(self) -> dict:
        """Return a consistent, bounded snapshot while the reader is active."""
        with self._lock:
            return {
                "framing": "[address][payload length][type][payload][XOR]; XOR(all bytes)=fe",
                "layout": self._layout,
                "valid_frames": self._frames,
                "discarded_bytes": self._discarded,
                "checksum_errors": self._checksum_errors,
                "buffered_bytes": len(self._buffer),
                "frames_by_address_type": dict(self._counts),
                "pages": dict(self._pages),
                "clock_interpretation": "Experimental BCD layout; confirm against the panel",
                "fan_stage_interpretation": {
                    "source": "04:00, zero-based data offset 12 (page byte excluded)",
                    "meaning": "Selected LED stage, not measured speed or boost status",
                    "supported_range": [1, 7],
                    "capture_confirmed": list(CAPTURE_CONFIRMED_STAGES),
                    "inferred": [stage for stage in FAN_STAGES if stage not in CAPTURE_CONFIRMED_STAGES],
                    "stage_7_context": "Captured during boost; manual stage 7 is owner-confirmed",
                    "other_values": "Unknown; raw byte retained",
                },
                "operating_mode_interpretation": {
                    "source": "04:00, zero-based data offset 13 (page byte excluded)",
                    "meaning": "Panel mode, not measured airflow; stage 7 alone does not imply boost",
                    "capture_confirmed": dict(OPERATING_MODES),
                    "other_values": "Unknown; raw byte retained",
                },
            }
