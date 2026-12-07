"""Read-only Gene-9660 magic headers and bounded GZip decompression."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
from pathlib import Path
import zlib


class ContainerError(ValueError):
    pass


MAGICS = {b"pcrfqd0001": "experiment_or_template", b"baseline01": "baseline",
          b"crosstalk01": "crosstalk", b"dye0000001": "dye_configuration",
          b"setting001": "software_settings"}


@dataclass(frozen=True)
class ContainerLimits:
    max_file_bytes: int = 32 * 1024 * 1024
    max_payload_bytes: int = 64 * 1024 * 1024
    max_expansion_ratio: int = 2000


@dataclass(frozen=True)
class ContainerInfo:
    path: str
    filename: str
    kind: str
    magic: str
    container_version: str
    file_size: int
    compressed_size: int
    payload_size: int
    sha256: str
    payload_sha256: str

    def to_dict(self) -> dict:
        return asdict(self)


def read_container(path: str | Path, limits: ContainerLimits | None = None) -> tuple[ContainerInfo, bytes]:
    limits = limits or ContainerLimits()
    source = Path(path).resolve(strict=True)
    if not source.is_file():
        raise ContainerError("Expected a regular file")
    with source.open("rb") as stream:
        content = stream.read(limits.max_file_bytes + 1)
    if len(content) > limits.max_file_bytes:
        raise ContainerError("Container file size limit exceeded")
    magic = next((item for item in MAGICS if content.startswith(item)), None)
    if magic is None:
        raise ContainerError("Unknown Gene-9660 magic header")
    compressed = content[len(magic):]
    if not compressed.startswith(b"\x1f\x8b\x08"):
        raise ContainerError("Expected a GZip payload immediately after the magic header")
    decoder = zlib.decompressobj(wbits=31)
    try:
        payload = decoder.decompress(compressed, limits.max_payload_bytes + 1)
        if len(payload) > limits.max_payload_bytes or decoder.unconsumed_tail:
            raise ContainerError("Uncompressed payload size limit exceeded")
        if not decoder.eof:
            raise ContainerError("Truncated GZip payload")
        if decoder.unused_data:
            raise ContainerError("Trailing bytes or concatenated GZip members are not accepted")
    except zlib.error as exc:
        raise ContainerError("Invalid GZip payload or checksum") from exc
    if len(payload) > max(1, len(compressed)) * limits.max_expansion_ratio:
        raise ContainerError("GZip expansion ratio limit exceeded")
    if len(payload) < 17 or payload[:1] != b"\x00":
        raise ContainerError("Payload is not an NRBF object stream")
    info = ContainerInfo(str(source), source.name, MAGICS[magic], magic.decode("ascii"),
                         magic.decode("ascii")[-4:] if magic == b"pcrfqd0001" else magic.decode("ascii")[-2:],
                         len(content), len(compressed), len(payload), hashlib.sha256(content).hexdigest(),
                         hashlib.sha256(payload).hexdigest())
    return info, payload


def inspect_container(path: str | Path, limits: ContainerLimits | None = None) -> dict:
    info, _ = read_container(path, limits)
    return info.to_dict()
