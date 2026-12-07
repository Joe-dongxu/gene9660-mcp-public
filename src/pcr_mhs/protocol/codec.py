"""Gene-9660 number encoding, recovered from report section 6.

These fields are base-100 groups, not binary little/big endian integers. The
vendor writes the first group to a byte, so its lossless range is slightly
larger than a canonical base-100 number of the same width. Overflow is rejected
here instead of reproducing the vendor's silent byte truncation.
"""


class ProtocolError(ValueError):
    """A packet or payload does not match the documented wire format."""


def encode_uint(value: int, width: int = 2) -> bytes:
    if isinstance(width, bool) or not isinstance(width, int) or width not in (1, 2, 3, 4):
        raise ValueError("width must be 1, 2, 3 or 4")
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("value must be an integer")
    limit = 256 * 100 ** (width - 1)
    if not 0 <= value < limit:
        raise ValueError(f"value must be in 0..{limit - 1} for a lossless {width}-byte field")
    digits = bytearray(width)
    for index in range(width - 1, 0, -1):
        digits[index] = value % 100
        value //= 100
    digits[0] = value
    return bytes(digits)


def decode_uint(data: bytes | bytearray | memoryview) -> int:
    if not 1 <= len(data) <= 4:
        raise ProtocolError("a numeric field must contain 1..4 bytes")
    result = 0
    for digit in data:
        result = result * 100 + digit
    return result


def encode_int(value: int, magnitude_width: int = 2) -> bytes:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("value must be an integer")
    if magnitude_width not in (1, 2):
        raise ValueError("signed magnitudes have width 1 or 2")
    return (b"-" if value < 0 else b"+") + encode_uint(abs(value), magnitude_width)


def decode_int(data: bytes | bytearray | memoryview) -> int:
    if len(data) not in (2, 3) or data[0] not in (ord("+"), ord("-")):
        raise ProtocolError("signed field requires an ASCII sign and 1 or 2 magnitude bytes")
    result = decode_uint(data[1:])
    return -result if data[0] == ord("-") else result


def encode_string(value: str, width: int) -> bytes:
    if isinstance(width, bool) or not isinstance(width, int) or width < 0:
        raise ValueError("string width must be a nonnegative integer")
    return value.encode("ascii", errors="strict")[:width].ljust(width, b"\x00")


def decode_string(data: bytes | bytearray | memoryview) -> str:
    return bytes(data).split(b"\x00", 1)[0].decode("ascii", errors="strict")
