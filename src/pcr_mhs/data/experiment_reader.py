"""Read stored experiments and templates without executing vendor code."""
from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .containers import ContainerError, ContainerInfo, read_container
from .nrbf import NrbfDocument, NrbfError, parse_nrbf_streams
from .provenance import provenance


READ_MAX_PROJECTED_NODES = 500_000
READ_MAX_PROJECTED_TEXT_CHARS = 8_000_000


@dataclass
class ProjectionBudget:
    """A shared budget charges every expanded occurrence, including references."""
    max_nodes: int = READ_MAX_PROJECTED_NODES
    max_text_chars: int = READ_MAX_PROJECTED_TEXT_CHARS
    parent: "ProjectionBudget | None" = None
    nodes: int = 0
    text_chars: int = 0

    def consume(self, value: Any = None) -> None:
        self.nodes += 1
        if self.nodes > self.max_nodes:
            raise NrbfError("Requested view exceeds shared projection node limit")
        if isinstance(value, str):
            self.text(value)
        if self.parent is not None:
            self.parent.consume(value)

    def text(self, value: str) -> None:
        self.text_chars += len(value)
        if self.text_chars > self.max_text_chars:
            raise NrbfError("Requested view exceeds shared projection text limit")

    def key(self, value: str) -> None:
        self.text(value)
        if self.parent is not None:
            self.parent.key(value)


def plain(document: NrbfDocument, value: Any, *, max_nodes: int = 500_000,
          max_depth: int = 48, budget: ProjectionBudget | None = None) -> Any:
    """Expand a bounded view; cycles become explicit references."""
    budget = budget if budget is not None else ProjectionBudget(max_nodes=max_nodes)

    def visit(item: Any, active: frozenset[int], depth: int) -> Any:
        budget.consume(item)
        if depth > max_depth:
            raise NrbfError("Requested view exceeds projection depth limit")
        if isinstance(item, dict) and set(item) == {"$ref"}:
            object_id = item["$ref"]
            if object_id in active:
                return {"$ref": object_id}
            return visit(document.resolve(item), active | {object_id}, depth + 1)
        if isinstance(item, dict) and item.get("kind") == "class":
            members = item["members"]
            if set(members) == {"value__"}:
                return members["value__"]
            budget.key(item["class"])
            for key in members:
                budget.key(key)
            return {"__class__": item["class"], **{key: visit(value, active, depth + 1) for key, value in members.items()}}
        if isinstance(item, dict) and item.get("kind") == "array":
            return {"shape": item["shape"], "lower_bounds": item["lower_bounds"],
                    "values": [visit(value, active, depth + 1) for value in item["values"]]}
        if isinstance(item, dict):
            for key in item:
                budget.key(key)
            return {key: visit(value, active, depth + 1) for key, value in item.items()}
        if isinstance(item, list):
            return [visit(value, active, depth + 1) for value in item]
        return item

    return visit(value, frozenset(), 0)


def _date(value: Any) -> Any:
    if not isinstance(value, dict) or "$datetime_bits" not in value:
        return value
    bits = value["$datetime_bits"]
    ticks, kind = bits & ((1 << 62) - 1), bits >> 62
    try:
        dt = datetime(1, 1, 1) + timedelta(microseconds=ticks // 10)
        return {"iso": dt.isoformat(), "dotnet_kind_bits": kind, "raw_bits": bits,
                "timezone": "UTC" if kind == 1 else "unspecified_or_local"}
    except OverflowError:
        return value


@dataclass
class ExperimentDocument:
    info: ContainerInfo
    document: NrbfDocument
    metadata_streams: list[NrbfDocument]

    @property
    def properties(self) -> dict:
        doc = self.document
        props = doc.member(doc.root, "Properties")
        return doc.properties(doc.member(props, "Properties"))

    def _path(self, *parts: str) -> Any:
        value = self.document.root
        for part in parts:
            value = self.document.member(value, part)
        return value

    def _collection(self, *parts: str) -> list[Any]:
        return self.document.collection(self._path(*parts))

    def summary(self) -> dict:
        doc = self.document
        props, root = self.properties, doc.root
        run = self._path("RunInfo")
        raw = self._collection("RawData")
        shapes = Counter()
        for record in raw:
            array = doc.member(record, "RawIntensities")
            if isinstance(array, dict) and array.get("kind") == "array":
                shapes[tuple(array["shape"])] += 1
        versions = provenance(self.info, schema=doc.member(root, "schema"),
                              software_version=props.get("SoftVersion"), file_version=props.get("FileVersion"),
                              run_fluorescence_version=doc.member(root, "RunFlrIntensityVersion"))
        result = self._path("Analysis", "Result")
        return {"kind": "stored_experiment_or_template", "provenance": versions,
                "name": props.get("Name"), "experiment_type": doc.member(self._path("Properties"), "ExperimentType"),
                "valid_channel_count": doc.member(self._path("Properties"), "ValidChannelCount"),
                "run_state_stored": doc.member(root, "RunState"),
                "run_info": {key: _date(doc.member(run, key)) for key in ("SerialNo", "StartTime", "EndTime", "InstrumentVersion", "ProgramIsNull")},
                "counts": {"wells": len(self._collection("Plate", "Wells")), "samples": len(self._collection("Samples")),
                           "dyes": len(self._collection("Dyes")), "detectors": len(self._collection("Detectors")),
                           "stages": len(self._collection("Program", "Stages")), "raw_records": len(raw),
                           "temperature_records": len(self._collection("RunInfo", "Temps"))},
                "raw_array_shapes": [{"shape": list(shape), "record_count": count} for shape, count in shapes.items()],
                "stored_result_categories": [key for key, value in doc.fields(result).items() if key != "schema" and value is not None],
                "schema": doc.member(root, "schema"), "libraries": list(doc.libraries.values()),
                "is_use_calibrated_intensities": doc.member(root, "IsUseCaliIntensities"),
                "warnings": ["Values are read from the saved file; no Ct, concentration, HRM or diagnostic result is recomputed.",
                             "Array coordinates retain serialized order. Unverified axis or enum semantics are not assigned."]}

    def _page(self, records: list[Any], offset: int, limit: int) -> dict:
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            raise ValueError("offset must be a nonnegative integer")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        return {"total": len(records), "offset": offset, "limit": limit,
                "has_more": offset + limit < len(records), "records": records[offset:offset + limit]}

    def _result_objects(self) -> list[tuple[str, Any]]:
        doc = self.document
        result = self._path("Analysis", "Result")
        queue = deque()
        seen: set[int] = set()
        records: list[tuple[str, Any]] = []
        traversal_budget = ProjectionBudget()

        def enqueue(path: str, item: Any, depth: int) -> None:
            # Charge before retaining a path in the queue, including paths to
            # aliases that will subsequently be removed by the identity check.
            traversal_budget.consume(path)
            if depth > 48:
                raise NrbfError("Result traversal exceeds projection depth limit")
            queue.append((path, item, depth))

        for key, value in doc.fields(result).items():
            if key != "schema" and value is not None:
                enqueue(f"Analysis.Result.{key}", value, 0)
        while queue:
            path, item, depth = queue.popleft()
            value = doc.resolve(item)
            # Custom collection helpers resolve references; use node identity so
            # a collection that contains itself cannot keep re-enqueuing itself.
            marker = id(value)
            if marker in seen:
                continue
            seen.add(marker)
            fields = doc.fields(value)
            if not fields:
                continue
            collection = doc.collection(value)
            if "Items.Count" in fields or "_items" in fields:
                for index, child in enumerate(collection):
                    enqueue(f"{path}[{index}]", child, depth + 1)
                continue
            for key in fields:
                traversal_budget.consume(key)
            scalar_fields = {key: doc.scalar(value) for key, value in fields.items()
                             if key != "schema" and not (isinstance(doc.scalar(value), dict) and doc.scalar(value).get("kind") in ("class", "array"))}
            if scalar_fields:
                records.append((path, value))
            for key, child in fields.items():
                child_value = doc.resolve(child)
                if isinstance(child_value, dict) and child_value.get("kind") == "class":
                    enqueue(f"{path}.{key}", child, depth + 1)
        return records

    def _section_records(self, section: str) -> list[tuple[str, Any]]:
        if section == "data":
            records = self._collection("RawData")
            source = "RawData"
        elif section == "temperatures":
            records = self._collection("RunInfo", "Temps")
            source = "RunInfo.Temps"
        elif section == "plate":
            records = self._collection("Plate", "Wells")
            source = "Plate.Wells"
        elif section == "program":
            records = self._collection("Program", "Stages")
            source = "Program.Stages"
        elif section == "results":
            return self._result_objects()
        else:
            raise ValueError("Unsupported data section")
        return [(f"{source}[{index}]", value) for index, value in enumerate(records)]

    def iter_records(self, section: str, *, budget: ProjectionBudget | None = None):
        """Stream records with one cumulative budget and a per-record ceiling."""
        shared = budget if budget is not None else ProjectionBudget()
        for path, value in self._section_records(section):
            record_budget = ProjectionBudget(parent=shared)
            yield {"source": path, "stored": plain(self.document, value, budget=record_budget)}

    def read(self, section: str = "data", offset: int = 0, limit: int = 100) -> dict:
        if section == "summary":
            return self.summary()
        page = self._page(self._section_records(section), offset, limit)
        # The budget belongs to the entire response, not to each record. Every
        # repeated reference is charged again when its data is expanded.
        budget = ProjectionBudget()
        page["records"] = [{"source": path, "stored": plain(self.document, value, budget=budget)}
                           for path, value in page["records"]]
        context = {"analysis": "stored_values_only"} if section == "results" else {"units": "serialized_values_preserved"}
        return {"section": section, "source_sha256": self.info.sha256, **context, **page}

    def curves(self, channel_index: int | None = None, well_index: int | None = None,
               field: str = "RawIntensities", offset: int = 0, limit: int = 100) -> dict:
        if field not in ("RawIntensities", "Intensities"):
            raise ValueError("field must be RawIntensities or Intensities")
        for name, value in (("channel_index", channel_index), ("well_index", well_index)):
            if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value < 0):
                raise ValueError(f"{name} must be a nonnegative serialized array index")
        self._page([], offset, limit)
        doc = self.document
        records = self._collection("RawData")
        arrays = [doc.member(record, field) for record in records]
        available = [array for array in arrays if isinstance(array, dict) and array.get("kind") == "array"]
        if not available:
            return {"field": field, "source_sha256": self.info.sha256,
                    "axis_semantics": "serialized_indices_no_unverified_well_labels", **self._page([], offset, limit)}
        shape, bounds = available[0]["shape"], available[0]["lower_bounds"]
        if len(shape) != 2 or any(array["shape"] != shape or array["lower_bounds"] != bounds for array in available):
            raise NrbfError("Curve view requires consistent rank-two stored arrays; use data view for this file")
        channels, wells = shape
        lower_c, lower_w = bounds
        if channel_index is not None and not lower_c <= channel_index < lower_c + channels:
            raise ValueError("Requested serialized array index is outside the stored shape")
        if well_index is not None and not lower_w <= well_index < lower_w + wells:
            raise ValueError("Requested serialized array index is outside the stored shape")
        width = wells if well_index is None else 1
        total = (channels if channel_index is None else 1) * width
        coordinates = [(lower_c + index // width if channel_index is None else channel_index,
                        lower_w + index % width if well_index is None else well_index)
                       for index in range(offset, min(total, offset + limit))]
        if len(coordinates) * len(available) > 500_000:
            raise NrbfError("Curve view exceeds point limit; request fewer curves")
        points: dict[tuple[int, int], list[dict]] = {coordinate: [] for coordinate in coordinates}
        for record_index, record in enumerate(records):
            array = arrays[record_index]
            if not isinstance(array, dict) or array.get("kind") != "array":
                continue
            for c, w in coordinates:
                value = array["values"][(c - lower_c) * wells + (w - lower_w)]
                points[c, w].append({"record_index": record_index, "stage_index_stored": doc.member(record, "StageIndex"),
                                     "cycle_index_stored": doc.member(record, "CycleIndex"), "temperature_stored": doc.member(record, "Temp"), "value": value})
        curves = [{"array_axis0_index": c, "array_axis1_index": w, "points": values} for (c, w), values in sorted(points.items())]
        return {"field": field, "source_sha256": self.info.sha256, "axis_semantics": "serialized_indices_no_unverified_well_labels",
                "total": total, "offset": offset, "limit": limit, "has_more": offset + limit < total, "records": curves}

    def graph(self) -> dict:
        return {"provenance": self.summary()["provenance"], "streams": [
            {"root_id": item.root_id, "libraries": item.libraries, "objects": item.objects}
            for item in [self.document, *self.metadata_streams]]}


def read_experiment(path: str | Path) -> ExperimentDocument:
    info, payload = read_container(path)
    if info.kind != "experiment_or_template":
        raise ContainerError("Expected a pcrfqd0001 experiment or template container")
    documents = parse_nrbf_streams(payload)
    root = documents[0].fields(documents[0].root)
    if not {"Properties", "Program", "Plate"}.issubset(root):
        raise NrbfError("Unrecognized experiment root member layout")
    return ExperimentDocument(info, documents[0], documents[1:])


def read_software_settings(path: str | Path, keys: list[str] | None = None) -> dict:
    info, payload = read_container(path)
    if info.kind != "software_settings":
        raise ContainerError("Expected a setting001 container")
    doc = parse_nrbf_streams(payload)[0]
    properties = doc.properties(doc.member(doc.root, "Properties"))
    if keys is None:
        safe = {key: value for key, value in properties.items() if not any(term in key.lower() for term in ("password", "secret", "token"))}
    else:
        safe = {key: properties.get(key) for key in keys if not any(term in key.lower() for term in ("password", "secret", "token"))}
    return {"source": info.to_dict(), "properties": safe, "missing_keys": [key for key in (keys or []) if key not in properties]}
