"""Payload parsers with explicit feature branches and no guessed firmware map."""

from dataclasses import dataclass

from .codec import ProtocolError, decode_uint


@dataclass(frozen=True)
class InstrumentFeature:
    """Explicit, operator-provided parser profile; never inferred from `g`.

    None means unknown. A successful wire handshake alone does not verify a
    firmware/plate feature mapping.
    """

    well_count: int | None = None
    is_2014: bool | None = None
    continuous_collection: bool | None = None
    three_step_temperature: bool | None = None

    def __post_init__(self):
        if self.well_count is not None and (isinstance(self.well_count, bool) or self.well_count not in (16, 48, 96)):
            raise ValueError("evidenced fluorescence layouts are 16, 48 or 96 wells")
        for name in ("is_2014", "continuous_collection", "three_step_temperature"):
            if getattr(self, name) is not None and not isinstance(getattr(self, name), bool):
                raise ValueError(f"{name} must be true, false or null")


class FeatureUnknown(ProtocolError):
    """The bytes are retained, but a feature-dependent layout is unspecified."""


def parse_runtime(body: bytes, feature: InstrumentFeature | None = None) -> dict:
    if len(body) not in (18, 20, 24):
        raise ProtocolError("runtime body must have 18, 20 or 24 bytes")
    feature = feature or InstrumentFeature()
    if feature.three_step_temperature is True and len(body) < 20:
        raise ProtocolError("three-step-temperature profile requires at least 20 runtime bytes")
    result = {
        "left_temperature_c": decode_uint(body[0:2]) / 10,
        "middle_temperature_c": decode_uint(body[2:4]) / 10,
        "right_temperature_c": decode_uint(body[4:6]) / 10,
        "cover_temperature_c": decode_uint(body[6:8]),
        "run_stage_raw": body[8], "run_step_raw": body[9],
        "run_cycle": body[10] - 1,
        "step_remaining_seconds": body[11] * 3600 + body[12] * 60 + body[13],
        "target_temperature_c": decode_uint(body[14:16]) / 10,
        "cover_state_raw": body[16], "cycle_count": body[17],
        "temperature_4_c": None, "temperature_5_c": None, "temperature_6_c": None,
        "raw_extension_hex": body[18:].hex(),
        "feature_mapping_verified": False,
    }
    if feature.three_step_temperature is True:
        result["temperature_4_c"] = decode_uint(body[18:20]) / 10
        if len(body) == 24:
            result["temperature_5_c"] = decode_uint(body[20:22]) / 10
            result["temperature_6_c"] = decode_uint(body[22:24]) / 10
    return result


def fluorescence_body_size(feature: InstrumentFeature) -> int:
    if any(value is None for value in (feature.well_count, feature.is_2014, feature.continuous_collection)):
        raise FeatureUnknown("fluorescence requires explicit well_count, is_2014 and continuous_collection")
    if feature.continuous_collection and not (feature.well_count == 96 and feature.is_2014):
        raise FeatureUnknown("continuous collection is evidenced only for the 2014 96-well branch")
    return 6 + feature.well_count * 22 + int(feature.is_2014) + (2 if feature.continuous_collection else 0)


def parse_fluorescence(body: bytes, feature: InstrumentFeature | None) -> dict:
    if feature is None:
        raise FeatureUnknown("fluorescence feature profile is unknown; keep the original packet")
    expected = fluorescence_body_size(feature)
    if len(body) != expected:
        raise ProtocolError(f"fluorescence body requires {expected} bytes for the explicit profile, got {len(body)}")
    temperature = decode_uint(body[3:5]) / 10
    offset = 5
    readings = []
    for _ in range(feature.well_count):
        readings.append([decode_uint(body[offset + sample * 2:offset + sample * 2 + 2])
                         for sample in range(11)])
        offset += 22
    gain = body[offset]
    offset += 1
    coefficient_k = body[offset] if feature.is_2014 else None
    offset += int(feature.is_2014)
    channel_temperature = decode_uint(body[offset:offset + 2]) / 10 if feature.continuous_collection else temperature
    return {"stage_raw": body[0], "cycle": body[1] - 1,
            "channel_raw": body[2], "step": -1, "temperature_c": temperature,
            "raw_readings": readings, "samples_per_well": 11,
            "well_count": feature.well_count, "gain_raw": gain,
            "coefficient_k_raw": coefficient_k, "channel_temperature_c": channel_temperature,
            "data_source": "packet_adc_readings", "calibrated": False,
            "feature_mapping_verified": False}


def parse_fault(body: bytes) -> dict:
    if len(body) != 1:
        raise ProtocolError("fault report must contain exactly one byte")
    return {"fault_code_raw": body[0], "fault_name": None, "fatal": None}


def parse_origin(body: bytes) -> dict:
    if len(body) != 48:
        raise ProtocolError("origin report must contain exactly 48 bytes")
    return {"positions": [[decode_uint(body[row * 6:row * 6 + 3]),
                            decode_uint(body[row * 6 + 3:row * 6 + 6])]
                           for row in range(8)]}


def parse_end(body: bytes) -> dict:
    if len(body) != 2:
        raise ProtocolError("dry/run end report must contain exactly two bytes")
    return {"event_char": chr(body[1]), "run_completed": body[1] == ord("0"),
            "first_byte_raw": body[0]}


def parse_packet(packet, feature: InstrumentFeature | None = None) -> dict:
    """Pure offline dispatch; unsupported or unknown layouts raise explicitly."""
    from .commands import Command, validate_reply

    parsers = {
        Command.RECEIVED_RUNTIME: ("runtime", lambda value: parse_runtime(value, feature)),
        Command.RECEIVED_FLUORESCENCE: ("fluorescence", lambda value: parse_fluorescence(value, feature)),
        Command.RECEIVED_FALT: ("fault", parse_fault),
        Command.RECEIVED_ORIGIN: ("origin", parse_origin),
        Command.RECEIVED_DRY_OR_RUN_END: ("end", parse_end),
    }
    if packet.command in parsers:
        kind, parser = parsers[packet.command]
        data = parser(packet.body)
    else:
        kind, data = "reply", validate_reply(packet)
    return {"command": packet.command, "command_name": Command(packet.command).name,
            "kind": kind, "data": data}
