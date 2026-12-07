"""Pure codecs for the recovered version 5 / Pt96 run branch.

The supported wire layouts are covered by offline regression tests. These functions perform no
I/O, apply no device calibration, and do not themselves authorize a run.
The deliberately bounded stage API supports ordinary holding/cycle stages.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Iterable, Sequence

from .codec import ProtocolError, decode_string, decode_uint, encode_uint
from .commands import Command
from .frames import Packet
from .parsers import InstrumentFeature


FEATURE_V5_PT96 = InstrumentFeature(
    well_count=96, is_2014=True, continuous_collection=False,
    three_step_temperature=False,
)

# Models.dll GainSetting.SetDefaultGain 0x060002c7, SHA256 aee1f837...;
# Experiment.get_GainSetting invokes this method when no setting is present.
# These are software defaults, not calibration values for an attached unit.
VENDOR_DEFAULT_GAIN_SETTING = {
    "baseline_start_cycle_gain": 30,
    "crosstalk_start_cycle_gain": 46,
    "add_gain_value_per_3_cycle": 2,
}


def _integer(value: int, name: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{name} must be an integer in {low}..{high}")
    return value


def _boolean(value: bool, name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be a boolean")
    return value


def _tenths(value: float, name: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a finite number with at most one decimal place")
    try:
        number = Decimal(str(value)) * 10
        if not number.is_finite() or number != number.to_integral_value():
            raise ValueError(f"{name} must be finite with at most one decimal place")
        return int(number)
    except (InvalidOperation, TypeError) as error:
        raise ValueError(f"{name} must be a finite number") from error


@dataclass(frozen=True)
class StepV5:
    target_temperature: float
    holding_seconds: int
    ramp_rate: float
    is_scan: bool


def build_stage_v5(stage_index: int, cycle_count: int, steps: Sequence[StepV5], *,
                   run_mode: int = 1, is_fast_mode: bool = False,
                   is_tube_mode: bool = False) -> Packet:
    """Build f using the exact fixed-array version 5/Pt96 ordinary branch.

    stage_index is zero based. The stage's actual steps are followed by zero
    padding to twenty entries in each field array. Infinite holds, gradients,
    cycle-dependent extension, melt scans and other run modes are outside this
    bounded API. Temperatures are checked for wire representation, not physical
    instrument safety or assay suitability.
    """
    _integer(stage_index, "stage_index", 0, 254)
    _integer(cycle_count, "cycle_count", 1, 255)
    if isinstance(run_mode, bool) or run_mode != 1:
        raise ValueError("only ordinary holding/cycle run_mode 1 is recovered here")
    _boolean(is_fast_mode, "is_fast_mode")
    if is_fast_mode:
        raise ValueError("this bounded codec supports the non-fast version 5 profile")
    _boolean(is_tube_mode, "is_tube_mode")
    if not 1 <= len(steps) <= 20 or any(not isinstance(step, StepV5) for step in steps):
        raise ValueError("steps must contain 1..20 StepV5 entries")
    targets, ramps, holds, scans = [], [], [], []
    for step in steps:
        target = _tenths(step.target_temperature, "target_temperature")
        _integer(target, "target_temperature tenths", 0, 25599)
        duration = _integer(step.holding_seconds, "holding_seconds", 1, 255 * 3600 + 3599)
        ramp = _tenths(step.ramp_rate, "ramp_rate")
        _integer(ramp, "ramp_rate tenths", 1, 255)
        _boolean(step.is_scan, "is_scan")
        targets.append(encode_uint(target))
        ramps.append(ramp)
        holds.append(bytes([duration // 3600, duration % 3600 // 60, duration % 60]))
        scans.append(int(step.is_scan))
    count = len(steps)
    padding = 20 - count
    body = (
        bytes([stage_index, cycle_count, count, 1])
        + b"".join(targets) + b"\x00\x00" * padding
        + bytes(20)  # RunStep.GradTemp null -> zero (non-Pt48 branch).
        + bytes(ramps) + bytes(padding)
        + b"".join(holds) + bytes(3 * padding)
        + bytes(40)  # ExtionTargetTemp null -> zero, 20 UInt16 entries.
        + bytes(20)  # StepTemp null -> zero.
        + bytes(20)  # ExtionBeginCycle null -> zero.
        + bytes(scans) + bytes(padding)
        + bytes([int(is_tube_mode)])
    )
    if len(body) != 245:
        raise AssertionError("internal recovered stage layout length mismatch")
    return Packet(int(Command.SEND_RUN_STAGE), body)


def _indices(values: Iterable[int], name: str, low: int, high: int) -> set[int]:
    result = set()
    for value in values:
        result.add(_integer(value, name, low, high))
    return result


def build_light_v5(*, gains: Sequence[int], gain_type: int,
                   sampling_channels: Iterable[int], scan_all: bool,
                   scan_lines: Iterable[int], baseline_start_cycle_gain: int,
                   crosstalk_start_cycle_gain: int,
                   add_gain_value_per_3_cycle: int) -> Packet:
    """Build i; all gain fields are explicit caller-supplied evidence.

    gain_type is the service's RealGainType: 1 (reference measurement) or
    2 (ordinary experiment). Channels are one based; scan row indices are zero
    based. scan_all=True follows ScanMethod.IsScanLine and selects every row.
    """
    if len(gains) != 8:
        raise ValueError("gains must contain exactly eight bytes from an explicit source")
    gains_bytes = bytes(_integer(value, "gain", 0, 255) for value in gains)
    if isinstance(gain_type, bool) or gain_type not in (1, 2):
        raise ValueError("gain_type must be the service RealGainType 1 or 2")
    channels = _indices(sampling_channels, "sampling channel", 1, 6)
    _boolean(scan_all, "scan_all")
    rows = _indices(scan_lines, "scan line", 0, 7)
    if scan_all:
        rows = set(range(8))
    channel_mask_1 = sum(1 << (channel - 1) for channel in channels if channel <= 4)
    channel_mask_2 = sum(1 << (channel - 5) for channel in channels if channel >= 5)
    row_mask_1 = sum(1 << row for row in rows if row < 4)
    row_mask_2 = sum(1 << (row - 4) for row in rows if row >= 4)
    gain_settings = bytes([
        _integer(baseline_start_cycle_gain, "baseline_start_cycle_gain", 0, 255),
        _integer(crosstalk_start_cycle_gain, "crosstalk_start_cycle_gain", 0, 255),
        _integer(add_gain_value_per_3_cycle, "add_gain_value_per_3_cycle", 0, 255),
    ])
    body = (gains_bytes + bytes([int(gain_type == 1)]) + bytes([90]) * 16
            + bytes([channel_mask_1, channel_mask_2, int(not scan_all), row_mask_1, row_mask_2])
            + gain_settings)
    if len(body) != 33:
        raise AssertionError("internal recovered light layout length mismatch")
    return Packet(int(Command.SEND_LIGHT), body)


def build_alarm(*, enabled: bool, seconds: int) -> Packet:
    _boolean(enabled, "enabled")
    _integer(seconds, "seconds", 1, 99)
    return Packet(int(Command.SET_ALARM_MODE), bytes([int(enabled), seconds]))


def build_read_pmt() -> Packet:
    return Packet(int(Command.READ_PMT_INFO), b"00")


def parse_pmt_v5(packet: Packet) -> dict:
    """Decode the exact 22-byte Pt96 PMT reply, retaining original bytes."""
    if packet.command != Command.READ_PMT_INFO or len(packet.body) != 22:
        raise ProtocolError("Pt96 PMT reply requires command y and exactly 22 body bytes")
    body = packet.body
    try:
        serials = [decode_string(body[0:8]), decode_string(body[8:16])]
    except UnicodeDecodeError as error:
        raise ProtocolError("PMT serial number is not ASCII") from error
    sensitivities = [body[offset] * 100 + decode_uint(body[offset + 1:offset + 3]) / 100
                     for offset in (16, 19)]
    return {"pmt": [{"serial_number": serials[index], "sensitivity": sensitivities[index]}
                    for index in range(2)], "raw_body_hex": body.hex(),
            "source": "ReadPMTInfoProtocol.ExecuteLogic/0x060001db",
            "calibration_applied": False}


def validate_programming_reply(packet: Packet, expected_command: Command | int) -> dict:
    expected_command = Command(expected_command)
    if expected_command not in (Command.SEND_LIGHT, Command.SEND_RUN_STAGE,
                                Command.SET_ALARM_MODE, Command.SET_COVER_TEMP_OR_TUBE_VOLUME,
                                Command.START_RUN, Command.STOP_RUN):
        raise ValueError("command has no programming reply shape in this bounded codec")
    if packet.command != expected_command or len(packet.body) != 2:
        raise ProtocolError(f"{expected_command.name} reply must match command and have two bytes")
    return {"reply_shape_valid": True, "raw_body_hex": packet.body.hex(),
            "device_action_completed": None}
