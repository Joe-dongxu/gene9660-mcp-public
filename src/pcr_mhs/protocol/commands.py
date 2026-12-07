"""All 44 recovered command constants and the evidenced payload subset.

An enum entry is evidence of a constant only. Unsupported payload builders
fail explicitly; Upper service commands must never be sent as device commands.
"""

from enum import IntEnum

from .codec import ProtocolError, encode_uint
from .frames import Packet


class Command(IntEnum):
    CONNECT = ord("g")
    RECEIVED_RUNTIME = ord("t")
    RECEIVED_FLUORESCENCE = ord("l")
    RECEIVED_FALT = ord("o")
    RECEIVED_ORIGIN = ord("v")
    RECEIVED_DRY_OR_RUN_END = ord("d")
    SEND_LIGHT = ord("i")
    SEND_RUN_STAGE = ord("f")
    STOP_RUN = ord("s")
    START_RUN = ord("r")
    SET_ALARM_MODE = ord("k")
    SET_SERIAL_NO = ord("A")
    READ_SERIAL_NO = ord("n")
    ADJUST_X_AXIS = ord("u")
    SET_COVER_TEMP_OR_TUBE_VOLUME = ord("w")
    PLUS_AND_MINUS_CYCLE = ord("z")
    SEND_DRY = ord("e")
    SKIP_CURRENT_RUN_STAGE = ord("j")
    OPEN_OR_CLOSE_COVER = ord("M")
    READ_RUN_TIME = ord("p")
    CLEAR_RUN_TIME = ord("h")
    SEND_BASELINE = ord("m")
    SET_PMT_INFO = ord("x")
    READ_PMT_INFO = ord("y")
    ADJUST_Y_AXIS = ord("q")
    SET_CHANNEL_GAIN = ord("b")
    USER_MANAGE = ord("0")
    USER_PERMISSION_MANAGE = ord("1")
    EXPER_MANAGE = ord("2")
    TEMPLATE_MANAGE = ord("3")
    DISCONNECT_INSTRUMENT = ord("4")
    START_RUN_UPPER = ord("5")
    CONFIRM_INSTRUMENT_STATE = ord("6")
    GET_AVAILABLE_INSTRUMENTS = ord("7")
    CONFIRM_UPPER_IS_CONNECTED = ord("8")
    ERROR_NOTICE = ord("9")
    GET_UPPER_SERVICE_INFO = ord("B")
    DISCONNECT_NOTICE = ord("C")
    GET_RUNNING_EXPER_INFO = ord("D")
    READ_ADJUST_X_AXIS_RESULT = ord("E")
    GET_INSTRUMENT_STATE = ord("F")
    SET_CHANNEL_COFF = ord("G")
    READ_CHANNEL_COFF = ord("H")
    GET_COVER_STATUS = ord("K")


UPPER_COMMANDS = frozenset(Command(ord(char)) for char in "0123456789BCDF")
EVIDENCED_REQUESTS = frozenset({
    Command.CONNECT, Command.START_RUN, Command.STOP_RUN, Command.SEND_DRY,
    Command.SKIP_CURRENT_RUN_STAGE, Command.OPEN_OR_CLOSE_COVER,
    Command.GET_COVER_STATUS, Command.PLUS_AND_MINUS_CYCLE,
    Command.SET_COVER_TEMP_OR_TUBE_VOLUME, Command.READ_RUN_TIME,
    Command.READ_SERIAL_NO,
})


class UnsupportedCommand(NotImplementedError):
    """The report does not provide a complete wire payload for this operation."""


def command_catalog() -> list[dict]:
    return [{"byte": int(command), "ascii": chr(command), "name": command.name,
             "scope": "upper_service" if command in UPPER_COMMANDS else "instrument",
             "request_payload_implemented": command in EVIDENCED_REQUESTS,
             "hardware_verified": False}
            for command in Command]


def _require_bool(value, name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be a boolean")
    return value


def build_request(command: Command | int, **parameters) -> Packet:
    """Encode only fields explicitly recovered in report section 6.

    This is a wire codec, not an experiment controller: constructing `r` does
    not mean the mandatory preparation sequence has been performed.
    """
    command = Command(command)
    if command not in EVIDENCED_REQUESTS:
        raise UnsupportedCommand(f"{command.name}: complete direct-device payload is not recovered")
    if command == Command.OPEN_OR_CLOSE_COVER:
        expected = {"is_open"}
    elif command == Command.PLUS_AND_MINUS_CYCLE:
        expected = {"increase"}
    elif command == Command.SET_COVER_TEMP_OR_TUBE_VOLUME:
        expected = {"cover_temperature", "cover_enabled", "tube_volume"}
    else:
        expected = set()
    if set(parameters) != expected:
        raise ValueError(f"{command.name} requires exactly these parameters: {sorted(expected)}")
    if command == Command.CONNECT:
        body = b"017"
    elif command == Command.GET_COVER_STATUS:
        body = b""
    elif command == Command.OPEN_OR_CLOSE_COVER:
        body = bytes([0 if _require_bool(parameters["is_open"], "is_open") else 1])
    elif command == Command.PLUS_AND_MINUS_CYCLE:
        body = bytes([0, 1 if _require_bool(parameters["increase"], "increase") else 0])
    elif command == Command.SET_COVER_TEMP_OR_TUBE_VOLUME:
        body = (encode_uint(parameters["cover_temperature"])
                + bytes([int(_require_bool(parameters["cover_enabled"], "cover_enabled"))])
                + encode_uint(parameters["tube_volume"]))
    else:
        body = b"00"
    return Packet(int(command), body)


def validate_reply(packet: Packet) -> dict:
    """Validate recovered reply sizes; opaque fields stay opaque."""
    command = Command(packet.command)
    body = packet.body
    if command == Command.CONNECT:
        if len(body) not in (2, 4, 5):
            raise ProtocolError("direct connect reply requires 2, 4 or 5 bytes")
        version = 1 if len(body) == 2 else 2 if len(body) == 4 else body[0]
        channels = None if len(body) == 2 else body[2] if len(body) == 4 else body[3]
        plate = None
        if len(body) == 4:
            plate = "Pt96" if body[3] == 0 else "Pt48"
        elif len(body) == 5:
            plate = {1: "Pt16", 3: "Pt48", 6: "Pt96"}.get(body[4])
            if plate is None:
                raise ProtocolError(f"invalid direct-connect plate code: {body[4]}")
        return {"raw_body_hex": body.hex(), "body_length": len(body),
                "instrument_version": version, "channel_count": channels,
                "plate_type": plate,
                "is_need_dry": body[1] == 1 if len(body) == 2 else None,
                "handshake_fields_decoded": True,
                "mapping_source": "Communictaions.dll/ConnectProtocol.ExecuteLogic/0x0600016e",
                "feature_mapping_verified": False}
    if command == Command.READ_SERIAL_NO:
        if len(body) not in (7, 10):
            raise ProtocolError("serial number reply requires 7 or 10 bytes")
        try:
            serial_number = body.decode("ascii")[1:]
        except UnicodeDecodeError as error:
            raise ProtocolError("serial number reply is not ASCII") from error
        return {"serial_number": serial_number, "raw_body_hex": body.hex()}
    lengths = {
        Command.START_RUN: 2, Command.STOP_RUN: 2, Command.SEND_DRY: 2,
        Command.SKIP_CURRENT_RUN_STAGE: 2, Command.OPEN_OR_CLOSE_COVER: 1,
        Command.GET_COVER_STATUS: 1, Command.READ_RUN_TIME: 4,
    }
    if command not in lengths:
        raise UnsupportedCommand(f"{command.name}: reply shape has not been fully recovered")
    if len(body) != lengths[command]:
        raise ProtocolError(f"{command.name} reply requires {lengths[command]} bytes")
    if command == Command.READ_RUN_TIME:
        return {"run_minutes": ((body[0] * 100 + body[1]) * 24 + body[2]) * 60 + body[3]}
    if command == Command.GET_COVER_STATUS:
        return {"raw_cover_state": body[0], "is_open": None}
    return {"raw_body_hex": body.hex(), "acknowledged": True}


def automatic_ack(packet: Packet) -> Packet | None:
    if packet.command == Command.RECEIVED_FLUORESCENCE:
        if len(packet.body) < 3:
            raise ProtocolError("fluorescence report is too short to acknowledge its channel")
        return Packet(packet.command, packet.body[2:3])
    if packet.command == Command.RECEIVED_FALT:
        if not packet.body:
            raise ProtocolError("fault report is too short to acknowledge its fault byte")
        return Packet(packet.command, packet.body[:1])
    if packet.command in (Command.RECEIVED_ORIGIN, Command.RECEIVED_DRY_OR_RUN_END):
        return Packet(packet.command, b"00")
    return None
