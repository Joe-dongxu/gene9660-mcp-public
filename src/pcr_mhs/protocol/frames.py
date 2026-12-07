"""Bounded, incremental packet framing for serial (2) and Upper TCP (4).

Unlike the recovered legacy receiver this decoder checks the footer, drains
every complete packet, and uses length to preserve header bytes inside bodies.
No TCP/Upper application payloads are implied by supporting its frame width.
"""

from dataclasses import dataclass

from .codec import ProtocolError, decode_uint, encode_uint

HEADER = b"{|"
FOOTER = b"|}"


@dataclass(frozen=True)
class Packet:
    command: int
    body: bytes = b""

    def __post_init__(self):
        if isinstance(self.command, bool) or not isinstance(self.command, int) or not 0 <= self.command <= 255:
            raise ValueError("command must be a byte")
        if not isinstance(self.body, bytes):
            raise ValueError("body must be bytes")

    @property
    def command_char(self) -> str:
        return chr(self.command)


def checksum(packet: Packet) -> int:
    result = packet.command
    for value in packet.body:
        result ^= value
    return result


def encode_packet(packet: Packet, length_width: int = 2) -> bytes:
    if length_width not in (2, 4):
        raise ValueError("frame length width must be 2 (serial) or 4 (TCP)")
    return (HEADER + encode_uint(1 + len(packet.body), length_width)
            + bytes([packet.command]) + packet.body + encode_uint(checksum(packet)) + FOOTER)


class FrameDecoder:
    """One instance per stream; feed arbitrary byte chunks and receive packets.

    An incomplete length-valid packet is retained until more bytes arrive or
    reset() is explicitly called by the transport after a disconnection. It is
    deliberately not split at a possible header occurring inside its payload.
    """

    def __init__(self, length_width: int = 2, *, max_body_size: int = 16384):
        if length_width not in (2, 4):
            raise ValueError("length_width must be 2 or 4")
        if isinstance(max_body_size, bool) or not isinstance(max_body_size, int) or max_body_size < 0:
            raise ValueError("max_body_size must be a nonnegative integer")
        if max_body_size + 1 >= 256 * 100 ** (length_width - 1):
            raise ValueError("max_body_size exceeds the lossless length field")
        self.length_width = length_width
        self.max_body_size = max_body_size
        self.buffer = bytearray()
        self.rejected_frames = 0
        self.discarded_bytes = 0

    def reset(self) -> None:
        self.buffer.clear()

    def feed(self, data: bytes | bytearray | memoryview) -> list[Packet]:
        self.buffer.extend(data)
        result: list[Packet] = []
        prefix = 2 + self.length_width
        while True:
            start = self.buffer.find(HEADER)
            if start < 0:
                keep = 1 if self.buffer.endswith(HEADER[:1]) else 0
                self.discarded_bytes += len(self.buffer) - keep
                if keep:
                    self.buffer[:] = HEADER[:1]
                else:
                    self.buffer.clear()
                break
            if start:
                del self.buffer[:start]
                self.discarded_bytes += start
            if len(self.buffer) < prefix:
                break
            raw_length = bytes(self.buffer[2:prefix])
            length = decode_uint(raw_length)
            if (not 1 <= length <= self.max_body_size + 1
                    or encode_uint(length, self.length_width) != raw_length):
                self._reject()
                continue
            total = prefix + length + 4
            if len(self.buffer) < total:
                break
            packet = Packet(self.buffer[prefix], bytes(self.buffer[prefix + 1:prefix + length]))
            expected_sum = encode_uint(checksum(packet))
            if (bytes(self.buffer[prefix + length:prefix + length + 2]) != expected_sum
                    or bytes(self.buffer[total - 2:total]) != FOOTER):
                self._reject()
                continue
            result.append(packet)
            del self.buffer[:total]
        return result

    def _reject(self) -> None:
        self.rejected_frames += 1
        self.discarded_bytes += 1
        del self.buffer[0]


def decode_packet(data: bytes, length_width: int = 2, *, max_body_size: int = 16384) -> Packet:
    decoder = FrameDecoder(length_width, max_body_size=max_body_size)
    packets = decoder.feed(data)
    if len(packets) != 1 or decoder.buffer or decoder.discarded_bytes:
        raise ProtocolError("expected exactly one complete, valid frame without surrounding bytes")
    return packets[0]
