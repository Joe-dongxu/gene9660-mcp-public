"""Execution-free mapping of the Gene-9660 XML input contract.

Field names follow Services.XmlExperSerializer (report section 8). This is a
structural inspection, not the vendor's PcrRunHelper.CheckIsRunEnable. No XML is
silently manufactured from the smaller generic PCR program schema.
"""

from __future__ import annotations

import hashlib
import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path

MAX_XML_BYTES = 4 * 1024 * 1024
MAX_XML_NODES = 20000
INT32_MAX = 2147483647
# Exact names observed in Models.dll's enum fields, not inferred UI labels.
ENUM_NAMES = {
    "ExperimentType": {"Absolute", "Relative", "Snp", "HRM"},
    "RunStageType": {"None", "Cycle", "Holding", "Melting", "Infinite"},
    "AssayTaskType": {"None", "Unknown", "Standard", "Negative", "Positive",
                      "PositiveA11", "PositiveA12", "PositiveA22"},
    "GainType": {"Reference", "Auto", "Custom"},
}


class VendorXmlError(ValueError):
    """An XML value cannot be represented without guessing vendor behavior."""


class _NoDtdBuilder(ET.TreeBuilder):
    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise VendorXmlError("DTDs and entity declarations are not supported")


def vendor_boolean(value: str | None) -> bool:
    """Vendor AsBoolean: missing is false, lower-case comparison without trim."""
    return value is not None and value.lower() == "true"


def _convert_boolean(value: str | None) -> bool:
    # Convert.ToBoolean(string) differs from the vendor's AsBoolean helper.
    if value is None:
        return False
    if value.strip().lower() not in {"true", "false"}:
        raise VendorXmlError("AutomaticThreshold must be true or false")
    return value.strip().lower() == "true"


def parse_timespan_seconds(value: str) -> int:
    """Parse the unambiguous invariant subset of .NET TimeSpan.Parse.

    The original parser uses the process culture. Culture-dependent decimal
    separators are rejected rather than interpreted using the MCP host locale.
    Conversion of TotalSeconds to int truncates fractional seconds toward zero.
    """
    text = value.strip()
    if re.fullmatch(r"[+-]?\d+", text):
        seconds = int(text) * 86400
    else:
        match = re.fullmatch(
            r"(?P<sign>-?)(?:(?P<days>\d+)\.)?(?P<hours>\d{1,2}):"
            r"(?P<minutes>\d{1,2})(?::(?P<seconds>\d{1,2})(?:\.(?P<fraction>\d{1,7}))?)?",
            text,
        )
        if not match:
            raise VendorXmlError(f"Unsupported TimeSpan text: {value!r}; use [d.]hh:mm:ss")
        parts = match.groupdict()
        hours = int(parts["hours"])
        minutes = int(parts["minutes"])
        secs = int(parts["seconds"] or 0)
        if hours > 23 or minutes > 59 or secs > 59:
            raise VendorXmlError(f"Invalid TimeSpan component: {value!r}")
        seconds = int(parts["days"] or 0) * 86400 + hours * 3600 + minutes * 60 + secs
        if parts["sign"]:
            seconds = -seconds
    if seconds < -2147483648 or seconds > INT32_MAX:
        raise VendorXmlError("Holding seconds overflow Int32")
    return seconds


def _float(value: str) -> float:
    # XML source was culture-sensitive. A comma here would be ambiguous with
    # gain lists and decimal/group separators, so only the invariant form maps.
    if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", value.strip()):
        raise VendorXmlError(f"Unsupported numeric text: {value!r}")
    result = float(value)
    if not math.isfinite(result):
        raise VendorXmlError("Numeric values must be finite")
    return result


def _int(value: str) -> int:
    if not re.fullmatch(r"[+-]?\d+", value.strip()):
        raise VendorXmlError(f"Expected an integer, got {value!r}")
    result = int(value)
    if result < -2147483648 or result > INT32_MAX:
        raise VendorXmlError("Integer overflows Int32")
    return result


def _byte(value: str) -> int:
    result = _int(value)
    if not 0 <= result <= 255:
        raise VendorXmlError("Byte value must be between 0 and 255")
    return result


def _enum(value: str, enum_name: str, warnings: list[str]) -> str:
    if value in ENUM_NAMES[enum_name]:
        return value
    if re.fullmatch(r"[+-]?\d+", value.strip()):
        numeric = _int(value)
        if enum_name == "RunStageType" and numeric == 4:
            return "Infinite"
        warnings.append(f"{enum_name} numeric value {numeric} has not been mapped to an enum member")
        return value
    raise VendorXmlError(f"Unknown case-sensitive {enum_name} member: {value!r}")


def parse_vendor_xml(xml: str | bytes) -> dict:
    """Return all recovered XML fields, diagnostics and explicit validation scope.

    Unknown elements are reported (the vendor ignores them); names/IDs remain
    strings and are never filled from a sample file. Missing optional values
    stay absent. ``valid`` means the known syntax mapped without errors.
    """
    raw = xml.encode("utf-8") if isinstance(xml, str) else xml
    if not isinstance(raw, bytes) or len(raw) > MAX_XML_BYTES:
        raise VendorXmlError(f"XML must contain at most {MAX_XML_BYTES} bytes")
    try:
        root = ET.fromstring(raw, parser=ET.XMLParser(target=_NoDtdBuilder()))
    except ET.ParseError as exc:
        raise VendorXmlError(f"Invalid XML: {exc}") from exc
    issues: list[str] = []
    warnings: list[str] = []
    unknown: list[str] = []
    node_count = sum(1 for _ in root.iter())
    if node_count > MAX_XML_NODES:
        raise VendorXmlError("XML node limit exceeded")
    if root.tag != "Experiment":
        raise VendorXmlError("Root element must be exactly Experiment without a namespace")

    def children(element: ET.Element, allowed: set[str], path: str) -> None:
        for child in element:
            if child.tag not in allowed:
                unknown.append(f"{path}/{child.tag}")
        for name in allowed:
            if name not in {"Stage", "Step", "Detector", "Well", "Task", "Threshold"}:
                if len(element.findall(name)) > 1:
                    issues.append(f"{path}/{name} appears more than once")

    def attributes(element: ET.Element, allowed: set[str], path: str) -> None:
        unknown.extend(f"{path}/@{name}" for name in element.attrib if name not in allowed)

    def read(value: str | None, converter, path: str, required: bool = False):
        if value is None:
            if required:
                issues.append(f"Missing {path}")
            return None
        try:
            return converter(value)
        except (ValueError, OverflowError) as exc:
            issues.append(f"{path}: {exc}")
            return None

    def assign_text(element: ET.Element, fields: dict[str, tuple[str, object]], target: dict, path: str) -> None:
        for tag, (key, converter) in fields.items():
            child = element.find(tag)
            if child is not None:
                attributes(child, set(), f"{path}/{tag}")
                children(child, set(), f"{path}/{tag}")
                target[key] = read(child.text or "", converter, f"{path}/{tag}")

    def enum_converter(name: str):
        return lambda value: _enum(value, name, warnings)

    children(root, {"ReferenceDye", "ConcentrationUnit", "Protocol", "Detectors", "Wells", "Thresholds", "Gain"}, "Experiment")
    attributes(root, {"Type", "Name", "Comment"}, "Experiment")
    experiment: dict = {
        "Type": read(root.get("Type"), enum_converter("ExperimentType"), "Experiment/@Type", True),
        "Name": root.get("Name"), "Comment": root.get("Comment"), "PlateType": "Pt96",
    }
    assign_text(root, {"ReferenceDye": ("PassiveReferenceDyeName", str),
                       "ConcentrationUnit": ("ConcentrationUnit", str)}, experiment, "Experiment")
    program: dict = {"Stages": []}
    experiment["Program"] = program
    protocol = root.find("Protocol")
    if protocol is None:
        issues.append("Missing Experiment/Protocol")
    else:
        attributes(protocol, set(), "Experiment/Protocol")
        children(protocol, {"Hotlid", "LiqQuant", "Stages"}, "Experiment/Protocol")
        assign_text(protocol, {"Hotlid": ("CoverTemp", _float), "LiqQuant": ("TubeVolume", _float)}, program, "Experiment/Protocol")
        if program.get("CoverTemp") is not None:
            program["IsCoverEnabled"] = program["CoverTemp"] > 0
        stages = protocol.find("Stages")
        if stages is not None:
            attributes(stages, set(), "Experiment/Protocol/Stages")
            children(stages, {"Stage"}, "Experiment/Protocol/Stages")
        for i, source_stage in enumerate(protocol.findall("Stages/Stage")):
            path = f"Experiment/Protocol/Stages/Stage[{i}]"
            attributes(source_stage, {"Type"}, path)
            children(source_stage, {"CycleCount", "StepTemp", "StepHoldingTime", "Steps"}, path)
            stage = {"Type": read(source_stage.get("Type"), enum_converter("RunStageType"), path + "/@Type", True), "Steps": []}
            assign_text(source_stage, {"CycleCount": ("CycleCount", _int),
                                      "StepTemp": ("StepTemp", _float),
                                      "StepHoldingTime": ("StepHoldingSeconds", parse_timespan_seconds)}, stage, path)
            step_container = source_stage.find("Steps")
            if step_container is not None:
                attributes(step_container, set(), path + "/Steps")
                children(step_container, {"Step"}, path + "/Steps")
            for j, source_step in enumerate(source_stage.findall("Steps/Step")):
                spath = f"{path}/Steps/Step[{j}]"
                attributes(source_step, {"Temp", "Time", "Rate", "Sampling"}, spath)
                children(source_step, {"Dissociation", "SecondTemp", "StepSize", "StepDelayCycle", "GradTemp"}, spath)
                step = {
                    "TargetTemp": read(source_step.get("Temp"), _float, spath + "/@Temp", True),
                    "HoldingSeconds": read(source_step.get("Time"), parse_timespan_seconds, spath + "/@Time", True),
                    "RampRate": read(source_step.get("Rate"), _float, spath + "/@Rate", True),
                    "IsScan": vendor_boolean(source_step.get("Sampling")),
                }
                if "StepTemp" in stage:
                    step["StepTemp"] = stage["StepTemp"]
                if stage["Type"] == "Infinite":
                    step["HoldingSeconds"] = INT32_MAX
                assign_text(source_step, {"Dissociation": ("IsDissociation", vendor_boolean),
                                         "SecondTemp": ("ExtionTargetTemp", _float),
                                         "StepSize": ("StepTemp", _float),
                                         "StepDelayCycle": ("ExtionBeginCycle", _int),
                                         "GradTemp": ("GradTemp", _float)}, step, spath)
                stage["Steps"].append(step)
            if not stage["Steps"]:
                issues.append(f"{path} must contain at least one Step")
            program["Stages"].append(stage)
    if not program["Stages"]:
        issues.append("At least one Stage is required for preparation")

    detectors: list[dict] = []
    experiment["Detectors"] = detectors
    containers = {"Detectors": "Detector", "Wells": "Well", "Thresholds": "Threshold"}
    for container, entry in containers.items():
        node = root.find(container)
        if node is not None:
            attributes(node, set(), "Experiment/" + container)
            children(node, {entry}, "Experiment/" + container)
    for i, source in enumerate(root.findall("Detectors/Detector")):
        path = f"Experiment/Detectors/Detector[{i}]"
        attributes(source, {"Id", "Name", "Dye"}, path)
        children(source, {"EndogenousControl"}, path)
        detector = {"Id": read(source.get("Id"), _int, path + "/@Id", True), "Name": source.get("Name"), "Dye": source.get("Dye")}
        assign_text(source, {"EndogenousControl": ("IsEndogenousControl", vendor_boolean)}, detector, path)
        detectors.append(detector)
    ids = [item["Id"] for item in detectors if item["Id"] is not None]
    if len(ids) != len(set(ids)):
        issues.append("Detector Id values must be unique")
    wells: list[dict] = []
    experiment["Wells"] = wells
    for i, source in enumerate(root.findall("Wells/Well")):
        path = f"Experiment/Wells/Well[{i}]"
        attributes(source, {"Name", "SampleId"}, path)
        children(source, {"Tasks"}, path)
        well: dict = {"Name": source.get("Name"), "SampleId": source.get("SampleId"), "Tasks": []}
        tasks = source.find("Tasks")
        if tasks is not None:
            attributes(tasks, set(), path + "/Tasks")
            children(tasks, {"Task"}, path + "/Tasks")
        if not well["Name"]:
            issues.append(f"Missing {path}/@Name")
        for j, source_task in enumerate(source.findall("Tasks/Task")):
            tpath = f"{path}/Tasks/Task[{j}]"
            attributes(source_task, {"DetectorId", "Type"}, tpath)
            children(source_task, {"Concentration"}, tpath)
            task = {"DetectorId": read(source_task.get("DetectorId"), _int, tpath + "/@DetectorId", True),
                    "Type": read(source_task.get("Type"), enum_converter("AssayTaskType"), tpath + "/@Type", True)}
            assign_text(source_task, {"Concentration": ("KnownConcentration", _float)}, task, tpath)
            if task["DetectorId"] not in ids:
                issues.append(f"{tpath} refers to an absent DetectorId")
            well["Tasks"].append(task)
        wells.append(well)
    well_names = [well["Name"] for well in wells]
    if len(well_names) != len(set(well_names)):
        issues.append("Well names must be unique")
    thresholds: list[dict] = []
    experiment["AssaySettings"] = thresholds
    for i, source in enumerate(root.findall("Thresholds/Threshold")):
        path = f"Experiment/Thresholds/Threshold[{i}]"
        attributes(source, {"AutomaticThreshold", "ChannelIndex", "DetectorName"}, path)
        children(source, set(), path)
        thresholds.append({"AutomaticThreshold": read(source.get("AutomaticThreshold", "false"), _convert_boolean, path + "/@AutomaticThreshold"),
                           "ChannelIndex": read(source.get("ChannelIndex"), _byte, path + "/@ChannelIndex", True),
                           "DetectorName": source.get("DetectorName"),
                           "Threshold": read(source.text or "", _float, path)})
    source_gain = root.find("Gain")
    if source_gain is not None:
        path = "Experiment/Gain"
        attributes(source_gain, {"Type"}, path)
        children(source_gain, {"AutoGainTargetIntensities", "CustomGains"}, path)
        gain = {"GainType": read(source_gain.get("Type"), enum_converter("GainType"), path + "/@Type", True)}
        assign_text(source_gain, {"AutoGainTargetIntensities": ("AutoGainTargetIntensities", lambda s: [_float(v) for v in s.split(",")]),
                                  "CustomGains": ("CustomGains", lambda s: [_byte(v) for v in s.split(",")])}, gain, path)
        experiment["Gain"] = gain
    if unknown:
        warnings.append("Vendor ignores unknown XML content; preparation requires reviewing every unknown path")
    return {"valid": not issues, "structure_valid": not issues, "execution_ready": False,
            "validation_scope": "recovered_xml_fields_only", "device_limits_checked": False,
            "vendor_pre_run_checks_performed": False, "model": experiment,
            "issues": issues, "warnings": warnings, "unknown_paths": unknown,
            "unverified": ["device temperature/ramp/volume limits", "available dye and channel mapping",
                           "exact accepted well names", "vendor full pre-run checks and permissions",
                           "culture-specific numeric parsing", "gain array truncation at actual channel count"],
            "sha256": hashlib.sha256(raw).hexdigest()}


def inspect_vendor_xml(path: str | Path) -> dict:
    source = Path(path).resolve(strict=True)
    if source.suffix.lower() != ".xml":
        raise VendorXmlError("Input extension must be .xml")
    if source.stat().st_size > MAX_XML_BYTES:
        raise VendorXmlError("XML exceeds the configured byte limit")
    with source.open("rb") as stream:
        raw = stream.read(MAX_XML_BYTES + 1)
    result = parse_vendor_xml(raw)
    return {"path": str(source), **result}
