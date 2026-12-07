"""Lossless graph JSON and source-labelled, spreadsheet-safe CSV exports."""
from __future__ import annotations

import csv
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import Any

from .experiment_reader import ExperimentDocument, ProjectionBudget, read_experiment
from .nrbf import NrbfError


EXPORT_MAX_PROJECTED_NODES = 5_000_000
EXPORT_MAX_PROJECTED_TEXT_CHARS = 32_000_000
EXPORT_MAX_BYTES = 256 * 1024 * 1024


class _BoundedWriter:
    def __init__(self, stream, initial_bytes: int = 0):
        self.stream = stream
        self.written_bytes = initial_bytes

    def write(self, value: str):
        size = len(value.encode("utf-8"))
        if self.written_bytes + size > EXPORT_MAX_BYTES:
            raise NrbfError("Export exceeds output byte limit")
        result = self.stream.write(value)
        self.written_bytes += size
        return result


def _cell(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def _leaves(value: Any, path: str = ""):
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _leaves(item, f"{path}.{key}" if path else key)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _leaves(item, f"{path}[{index}]")
    else:
        yield path, value


@contextmanager
def _exclusive_output(path: Path, encoding: str):
    """Publish only a completed file, using a no-overwrite hard-link commit."""
    if path.exists():
        raise FileExistsError(str(path))
    temporary = tempfile.NamedTemporaryFile(mode="w", encoding=encoding, newline="",
                                            prefix=".gene9660-export-", suffix=".tmp",
                                            dir=path.parent, delete=False)
    temporary_path = Path(temporary.name)
    try:
        with temporary:
            yield temporary
            temporary.flush()
            os.fsync(temporary.fileno())
        os.link(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


def export_experiment(document: ExperimentDocument | str | Path, destination: str | Path,
                      format: str = "json", section: str = "all") -> dict:
    if not isinstance(document, ExperimentDocument):
        document = read_experiment(document)
    if format not in ("json", "csv") or section not in ("all", "data", "results", "temperatures"):
        raise ValueError("Unsupported export format or section")
    output = Path(destination).resolve()
    if output == Path(document.info.path).resolve():
        raise ValueError("Cannot overwrite the source file")
    output.parent.mkdir(parents=True, exist_ok=True)
    budget = ProjectionBudget(max_nodes=EXPORT_MAX_PROJECTED_NODES,
                              max_text_chars=EXPORT_MAX_PROJECTED_TEXT_CHARS)
    with _exclusive_output(output, "utf-8" if format == "json" else "utf-8-sig") as raw_stream:
        stream = _BoundedWriter(raw_stream, initial_bytes=3 if format == "csv" else 0)
        if format == "json":
            if section == "all":
                # Object-table export retains references; it never expands them.
                content = {"summary": document.summary(), "data": document.graph()}
                json.dump(content, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            else:
                stream.write('{"summary":')
                json.dump(document.summary(), stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
                stream.write(',"section":')
                json.dump(section, stream)
                stream.write(',"records":[')
                for index, record in enumerate(document.iter_records(section, budget=budget)):
                    if index:
                        stream.write(",")
                    json.dump(record, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
                stream.write("]}")
            rows = None
        else:
            writer = csv.writer(stream)
            writer.writerow(["source_sha256", "section", "source_path", "field", "stored_value"])
            rows = 0
            sections = ("data", "results", "temperatures") if section == "all" else (section,)
            for current in sections:
                for record in document.iter_records(current, budget=budget):
                    for field, value in _leaves(record["stored"]):
                        writer.writerow([document.info.sha256, current, _cell(record["source"]), _cell(field), _cell(value)])
                        rows += 1
    digest = hashlib.sha256()
    with output.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return {"path": str(output), "format": format, "section": section, "size": output.stat().st_size,
            "sha256": digest.hexdigest(), "source_sha256": document.info.sha256, "csv_data_rows": rows,
            "analysis": "stored_values_only"}
