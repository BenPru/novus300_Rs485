"""Opt-in, single-attempt XOR controls; hardware timing remains experimental."""

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import reduce
from operator import xor
from threading import Event, RLock
from time import monotonic

from homeassistant.exceptions import HomeAssistantError

from .xor_protocol import FAN_STAGE_OFFSET, FAN_STAGES, OPERATING_MODE_OFFSET, OPERATING_MODES

SNAPSHOT_MAX_AGE = 120
WRITE_TIMEOUT = 15
WRITE_REQUEST = bytes.fromhex("01020292107d")
WRITE_GRANT = bytes.fromhex("0202032010cd")


@dataclass
class XorWrite:
    """One bounded transaction, never persisted or retried."""

    baseline: bytes
    stage: int
    mode: int
    phase: str = "grant"
    sent_at: float = 0
    done: Event = field(default_factory=Event)
    error: str | None = None


class NovusXorWriter:
    """Preserve the received block and accept only subsequent device feedback."""

    def __init__(self, send: Callable[[bytes], None]) -> None:
        self._send = send
        self._lock = RLock()
        self._snapshot: bytes | None = None
        self._snapshot_at = float("-inf")
        self._normal_stage: int | None = None
        self._pending: XorWrite | None = None
        self._transmitted: deque[dict[str, str]] = deque(maxlen=20)
        self._last_result: str | None = None

    def diagnostics(self) -> dict:
        with self._lock:
            return {
                "experimental": True,
                "hardware_write_verified": False,
                "snapshot_age_seconds": (
                    round(monotonic() - self._snapshot_at, 1)
                    if self._snapshot is not None else None
                ),
                "snapshot_max_age_seconds": SNAPSHOT_MAX_AGE,
                "pending": self._pending.phase if self._pending else None,
                "last_result": self._last_result,
                "transmitted_frames": list(self._transmitted),
            }

    def reset(self) -> None:
        """Invalidate the block and any pending command on disconnect/reload."""
        with self._lock:
            self._finish("XOR connection closed; command cancelled")
            self._snapshot = None
            self._snapshot_at = float("-inf")
            self._normal_stage = None

    def _finish(self, error: str | None = None) -> None:
        if self._pending is not None:
            self._last_result = error or "Matching controller feedback received"
            self._pending.error = error
            self._pending.done.set()
            self._pending = None

    def cancel(self, command: XorWrite) -> None:
        with self._lock:
            if self._pending is command:
                self._finish("XOR command cancelled or timed out; no automatic retry")

    def _transmit(self, frame: bytes) -> None:
        try:
            self._send(frame)
        except (OSError, HomeAssistantError) as err:
            self._finish(f"XOR transmission failed: {err}; no automatic retry")
            return
        if self._pending is not None:
            self._pending.sent_at = monotonic()
        self._transmitted.append({
            "time": datetime.now(timezone.utc).isoformat(),
            "hex": frame.hex(),
        })

    def begin(self, *, stage: int | None = None, mode: str | None = None) -> XorWrite:
        """Request the observed block-transfer handshake after an explicit action."""
        with self._lock:
            if self._pending is not None:
                raise HomeAssistantError("An XOR command is already pending")
            if stage is not None and (type(stage) is not int or stage not in FAN_STAGES):
                raise HomeAssistantError("XOR fan stage must be an integer from 1 to 7")
            if mode is not None and mode not in OPERATING_MODES.values():
                raise HomeAssistantError(f"Unsupported XOR operating mode: {mode}")
            if (stage is None) == (mode is None):
                raise HomeAssistantError("Select exactly one XOR stage or operating mode")
            block = self._snapshot
            if block is None or monotonic() - self._snapshot_at > SNAPSHOT_MAX_AGE:
                raise HomeAssistantError(
                    "No fresh XOR 04:00 block (maximum age 120 seconds). "
                    "Use the physical panel normally first; no block is guessed or restored."
                )
            old_stage, old_mode = block[FAN_STAGE_OFFSET], block[OPERATING_MODE_OFFSET]
            if old_stage not in FAN_STAGES or old_mode not in OPERATING_MODES:
                raise HomeAssistantError("Unknown XOR stage or mode; writing is blocked")
            if stage is not None and old_mode == 4:
                raise HomeAssistantError("Leave boost before selecting an XOR stage")
            wanted_mode = old_mode if mode is None else next(
                raw for raw, name in OPERATING_MODES.items() if name == mode
            )
            wanted_stage = old_stage if stage is None else stage
            if wanted_mode == 4:
                wanted_stage = 7
            elif old_mode == 4:
                if self._normal_stage is None:
                    raise HomeAssistantError(
                        "Pre-boost stage is unknown; leave boost using the physical panel"
                    )
                wanted_stage = self._normal_stage
            command = XorWrite(block, wanted_stage, wanted_mode)
            self._pending = command
            self._transmit(WRITE_REQUEST)
            return command

    def receive(self, frame: bytes, received_at: float) -> None:
        """Consume checksum-validated frames from the existing serial reader."""
        with self._lock:
            command = self._pending
            if command is not None and monotonic() - command.sent_at > WRITE_TIMEOUT:
                self._finish("XOR command timed out; no automatic retry")
                command = None
            if frame[:4] == b"\x04\x11\x04\x00":
                block = frame[4:-1]
                self._snapshot = block
                self._snapshot_at = received_at
                stage, mode = block[FAN_STAGE_OFFSET], block[OPERATING_MODE_OFFSET]
                if stage in FAN_STAGES and mode in (1, 2, 3):
                    self._normal_stage = stage
                if command is not None and received_at > command.sent_at:
                    if command.phase == "feedback":
                        self._finish(
                            None if (stage, mode) == (command.stage, command.mode)
                            else "XOR controller did not confirm the requested stage/mode"
                        )
                    elif block != command.baseline:
                        self._finish("XOR block changed before the grant; command cancelled")
            elif command is not None and received_at > command.sent_at:
                if frame == WRITE_REQUEST or frame[:3] == b"\x01\x11\x04":
                    self._finish("Competing XOR panel command or TX echo; command cancelled")
                elif frame == WRITE_GRANT and command.phase == "grant":
                    if self._snapshot != command.baseline:
                        self._finish("XOR block changed before the grant; command cancelled")
                        return
                    if monotonic() - self._snapshot_at > SNAPSHOT_MAX_AGE:
                        self._finish("XOR block expired before the grant; command cancelled")
                        return
                    block = bytearray(command.baseline)
                    block[FAN_STAGE_OFFSET] = command.stage
                    block[OPERATING_MODE_OFFSET] = command.mode
                    data = b"\x01\x11\x04\x20" + block
                    command.phase = "feedback"
                    self._transmit(data + bytes((reduce(xor, data, 0xFE),)))
