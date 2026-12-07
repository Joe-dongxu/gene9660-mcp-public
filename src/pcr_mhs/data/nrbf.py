"""Bounded, data-only reader for the NRBF records used by Gene-9660.

Reference: Microsoft MS-NRBF. No .NET objects are instantiated, no assembly is
loaded, and no serialization callbacks are run. Object identity and rectangular
array dimensions are retained instead of recursively expanding references.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import struct
from typing import Any


class NrbfError(ValueError):
    """Malformed, unsupported or resource-limit-exceeding NRBF input."""


@dataclass(frozen=True)
class NrbfLimits:
    max_bytes: int = 64 * 1024 * 1024
    max_objects: int = 250_000
    max_records: int = 2_000_000
    max_members: int = 4096
    max_array_elements: int = 4_000_000
    max_total_values: int = 8_000_000
    max_string_bytes: int = 1024 * 1024
    max_depth: int = 128
    max_rank: int = 8


@dataclass
class NrbfDocument:
    root_id: int
    objects: dict[int, Any]
    libraries: dict[int, str]
    record_count: int
    consumed_bytes: int = 0

    def resolve(self, value: Any) -> Any:
        """Resolve one reference, never recursively materialize an object graph."""
        if isinstance(value, dict) and set(value) == {"$ref"}:
            return self.objects[value["$ref"]]
        return value

    @property
    def root(self) -> Any:
        return self.objects[self.root_id]

    def fields(self, value: Any) -> dict[str, Any]:
        value = self.resolve(value)
        return value.get("members", {}) if isinstance(value, dict) else {}

    def member(self, value: Any, name: str, default: Any = None) -> Any:
        return self.resolve(self.fields(value).get(name, default))

    def array(self, value: Any) -> list[Any]:
        value = self.resolve(value)
        if isinstance(value, dict) and value.get("kind") == "array":
            return [self.resolve(item) for item in value["values"]]
        return []

    def collection(self, value: Any) -> list[Any]:
        """Read observed .NET collection backing fields without dropping types."""
        value = self.resolve(value)
        if isinstance(value, dict) and value.get("kind") == "array":
            return self.array(value)
        members = self.fields(value)
        if "Items.Count" in members:
            count = members["Items.Count"]
            if not isinstance(count, int) or not 0 <= count <= len(members):
                raise NrbfError("Invalid custom collection count")
            return [self.resolve(members[f"Items[{index}]"]) for index in range(count)]
        for key in ("_items", "items", "Items", "list", "_list", "Collection`1+items"):
            if key in members:
                items = self.array(members[key])
                size = members.get("_size", len(items))
                if isinstance(size, int) and 0 <= size <= len(items):
                    return items[:size]
        return []

    def properties(self, value: Any) -> dict[str, Any]:
        """Decode the observed bm.a35 string-keyed property bag."""
        members = self.fields(value)
        if "Items" not in members:
            return {}
        keys = self.array(members["Items"])
        if not all(isinstance(key, str) for key in keys):
            raise NrbfError("Property names must be strings")
        return {key: self.scalar(members.get(f"Items.{index}")) for index, key in enumerate(keys)}

    def scalar(self, value: Any) -> Any:
        value = self.resolve(value)
        members = self.fields(value)
        if set(members) == {"value__"}:
            return members["value__"]
        return value


class NrbfReader:
    def __init__(self, data: bytes, limits: NrbfLimits | None = None):
        self.limits = limits or NrbfLimits()
        if len(data) > self.limits.max_bytes:
            raise NrbfError("NRBF byte limit exceeded")
        self.data = memoryview(data)
        self.pos = 0
        self.objects: dict[int, Any] = {}
        self.libraries: dict[int, str] = {}
        self.metadata: dict[int, tuple[str, list[str], list[tuple[int, Any]], int | None]] = {}
        self.references: set[int] = set()
        self.records = self.values = 0

    def _read(self, count: int) -> bytes:
        if count < 0 or self.pos + count > len(self.data):
            raise NrbfError(f"Truncated NRBF at byte {self.pos}")
        result = self.data[self.pos:self.pos + count].tobytes()
        self.pos += count
        return result

    def _number(self, fmt: str) -> Any:
        return struct.unpack("<" + fmt, self._read(struct.calcsize(fmt)))[0]

    def _u8(self) -> int:
        return self._number("B")

    def _i32(self) -> int:
        return self._number("i")

    def _count(self, value: int, maximum: int, label: str) -> int:
        if not 0 <= value <= maximum:
            raise NrbfError(f"Invalid or excessive {label}: {value}")
        return value

    def _reserve(self, count: int) -> None:
        self.values += count
        if self.values > self.limits.max_total_values:
            raise NrbfError("NRBF total value limit exceeded")

    def _string(self) -> str:
        length = 0
        for shift in range(0, 35, 7):
            value = self._u8()
            length |= (value & 0x7f) << shift
            if not value & 0x80:
                self._count(length, self.limits.max_string_bytes, "string length")
                try:
                    return self._read(length).decode("utf-8", errors="strict")
                except UnicodeDecodeError as exc:
                    raise NrbfError("Invalid UTF-8 string") from exc
        raise NrbfError("Invalid 7-bit string length")

    def _put(self, object_id: int, value: Any) -> dict[str, int]:
        if object_id == 0 or object_id in self.objects:
            raise NrbfError(f"Invalid or duplicate object ID {object_id}")
        if len(self.objects) >= self.limits.max_objects:
            raise NrbfError("NRBF object count limit exceeded")
        self.objects[object_id] = value
        return {"$ref": object_id}

    def _primitive(self, kind: int) -> Any:
        formats = {2: "B", 6: "d", 7: "h", 8: "i", 9: "q", 10: "b",
                   11: "f", 12: "q", 13: "Q", 14: "H", 15: "I", 16: "Q"}
        if kind in formats:
            value = self._number(formats[kind])
            # JSON cannot represent IEEE non-finite numbers. Preserve their kind.
            if isinstance(value, float) and not math.isfinite(value):
                return {"$float": repr(value)}
            if kind in (12, 13):
                return {"$timespan_ticks" if kind == 12 else "$datetime_bits": value}
            return value
        if kind == 1:
            value = self._u8()
            if value not in (0, 1):
                raise NrbfError("Invalid Boolean")
            return bool(value)
        if kind == 3:
            first = self._u8()
            count = 1 if first < 0x80 else 2 if first < 0xe0 else 3 if first < 0xf0 else 4
            try:
                return (bytes([first]) + self._read(count - 1)).decode("utf-8")
            except UnicodeDecodeError as exc:
                raise NrbfError("Invalid character") from exc
        if kind in (5, 18):
            return self._string()
        if kind == 17:
            return None
        raise NrbfError(f"Unsupported primitive type {kind}")

    def _type(self, kind: int) -> tuple[int, Any]:
        if kind in (0, 7):
            return kind, self._u8()
        if kind == 3:
            return kind, self._string()
        if kind == 4:
            return kind, (self._string(), self._i32())
        if kind in (1, 2, 5, 6):
            return kind, None
        raise NrbfError(f"Unsupported binary type {kind}")

    def _elements(self, count: int, depth: int) -> list[Any]:
        result: list[Any] = []
        while len(result) < count:
            record = self._u8()
            if record in (13, 14):
                self._tick()
                run = self._u8() if record == 13 else self._i32()
                if not 1 <= run <= count - len(result):
                    raise NrbfError("Invalid array null run")
                result.extend([None] * run)
            else:
                result.append(self._record(record, depth + 1))
        return result

    def _tick(self) -> None:
        self.records += 1
        if self.records > self.limits.max_records:
            raise NrbfError("NRBF record count limit exceeded")

    def _record(self, record: int, depth: int) -> Any:
        self._tick()
        if depth > self.limits.max_depth:
            raise NrbfError("NRBF nesting limit exceeded")
        if record == 12:
            library_id = self._i32()
            if library_id in self.libraries:
                raise NrbfError("Duplicate library ID")
            self.libraries[library_id] = self._string()
            return self._record(self._u8(), depth + 1)
        if record == 9:
            object_id = self._i32()
            self.references.add(object_id)
            return {"$ref": object_id}
        if record == 10:
            return None
        if record == 8:
            return self._primitive(self._u8())
        if record == 6:
            return self._put(self._i32(), self._string())
        if record in (4, 5, 1):
            object_id = self._i32()
            if record == 1:
                metadata_id = self._i32()
                if metadata_id not in self.metadata:
                    raise NrbfError("ClassWithId refers to unknown metadata")
                name, names, types, library_id = self.metadata[metadata_id]
            else:
                name = self._string()
                count = self._count(self._i32(), self.limits.max_members, "member count")
                names = [self._string() for _ in range(count)]
                if len(set(names)) != count:
                    raise NrbfError("Duplicate serialized member names")
                kinds = [self._u8() for _ in range(count)]
                types = [self._type(kind) for kind in kinds]
                library_id = self._i32() if record == 5 else None
                self.metadata[object_id] = (name, names, types, library_id)
            self._reserve(len(names))
            node = {"kind": "class", "class": name, "library_id": library_id, "members": {}}
            reference = self._put(object_id, node)
            for key, (kind, additional) in zip(names, types):
                node["members"][key] = self._primitive(additional) if kind == 0 else self._record(self._u8(), depth + 1)
            return reference
        if record in (7, 15, 16, 17):
            object_id = self._i32()
            lower_bounds: list[int] = []
            if record == 7:
                array_kind = self._u8()
                if array_kind not in range(6):
                    raise NrbfError("Invalid array kind")
                rank = self._count(self._i32(), self.limits.max_rank, "array rank")
                if rank == 0:
                    raise NrbfError("Array rank must be positive")
                shape = [self._count(self._i32(), self.limits.max_array_elements, "array dimension") for _ in range(rank)]
                if array_kind >= 3:
                    lower_bounds = [self._i32() for _ in range(rank)]
                kind, additional = self._type(self._u8())
            else:
                shape = [self._count(self._i32(), self.limits.max_array_elements, "array length")]
                kind, additional = (0, self._u8()) if record == 15 else (1 if record == 17 else 2, None)
            total = self._count(math.prod(shape), self.limits.max_array_elements, "array element count")
            self._reserve(total)
            node = {"kind": "array", "shape": shape, "lower_bounds": lower_bounds or [0] * len(shape),
                    "binary_type": kind, "element_type": additional, "values": []}
            reference = self._put(object_id, node)
            node["values"] = [self._primitive(additional) for _ in range(total)] if kind == 0 else self._elements(total, depth)
            return reference
        raise NrbfError(f"Unsupported NRBF record {record} at byte {self.pos - 1}")

    def parse(self, *, allow_trailing: bool = False) -> NrbfDocument:
        if self._u8() != 0:
            raise NrbfError("Missing NRBF SerializedStreamHeader")
        root_id, header_id, major, minor = (self._i32() for _ in range(4))
        if (major, minor) != (1, 0):
            raise NrbfError(f"Unsupported NRBF version {major}.{minor}")
        while True:
            record = self._u8()
            if record == 11:
                break
            if record == 12:
                self._tick()
                library_id = self._i32()
                if library_id in self.libraries:
                    raise NrbfError("Duplicate library ID")
                self.libraries[library_id] = self._string()
            else:
                self._record(record, 0)
        if self.pos != len(self.data) and not allow_trailing:
            raise NrbfError("Unexpected trailing bytes after MessageEnd")
        if root_id not in self.objects:
            raise NrbfError("Missing root object")
        missing = self.references - self.objects.keys()
        if missing:
            raise NrbfError(f"Unresolved NRBF object references: {sorted(missing)[:5]}")
        return NrbfDocument(root_id, self.objects, self.libraries, self.records, self.pos)


def parse_nrbf(data: bytes, limits: NrbfLimits | None = None) -> NrbfDocument:
    return NrbfReader(data, limits).parse()


def parse_nrbf_streams(data: bytes, limits: NrbfLimits | None = None, max_streams: int = 4) -> list[NrbfDocument]:
    """Calibration samples contain model and metadata as separate NRBF streams."""
    documents: list[NrbfDocument] = []
    offset = 0
    while offset < len(data):
        if len(documents) >= max_streams:
            raise NrbfError("NRBF stream count limit exceeded")
        document = NrbfReader(data[offset:], limits).parse(allow_trailing=True)
        documents.append(document)
        offset += document.consumed_bytes
    return documents
