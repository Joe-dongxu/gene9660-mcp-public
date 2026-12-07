"""Inspect calibration artifacts; do not apply calibration or load vendor DLLs."""
from __future__ import annotations

import configparser
import hashlib
from pathlib import Path
from typing import Any

from pcr_mhs.data.containers import ContainerError, read_container
from pcr_mhs.data.nrbf import parse_nrbf_streams


def _ini(path: Path, include_data: bool) -> dict:
    with path.open("rb") as stream:
        content = stream.read(1024 * 1024 + 1)
    if len(content) > 1024 * 1024:
        raise ContainerError("Calibration INI file size limit exceeded")
    try:
        text = content.decode("utf-8-sig")
        encoding = "utf-8-sig"
    except UnicodeDecodeError:
        text = content.decode("gb18030")
        encoding = "gb18030"
    parser = configparser.ConfigParser(interpolation=None, strict=True)
    parser.optionxform = str
    sectionless = not any(line.lstrip().startswith("[") for line in text.splitlines())
    parser.read_string("[settings]\n" + text if sectionless else text)
    values = {section: dict(parser.items(section)) for section in parser.sections()}
    result = {"kind": "gain_settings_ini", "source": {"path": str(path), "filename": path.name,
              "sha256": hashlib.sha256(content).hexdigest(), "file_size": len(content)},
              "schema": None, "metadata": {}, "sections": {key: list(items) for key, items in values.items()},
              "text_encoding": encoding, "sectionless": sectionless,
              "compatibility_verified": False, "write_supported": False}
    if include_data:
        result["stored_data"] = values
    return result


def read_calibration(path: str | Path, include_data: bool = False) -> dict[str, Any]:
    source = Path(path).resolve(strict=True)
    if source.suffix.lower() == ".ini":
        return _ini(source, include_data)
    info, payload = read_container(source)
    if info.kind not in ("baseline", "crosstalk", "dye_configuration"):
        raise ContainerError("Expected a baseline, crosstalk, dye or gain-settings artifact")
    streams = parse_nrbf_streams(payload)
    doc = streams[0]
    metadata: dict = {}
    for extra in streams[1:]:
        metadata.update(extra.properties(extra.root))
    arrays = [{"object_id": oid, "shape": value["shape"], "lower_bounds": value["lower_bounds"],
               "element_count": len(value["values"]), "binary_type": value["binary_type"], "element_type": value["element_type"]}
              for oid, value in doc.objects.items() if isinstance(value, dict) and value.get("kind") == "array"]
    scalar_fields = {key: doc.scalar(value) for key, value in doc.fields(doc.root).items()
                     if not isinstance(doc.scalar(value), dict)}
    result = {"kind": info.kind, "source": info.to_dict(), "schema": doc.member(doc.root, "schema"),
              "serialized_class": doc.root.get("class") if isinstance(doc.root, dict) else None,
              "metadata": metadata, "stored_scalar_fields": scalar_fields, "arrays": arrays,
              "stream_count": len(streams), "libraries": list(doc.libraries.values()),
              "compatibility_verified": False, "write_supported": False,
              "warnings": ["A readable calibration file does not establish suitability for the connected instrument or experiment.",
                           "SaveTime and schema are stored provenance, not a validity or expiry determination."]}
    if include_data:
        result["stored_data"] = [{"root_id": item.root_id, "objects": item.objects, "libraries": item.libraries} for item in streams]
    return result


def inspect_calibration(path: str | Path) -> dict:
    return read_calibration(path, include_data=False)
