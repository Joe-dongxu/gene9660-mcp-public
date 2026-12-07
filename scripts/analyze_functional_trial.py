"""Analyze an existing functional-trial journal without touching the instrument.

Only packet_received/t observations become temperature rows. Repeated runtime
snapshots remain supporting state evidence, never additional measurements.
An active trial stays in_progress unless --final is explicitly supplied.
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone, timedelta
import hashlib
import json
from pathlib import Path
import statistics
from collections import Counter
import math


TEMPERATURE_FIELDS = (
    "left_temperature_c", "middle_temperature_c", "right_temperature_c",
    "cover_temperature_c", "target_temperature_c",
)


def timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def read_journal(path: Path) -> tuple[list[dict], dict]:
    """Take one file snapshot; tolerate only an unfinished last JSON line."""
    content = path.read_bytes()
    lines = content.decode("utf-8-sig").splitlines()
    events = []
    unfinished = False
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            if index == len(lines) - 1 and not content.endswith((b"\n", b"\r")):
                unfinished = True
            else:
                raise
    return events, {
        "path": str(path.resolve()), "snapshot_bytes": len(content),
        "snapshot_sha256": hashlib.sha256(content).hexdigest(),
        "parsed_events": len(events), "unfinished_last_line_ignored": unfinished,
    }


def decode_runtime(body_hex: str) -> dict:
    # Same offsets as native PacketParser and FunctionalTrialHost observer.
    body = bytes.fromhex(body_hex)
    if len(body) not in (18, 20, 24):
        raise ValueError(f"Unsupported t body length: {len(body)}")
    return {
        "left_temperature_c": (body[0] * 100 + body[1]) / 10,
        "middle_temperature_c": (body[2] * 100 + body[3]) / 10,
        "right_temperature_c": (body[4] * 100 + body[5]) / 10,
        "cover_temperature_c": body[6] * 100 + body[7],
        "target_temperature_c": (body[14] * 100 + body[15]) / 10,
        "stage_raw": body[8], "step_raw": body[9],
        "cycle_index": body[10] - 1, "cycle_count": body[17],
        "remaining_step_seconds": body[11] * 3600 + body[12] * 60 + body[13],
        "cover_state_raw": body[16], "body_hex": body_hex,
    }


def temperature_stats(rows: list[dict]) -> dict:
    return {
        field: {
            "minimum": min(row[field] for row in rows),
            "maximum": max(row[field] for row in rows),
            "last": rows[-1][field],
        } for field in TEMPERATURE_FIELDS
    } if rows else {}


def phase_segments(rows: list[dict]) -> list[dict]:
    groups: list[list[dict]] = []
    previous = None
    for row in rows:
        key = tuple(row[field] for field in
                    ("stage_raw", "step_raw", "cycle_index", "target_temperature_c"))
        if key != previous:
            groups.append([])
            previous = key
        groups[-1].append(row)
    return [{
        "stage_raw": group[0]["stage_raw"], "step_raw": group[0]["step_raw"],
        "cycle_index": group[0]["cycle_index"],
        "target_temperature_c": group[0]["target_temperature_c"],
        "first_elapsed_seconds": group[0]["elapsed_seconds"],
        "last_elapsed_seconds": group[-1]["elapsed_seconds"],
        "packet_count": len(group),
        "last_remaining_step_seconds": group[-1]["remaining_step_seconds"],
        "temperature_observations": temperature_stats(group),
    } for group in groups]


def program_requirements(program: dict | None) -> tuple[dict, list[str]]:
    """Read requirements from the actual run event; never substitute a test plan."""
    errors = []
    if not isinstance(program, dict):
        return {}, ["run_invoking.program is missing"]
    schema = "legacy_preheat_cycles"
    if "stages" in program:
        # The scoped host preserves the prepared MCP ProgramDocument verbatim.
        # Support the actual two-stage topology, without guessing how a more
        # general document maps onto the instrument's stage/step counters.
        stages = program["stages"]
        if not isinstance(stages, list) or len(stages) != 2 or not all(isinstance(stage, dict) for stage in stages):
            return {}, ["The report requires exactly two stages for this thermal trial"]
        initial, cycle = stages
        initial_steps, cycle_steps = initial.get("steps"), cycle.get("steps")
        if initial.get("repetitions") != 1 or not isinstance(initial_steps, list) or len(initial_steps) != 1 or not isinstance(initial_steps[0], dict):
            return {}, ["The first stage must contain one step with one repetition"]
        if not isinstance(cycle_steps, list) or not cycle_steps or not all(isinstance(step, dict) for step in cycle_steps):
            return {}, ["The cycling stage must contain explicit step objects"]
        program = {
            "preheat_c": initial_steps[0].get("temperature_c"),
            "preheat_seconds": initial_steps[0].get("hold_seconds"),
            "cycles": cycle.get("repetitions"),
            "cycle_steps": [[step.get("temperature_c"), step.get("hold_seconds")] for step in cycle_steps],
        }
        schema = "mcp_program_document_two_stages"
    for field in ("preheat_c", "preheat_seconds", "cycles", "cycle_steps"):
        if field not in program:
            errors.append(f"Missing program field: {field}")
    if errors:
        return {}, errors
    numeric = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)
    if not numeric(program["preheat_c"]) or not numeric(program["preheat_seconds"]) or program["preheat_seconds"] <= 0:
        errors.append("Invalid preheat metadata")
    cycles = program["cycles"]
    if not isinstance(cycles, int) or isinstance(cycles, bool) or cycles < 1:
        errors.append("Invalid cycle count")
    steps = program["cycle_steps"]
    if not isinstance(steps, list) or not steps or any(
        not isinstance(step, list) or len(step) != 2 or
        not all(numeric(v) for v in step) or step[1] <= 0 for step in steps
    ):
        errors.append("Invalid cycle step metadata")
    if errors:
        return {}, errors
    return {
        "source_schema": schema,
        "preheat_c": float(program["preheat_c"]), "preheat_seconds": program["preheat_seconds"],
        "cycles": cycles, "cycle_steps": steps,
        "targets_c": sorted({float(program["preheat_c"]), *(float(s[0]) for s in steps)}),
        "programmed_hold_seconds": program["preheat_seconds"] + cycles * sum(s[1] for s in steps),
    }, []


def describe_program(program: dict | None) -> str:
    requirements, errors = program_requirements(program)
    if errors:
        return "程序元数据缺失或不可解析，不能据此判断循环完整性。"
    steps = " → ".join(f"{temperature:g}℃ {seconds:g} 秒" for temperature, seconds in requirements["cycle_steps"])
    return (f"恒温段 {requirements['preheat_c']:g}℃ {requirements['preheat_seconds']:g} 秒；"
            f"变温段 {steps}，共 {requirements['cycles']} 个循环。")


def analyze_fluorescence(events: list[dict], program: dict | None, final: bool = False) -> tuple[dict, list[dict]]:
    """Decode only real l packets using an explicitly recorded native profile.

    Each packet and all eleven readings per well remain independent. No missing
    cycle, well, channel, or sample is synthesized. A thermal completion flag is
    deliberately not an input to the acquisition acceptance checks.
    """
    from pcr_mhs.protocol.parsers import InstrumentFeature, parse_fluorescence

    program = program or {}
    run_event = next((event for event in events if event["event"] == "run_invoking"), None)
    started = timestamp(run_event["observed_at"]) if run_event else None
    configuration_event = next((event for event in events if event["event"] == "fluorescence_configuration"), None)
    configuration = configuration_event["data"] if configuration_event else {}
    profile = configuration.get("profile")
    profile_errors = []
    feature = None
    if isinstance(profile, dict):
        try:
            feature = InstrumentFeature(**{field: profile.get(field) for field in
                ("well_count", "is_2014", "continuous_collection")})
            if any(getattr(feature, field) is None for field in ("well_count", "is_2014", "continuous_collection")):
                raise ValueError("Native fluorescence feature profile is incomplete")
        except (ValueError, TypeError) as error:
            profile_errors.append(str(error))
            feature = None
    else:
        profile_errors.append("No explicit native fluorescence profile was recorded")
    expected_channels = configuration.get("expected_channels_raw")
    channels_valid = isinstance(expected_channels, list) and bool(expected_channels) and all(
        isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 255 for value in expected_channels
    ) and len(set(expected_channels)) == len(expected_channels)
    expected_channels = expected_channels if channels_valid else []
    labels = configuration.get("well_labels")
    well_labels = labels if feature is not None and isinstance(labels, list) and len(labels) == feature.well_count and all(isinstance(v, str) for v in labels) else None
    mapping_rows = configuration.get("stage_index_mapping", [])
    stage_raw_by_program = {}
    mapping_valid = isinstance(mapping_rows, list) and bool(mapping_rows)
    if mapping_valid:
        for mapping in mapping_rows:
            if not isinstance(mapping, dict) or not all(isinstance(mapping.get(key), int) and not isinstance(mapping[key], bool) for key in ("stage_raw", "program_stage_index")):
                mapping_valid = False
                break
            if mapping["program_stage_index"] in stage_raw_by_program:
                mapping_valid = False
                break
            stage_raw_by_program[mapping["program_stage_index"]] = mapping["stage_raw"]
    requested_points, ambiguous_stages = [], []
    for stage_index, stage in enumerate(program.get("stages", [])):
        acquire_steps = [index for index, step in enumerate(stage.get("steps", [])) if step.get("acquire") is True]
        repetitions = stage.get("repetitions")
        if not acquire_steps or not isinstance(repetitions, int) or isinstance(repetitions, bool) or repetitions < 1:
            continue
        if len(acquire_steps) > 1:
            ambiguous_stages.append(stage_index)
        for cycle in range(repetitions):
            for channel in expected_channels:
                requested_points.append({"program_stage_index": stage_index, "stage_raw": stage_raw_by_program.get(stage_index), "cycle_index": cycle,
                                         "channel_raw": channel, "requested_step_indices": acquire_steps})
    acquisition_requested = any(step.get("acquire") is True for stage in program.get("stages", []) for step in stage.get("steps", []))
    acquisition_requested = acquisition_requested or program.get("fluorescence_acquisition") is True
    raw_packets, decoded, errors = [], [], []
    for event_index, event in enumerate(events):
        if event["event"] != "packet_received" or event["data"].get("command") != "l" or started is None:
            continue
        observed = timestamp(event["observed_at"])
        if observed < started:
            continue
        packet_index = len(raw_packets)
        raw_packets.append(event)
        if feature is None:
            continue
        try:
            body = bytes.fromhex(event["data"]["body_hex"])
            values = parse_fluorescence(body, feature)
            all_values = [value for well in values["raw_readings"] for value in well]
            decoded.append({
                "packet_index": packet_index, "source_event_index": event_index,
                "observed_at": event["observed_at"], "elapsed_seconds": round((observed - started).total_seconds(), 6),
                "body_length": len(body), "body_sha256": hashlib.sha256(body).hexdigest(),
                "stage_raw": values["stage_raw"], "cycle_index": values["cycle"],
                "channel_raw": values["channel_raw"], "temperature_c": values["temperature_c"],
                "channel_temperature_c": values["channel_temperature_c"], "well_count": values["well_count"],
                "samples_per_well": values["samples_per_well"], "gain_raw": values["gain_raw"],
                "coefficient_k_raw": values["coefficient_k_raw"], "raw_readings": values["raw_readings"],
                "well_labels": well_labels,
                "raw_adc_minimum": min(all_values), "raw_adc_maximum": max(all_values),
                "raw_adc_value_count": len(all_values),
            })
        except (KeyError, ValueError, TypeError) as error:
            errors.append({"packet_index": packet_index, "observed_at": event["observed_at"], "error": str(error)})
    counts = Counter((packet["stage_raw"], packet["cycle_index"], packet["channel_raw"]) for packet in decoded)
    expected_keys = {(point["stage_raw"], point["cycle_index"], point["channel_raw"]) for point in requested_points}
    for point in requested_points:
        point["observed_packet_count"] = counts[(point["stage_raw"], point["cycle_index"], point["channel_raw"])]
        point["observed"] = point["observed_packet_count"] > 0
    stage_mapping = configuration.get("stage_index_mapping_verified") is True and mapping_valid and all(point["stage_raw"] is not None for point in requested_points)
    checks = {
        "acquisition_requested_in_actual_program": acquisition_requested,
        "explicit_native_feature_profile": feature is not None,
        "expected_channels_explicit": channels_valid,
        "stage_index_mapping_verified": stage_mapping,
        "one_acquisition_step_per_stage_unambiguous": not ambiguous_stages,
        "real_l_packet_received": bool(raw_packets),
        "all_received_l_packets_decoded": bool(raw_packets) and len(decoded) == len(raw_packets) and not errors,
        "valid_well_and_sample_dimensions": bool(decoded) and all(
            packet["samples_per_well"] == 11 and packet["raw_adc_value_count"] == packet["well_count"] * 11 for packet in decoded),
        "all_expected_channel_cycle_points_observed": bool(requested_points) and all(point["observed"] for point in requested_points),
        "no_duplicate_channel_cycle_points": not any(count > 1 for count in counts.values()),
        "no_unexpected_channel_cycle_points": not any(key not in expected_keys for key in counts),
    }
    complete = all(checks.values())
    status = "not_requested" if not acquisition_requested and not raw_packets else "complete" if final and complete else "incomplete" if final else "in_progress"
    summary = {
        "status": status, "requested": acquisition_requested, "raw_acquisition_verified": bool(final and complete),
        "verification_scope": "raw_serial_adc_packet_receipt_dimensions_and_programmed_coverage_only",
        "collection_trigger_observed": bool(raw_packets), "native_profile": profile,
        "profile_source_event": configuration_event["event"] if configuration_event else None,
        "configuration_observed_at": configuration_event["observed_at"] if configuration_event else None,
        "configuration_snapshot_phase": "pre_run" if configuration_event and started and timestamp(configuration_event["observed_at"]) <= started else "configuration_observation",
        "configuration_snapshot_note": "The configuration is a source snapshot; its hardware_acquisition_verified field describes that observation, not the terminal run result.",
        "profile_errors": profile_errors, "configuration": configuration,
        "received_l_packet_count": len(raw_packets), "decoded_packet_count": len(decoded),
        "decode_errors": errors, "raw_adc_value_count": sum(packet["raw_adc_value_count"] for packet in decoded),
        "observed_channels_raw": sorted({packet["channel_raw"] for packet in decoded}),
        "observed_stage_indices_raw": sorted({packet["stage_raw"] for packet in decoded}),
        "observed_body_lengths": sorted({packet["body_length"] for packet in decoded}),
        "observed_well_counts": sorted({packet["well_count"] for packet in decoded}),
        "observed_samples_per_well": sorted({packet["samples_per_well"] for packet in decoded}),
        "observed_gain_raw_values": sorted({packet["gain_raw"] for packet in decoded}),
        "observed_coefficient_k_raw_values": sorted({packet["coefficient_k_raw"] for packet in decoded if packet["coefficient_k_raw"] is not None}),
        "gain_or_k_changes_observed": len({(packet["gain_raw"], packet["coefficient_k_raw"]) for packet in decoded}) > 1,
        "expected_channel_cycle_points": requested_points,
        "expected_point_count": len(requested_points), "covered_expected_point_count": sum(point["observed"] for point in requested_points),
        "duplicate_points": [{"stage_raw": key[0], "cycle_index": key[1], "channel_raw": key[2], "packet_count": count} for key, count in counts.items() if count > 1],
        "unexpected_points": [{"stage_raw": key[0], "cycle_index": key[1], "channel_raw": key[2], "packet_count": count} for key, count in counts.items() if key not in expected_keys],
        "ambiguous_multi_acquisition_step_stages": ambiguous_stages,
        "raw_adc_minimum": min((packet["raw_adc_minimum"] for packet in decoded), default=None),
        "raw_adc_maximum": max((packet["raw_adc_maximum"] for packet in decoded), default=None),
        "checks": checks, "units": "raw ADC integer; RFU conversion not established",
        "calibration_verified": False, "amplification_or_ct_result": None,
        "limitations": [
            "Eleven wire ADC readings per well are not the vendor processed fluorescence intensity.",
            "No RFU unit, background correction, Ct, amplification, or assay interpretation is inferred.",
            "The fluorescence payload has no step field; multiple acquisition steps in one stage cannot be independently attributed.",
            "Empty-block/tube signals are optical background observations only.",
        ],
    }
    return summary, decoded


def analyze_native_fluorescence(document: dict | None, raw_summary: dict, host_result: dict | None = None,
                                file_sha256: str | None = None, final: bool = False) -> tuple[dict, list[dict]]:
    """Independently validate the native processed model, never call it ADC/RFU."""
    host_result = host_result or {}
    record_value = document.get("records", []) if isinstance(document, dict) else []
    records = record_value if isinstance(record_value, list) else []
    expected = {(point["program_stage_index"], point["cycle_index"], point["channel_raw"]) for point in raw_summary.get("expected_channel_cycle_points", [])}
    errors, rows, valid_records = [], [], []
    valid_number = lambda value: isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    for record_index, record in enumerate(records):
        if not isinstance(record, dict):
            errors.append({"record_index": record_index, "error": "Native record is not an object"})
            continue
        indices = [record.get(field) for field in ("stage_index", "cycle_index", "channel_index")]
        count, values, raw_values = record.get("well_count"), record.get("intensities"), record.get("raw_intensities")
        if not all(isinstance(index, int) and not isinstance(index, bool) and index >= 0 for index in indices) or not isinstance(count, int) or isinstance(count, bool) or count not in raw_summary.get("observed_well_counts", []):
            errors.append({"record_index": record_index, "error": "Native indices or well_count disagree with observed wire dimensions"})
            continue
        if not isinstance(values, list) or len(values) != count or not all(valid_number(value) for value in values) or not isinstance(raw_values, list) or len(raw_values) != count or not all(valid_number(value) for value in raw_values):
            errors.append({"record_index": record_index, "error": "Native intensity arrays have invalid dimensions or nonfinite values"})
            continue
        valid_records.append(record)
        for well, (value, raw_value) in enumerate(zip(values, raw_values)):
            rows.append({"record_index": record_index, "stage_index": indices[0], "cycle_index": indices[1], "channel_index": indices[2],
                         "well_index_raw": well, "native_intensity": value, "native_raw_intensity_processed": raw_value,
                         "channel_temperature_c": record.get("channel_temperature_c"), "is_calibrated": record.get("is_calibrated")})
    counts = Counter((record["stage_index"], record["cycle_index"], record["channel_index"]) for record in valid_records)
    coverage = [{"program_stage_index": key[0], "cycle_index": key[1], "channel_raw": key[2], "record_count": counts[key], "observed": counts[key] > 0} for key in sorted(expected)]
    version = document.get("run_flr_intensity_version") if isinstance(document, dict) else None
    start_version = host_result.get("run_flr_intensity_version_start")
    checks = {
        "native_snapshot_present": isinstance(document, dict),
        "native_model_source_explicit": isinstance(document, dict) and document.get("data_source") == "native_processed_model",
        "native_capture_succeeded": host_result.get("capture_succeeded") is True,
        "native_host_processed_data_return_verified": host_result.get("processed_data_return_verified") is True,
        "native_snapshot_hash_matches_host_result": bool(file_sha256) and host_result.get("output_file_sha256") == file_sha256,
        "all_native_records_valid": bool(records) and len(valid_records) == len(records) and not errors,
        "native_host_counts_match_snapshot": host_result.get("record_count") == len(records) and host_result.get("value_count") == len(rows),
        "native_expected_channel_cycle_coverage": bool(expected) and all(counts[key] > 0 for key in expected),
        "native_no_duplicate_points": not any(count > 1 for count in counts.values()),
        "native_no_unexpected_points": not any(key not in expected for key in counts),
        "native_version_progress_observed": isinstance(version, int) and not isinstance(version, bool) and isinstance(start_version, int) and not isinstance(start_version, bool) and version > start_version,
        "native_version_end_matches_snapshot": host_result.get("run_flr_intensity_version_end") == version and version is not None,
    }
    complete = all(checks.values())
    summary = {
        "status": "not_requested" if not raw_summary.get("requested") else "complete" if final and complete else "incomplete" if final else "in_progress",
        "processed_data_return_verified": bool(final and complete), "received_record_count": len(records), "valid_record_count": len(valid_records),
        "native_intensity_value_count": len(rows), "native_processed_raw_intensity_value_count": len(rows),
        "run_flr_intensity_version": version, "covered_expected_point_count": sum(point["observed"] for point in coverage),
        "expected_point_count": len(expected), "coverage": coverage, "errors": errors,
        "host_result": host_result, "snapshot_sha256": file_sha256,
        "checks": checks, "units": "native_processed_intensity_units_unknown", "is_wire_adc": False,
        "limitations": ["Native RawIntensities already contain values from the vendor processing pipeline; they are not wire ADC.",
                        "No RFU, Ct, fluorescence calibration, or amplification interpretation is established."],
    }
    return summary, rows


def analyze(events: list[dict], source: dict, final: bool) -> tuple[dict, list[dict]]:
    run_event = next((item for item in events if item["event"] == "run_invoking"), None)
    started = timestamp(run_event["observed_at"]) if run_event else None
    rows, errors, end_packets, packet_command_counts = [], [], [], {}
    for event in events:
        if event["event"] != "packet_received" or not started:
            continue
        observed = timestamp(event["observed_at"])
        if observed < started:
            continue
        data = event["data"]
        command = data.get("command", "unknown")
        packet_command_counts[command] = packet_command_counts.get(command, 0) + 1
        if data.get("command") == "t":
            try:
                row = decode_runtime(data["body_hex"])
                row.update({"observed_at": event["observed_at"],
                            "elapsed_seconds": round((observed - started).total_seconds(), 6)})
                rows.append(row)
            except (KeyError, ValueError) as error:
                errors.append({"observed_at": event["observed_at"], "error": str(error)})
        if data.get("command") == "d":
            body = bytes.fromhex(data.get("body_hex", ""))
            end_packets.append({"observed_at": event["observed_at"],
                                "body_hex": body.hex(),
                                "normal_run_end": len(body) == 2 and body[1] == 0x30})

    result_event = next((item for item in reversed(events) if item["event"] == "trial_result"), None)
    trial_result = result_event["data"] if result_event else None
    fault_packets = [item for item in events if item["event"] == "packet_received" and item["data"].get("command") == "o"]
    instrumentation_errors = [item for item in events if item["event"] in {"packet_observer_error", "runtime_snapshot_error", "close_error"}]
    runtime = next((item["data"] for item in reversed(events)
                    if item["event"] == "runtime"), {})
    last_state = trial_result if trial_result is not None else runtime
    targets = sorted({row["target_temperature_c"] for row in rows})
    maximum_cycle = max((row["cycle_index"] for row in rows), default=None)
    program = run_event["data"].get("program") if run_event else None
    requirements, program_errors = program_requirements(program)
    expected_cycle_steps = [
        {"cycle_index": cycle, "step_raw": step, "target_temperature_c": float(values[0]),
         "programmed_hold_seconds": values[1]}
        for cycle in range(requirements.get("cycles", 0))
        for step, values in enumerate(requirements.get("cycle_steps", []))
    ]
    for expected in expected_cycle_steps:
        matches = [row for row in rows if row["stage_raw"] == 1 and
                   all(row[field] == expected[field] for field in
                       ("cycle_index", "step_raw", "target_temperature_c"))]
        expected["observed"] = bool(matches)
        expected["observed_packet_count"] = len(matches)
    cycle_rows = [row for row in rows if row["stage_raw"] == 1]
    checks = {
        "normal_d_packet_body1_0x30": any(packet["normal_run_end"] for packet in end_packets),
        "native_stop_reason_completed": last_state.get("stop_reason") == "Completed",
        "native_run_state_code_2": last_state.get("run_state_code") == 2,
        "native_run_returned": last_state.get("run_returned") is True,
        "actual_program_metadata_valid": not program_errors,
        "exactly_one_run_invocation": sum(item["event"] == "run_invoking" for item in events) == 1,
        "all_programmed_targets_observed": bool(requirements) and set(requirements["targets_c"]).issubset(targets),
        "preheat_stage_observed": bool(requirements) and any(
            row["stage_raw"] == 0 and row["target_temperature_c"] == requirements["preheat_c"] for row in rows),
        "all_cycle_steps_observed": bool(expected_cycle_steps) and all(step["observed"] for step in expected_cycle_steps),
        "programmed_cycle_count_reported": bool(cycle_rows) and bool(requirements) and
            all(row["cycle_count"] == requirements["cycles"] for row in cycle_rows),
        "native_completed_functional_run": bool(trial_result and trial_result.get("completed_functional_run") is True),
        "no_stop_requested": not any(item["event"] == "stop_requested" for item in events),
        "no_run_error": not (trial_result or {}).get("run_error"),
        "no_reported_native_fault": last_state.get("fault") == "None",
        "no_raw_fault_reports": not fault_packets,
        "no_instrumentation_errors": not instrumentation_errors,
        "temperature_packets_decoded": bool(rows) and not errors,
        "no_unfinished_journal_line": not source.get("unfinished_last_line_ignored", False),
    }
    complete = all(checks.values())
    status = "completed" if final and complete else "incomplete" if final else "in_progress"
    gaps = [(timestamp(right["observed_at"]) - timestamp(left["observed_at"])).total_seconds()
            for left, right in zip(rows, rows[1:])]
    connected = next((item["data"] for item in events if item["event"] == "connected"), {})
    preflight = next((item["data"] for item in events if item["event"] == "native_preflight"), {})
    summary = {
        "status": status, "report_generated_at": datetime.now(timezone.utc).isoformat(),
        "final_analysis_requested": final,
        "physical_completion_verified": bool(final and complete),
        "scope": "empty_block_or_empty_tubes_temperature_control_engineering_trial",
        "manufacturer_qualification_result": None, "assay_result": None,
        "fluorescence_function_verified": False, "temperature_calibration_verified": False,
        "source": source, "instrument": connected,
        "program": program, "program_requirements": requirements, "program_metadata_errors": program_errors,
        "expected_cycle_steps": expected_cycle_steps,
        "run_invoked_at": run_event["observed_at"] if run_event else None,
        "result_observed_at": result_event["observed_at"] if result_event else None,
        "elapsed_run_seconds": round((timestamp(result_event["observed_at"]) - started).total_seconds(), 3) if result_event and started else None,
        "first_temperature_observed_at": rows[0]["observed_at"] if rows else None,
        "last_temperature_observed_at": rows[-1]["observed_at"] if rows else None,
        "last_event_observed_at": events[-1]["observed_at"] if events else None,
        "observed_runtime_seconds": rows[-1]["elapsed_seconds"] if rows else None,
        "temperature_packet_count": len(rows), "runtime_snapshot_count": sum(item["event"] == "runtime" for item in events),
        "received_packet_count": sum(packet_command_counts.values()),
        "packet_command_counts": packet_command_counts,
        "native_observed_packet_count": last_state.get("observed_packets"),
        "invalid_temperature_packets": errors, "observed_target_temperatures_c": targets,
        "maximum_observed_cycle_index": maximum_cycle,
        "temperature_observations": temperature_stats(rows),
        "maximum_observed_left_middle_right_spread_c": round(max(
            max(row[key] for key in TEMPERATURE_FIELDS[:3]) - min(row[key] for key in TEMPERATURE_FIELDS[:3])
            for row in rows), 6) if rows else None,
        "packet_intervals_seconds": {"minimum": min(gaps), "median": statistics.median(gaps), "maximum": max(gaps)} if gaps else None,
        "phase_segments": phase_segments(rows), "end_packets": end_packets,
        "completion_checks": checks, "last_native_state": last_state,
        "reported_fault_packets": fault_packets, "instrumentation_errors": instrumentation_errors,
        "native_preflight_messages": preflight.get("messages", []),
        "limitations": [
            "This is an engineering functional check, not a manufacturer standard qualification.",
            "Temperatures are the instrument's reported sensor values, not independent calibrated measurements.",
            "Ranges include heating and cooling transitions; no manufacturer acceptance thresholds are assumed.",
            "Each received t packet is counted once; repeated per-second snapshots are not measurements.",
            "No fluorescence was acquired, no amplification/Ct or clinical result can be inferred.",
            "A stop acknowledgement alone is not accepted as normal program completion.",
        ],
    }
    fluorescence, _ = analyze_fluorescence(events, program, final)
    summary["fluorescence"] = fluorescence
    summary["fluorescence_function_verified"] = False
    summary["fluorescence"]["native_processed_host_result"] = last_state.get("native_processed_data")
    summary["thermal_completion_verified"] = summary["physical_completion_verified"]
    summary["status_scope"] = "temperature_program_completion"
    summary["legacy_verification_flag_scope"] = {
        "physical_completion_verified": "This run's temperature program completion only; acquisition is assessed separately.",
        "fluorescence_function_verified": "This run's configured raw plus native processed data-return chain only; not all channels, fluorescence calibration, amplification, or Ct.",
    }
    if fluorescence["requested"] or fluorescence["received_l_packet_count"]:
        channel_labels = fluorescence["configuration"].get("channel_labels", {})
        single_fam = fluorescence["configuration"].get("expected_channels_raw") == [0] and channel_labels.get("0", channel_labels.get(0)) == "FAM"
        summary["scope"] = "empty_block_FAM_single_channel_temperature_control_and_data_return_engineering_trial" if single_fam else "empty_block_configured_channels_temperature_control_and_data_return_engineering_trial"
        summary["limitations"][4] = "Raw optical observations do not establish RFU units, amplification, Ct, calibration, or clinical performance."
    return summary, rows


def write_markdown(path: Path, summary: dict, csv_path: Path, chart_path: Path | None) -> None:
    states = {"in_progress": "运行中快照，尚未给出最终结论", "completed": "本次程序完成链已验证", "incomplete": "未满足本次程序完成条件"}
    lines = ["# 空载 PCR 功能试运行观测", "", f"状态：**{states[summary['status']]}**。", "",
             "本报告只分析仪器被动返回的数据，不连接串口，不修改原始日志。", "",
             f"仪器：{summary['instrument'].get('serial_no', '未知')}；有效温度包：{summary['temperature_packet_count']}；"
             f"重复状态快照：{summary['runtime_snapshot_count']}（不计为新增测量）。", "",
             describe_program(summary.get("program")), "",
             f"这是空机或空管条件下的工程检查。程序中的 {(summary.get('program') or {}).get('tube_volume_ul', '未知')} μL 是原厂模型字段，不代表实际液体装载量。", "",
             "| 观测字段 | 最低值（℃） | 最高值（℃） | 最后观测（℃） |", "|---|---:|---:|---:|"]
    local_zone = timezone(timedelta(hours=8))
    start_text = timestamp(summary["run_invoked_at"]).astimezone(local_zone).strftime("%Y-%m-%d %H:%M:%S") if summary["run_invoked_at"] else "未知"
    end_text = timestamp(summary["result_observed_at"]).astimezone(local_zone).strftime("%Y-%m-%d %H:%M:%S") if summary["result_observed_at"] else "尚未结束"
    lines[6:6] = [f"开始：{start_text}；结束：{end_text}（Asia/Shanghai）。", ""]
    labels = {"left_temperature_c": "左侧传感器", "middle_temperature_c": "中部传感器", "right_temperature_c": "右侧传感器", "cover_temperature_c": "热盖传感器", "target_temperature_c": "模块目标值"}
    for field, values in summary["temperature_observations"].items():
        lines.append(f"| {labels[field]} | {values['minimum']:.1f} | {values['maximum']:.1f} | {values['last']:.1f} |")
    lines += ["", "上述范围包含升降温过程。内部传感器数据不能替代外部校准；本报告不设厂家合格阈值。", "",
              "## 程序完成证据", "", "| 检查项 | 已观察到 |", "|---|---|"]
    check_labels = {
        "normal_d_packet_body1_0x30": "收到程序自然结束信号",
        "native_stop_reason_completed": "原厂控制器报告正常完成",
        "native_run_state_code_2": "运行状态已转为结束",
        "native_run_returned": "原厂运行调用已返回",
        "actual_program_metadata_valid": "实际执行程序元数据有效",
        "exactly_one_run_invocation": "日志只包含一次运行调用",
        "all_programmed_targets_observed": "观察到所有设置温度目标",
        "preheat_stage_observed": "观察到恒温段",
        "all_cycle_steps_observed": "每个循环的每个温度步骤均有真实数据包",
        "programmed_cycle_count_reported": "数据包报告循环总数与程序一致",
        "native_completed_functional_run": "试跑宿主完成判定通过",
        "no_stop_requested": "没有中途请求停止",
        "no_run_error": "没有运行调用异常",
        "no_reported_native_fault": "控制器没有报告故障",
        "no_raw_fault_reports": "没有收到原始故障上报包",
        "no_instrumentation_errors": "记录与监测没有报错",
        "temperature_packets_decoded": "温度数据可解析",
        "no_unfinished_journal_line": "日志末行完整",
    }
    for name, observed in summary["completion_checks"].items():
        lines.append(f"| {check_labels.get(name, name)} | {'是' if observed else '否'} |")
    lines += ["", f"温度逐包明细：[temperature.csv]({csv_path.name})。"]
    if chart_path:
        lines += ["", f"![温度-时间曲线]({chart_path.name})"]
    else:
        lines += ["", "当前解释器没有 matplotlib，已保留可直接用于绘图的逐包 CSV；未安装网络依赖。"]
    fluorescence = summary.get("fluorescence", {})
    if fluorescence.get("requested"):
        lines += ["", f"原始荧光采集单独分析：{fluorescence.get('status')}；实际 l 包 {fluorescence.get('received_l_packet_count')}；"
                  f"覆盖 {fluorescence.get('covered_expected_point_count')}/{fluorescence.get('expected_point_count')}；原始 ADC 数值 {fluorescence.get('raw_adc_value_count')}。", "",
                  "荧光 CSV、原厂处理后数据链及独立图表请使用 generate_run_reports.py 生成；原始 ADC 不等于原厂处理后强度或 RFU。", ""]
    lines += ["", "扩增、Ct、临床性能、96 孔温度均一性与计量校准均未由本次验证。", ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def plot_if_available(rows: list[dict], path: Path) -> Path | None:
    try:
        import matplotlib
        matplotlib.use("Agg")
        from matplotlib import pyplot as plt
    except ImportError:
        return None
    figure, axes = plt.subplots(figsize=(11, 5.5))
    for field, label in zip(TEMPERATURE_FIELDS, ("Left sensor", "Middle sensor", "Right sensor", "Cover sensor", "Block target")):
        axes.plot([row["elapsed_seconds"] for row in rows], [row[field] for row in rows],
                  label=label, linestyle="--" if field == "target_temperature_c" else "-")
    axes.set(xlabel="Time since Run invocation (s)", ylabel="Instrument-reported temperature (deg C)",
             title="Empty-block/tube functional trial - sensor observations")
    axes.grid(alpha=0.25)
    axes.legend()
    figure.tight_layout()
    figure.savefig(path, dpi=160)
    plt.close(figure)
    return path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("journal", type=Path)
    parser.add_argument("--output-dir", type=Path, default=Path("data/exports/functional_trial"))
    parser.add_argument("--final", action="store_true", help="Finalize only after the parent confirms the trial has ended")
    args = parser.parse_args()
    journal = args.journal.resolve()
    if journal.is_dir():
        journal /= "trial.events.jsonl"
    events, source = read_journal(journal)
    summary, rows = analyze(events, source, args.final)
    output = args.output_dir.resolve() / journal.parent.name
    output.mkdir(parents=True, exist_ok=True)
    csv_path = output / "temperature.csv"
    fields = ["observed_at", "elapsed_seconds", *TEMPERATURE_FIELDS, "stage_raw", "step_raw", "cycle_index", "cycle_count", "remaining_step_seconds", "cover_state_raw", "body_hex"]
    with csv_path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    chart = plot_if_available(rows, output / "temperature.png") if rows else None
    summary["artifacts"] = {"csv": str(csv_path), "chart": str(chart) if chart else None, "markdown": str(output / "report.md")}
    (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    write_markdown(output / "report.md", summary, csv_path, chart)
    print(json.dumps({"status": summary["status"], "temperature_packets": len(rows), "output_dir": str(output), "chart_available": chart is not None}, ensure_ascii=False))


if __name__ == "__main__":
    main()
