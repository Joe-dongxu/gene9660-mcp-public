"""Validate draft structure only; this does not qualify a program for execution."""

from math import isfinite


def _number(value: object) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return isfinite(value)
    except (OverflowError, TypeError):
        return False


def _integer(value: object) -> bool:
    return _number(value) and value % 1 == 0


def _unknown_fields(value: dict, allowed: set[str], prefix: str, issues: list[str]) -> None:
    unknown = set(value) - allowed
    if unknown:
        issues.append(f"{prefix} has unknown fields: {', '.join(sorted(map(str, unknown)))}")


def validate_program_structure(program: dict) -> dict:
    issues: list[str] = []
    if not isinstance(program, dict):
        issues.append("program must be an object")
    else:
        _unknown_fields(program, {"name", "well_count", "stages"}, "program", issues)
        if not isinstance(program.get("name"), str) or not program["name"].strip():
            issues.append("name must be a non-empty string")
        if not _integer(program.get("well_count")) or program["well_count"] != 96:
            issues.append("well_count must be 96 for this project")
        stages = program.get("stages")
        if not isinstance(stages, list) or not stages:
            issues.append("stages must be a non-empty list")
        else:
            for i, stage in enumerate(stages):
                prefix = f"stages[{i}]"
                if not isinstance(stage, dict):
                    issues.append(f"{prefix} must be an object")
                    continue
                _unknown_fields(stage, {"repetitions", "steps"}, prefix, issues)
                repetitions = stage.get("repetitions")
                if not _integer(repetitions) or repetitions < 1:
                    issues.append(f"{prefix}.repetitions must be a positive integer")
                steps = stage.get("steps")
                if not isinstance(steps, list) or not steps:
                    issues.append(f"{prefix}.steps must be a non-empty list")
                    continue
                for j, step in enumerate(steps):
                    step_prefix = f"{prefix}.steps[{j}]"
                    if not isinstance(step, dict):
                        issues.append(f"{step_prefix} must be an object")
                        continue
                    _unknown_fields(step, {"temperature_c", "hold_seconds", "acquire"},
                                    step_prefix, issues)
                    if not _number(step.get("temperature_c")):
                        issues.append(f"{step_prefix}.temperature_c must be a finite number")
                    hold = step.get("hold_seconds")
                    if not _number(hold) or hold < 0:
                        issues.append(f"{step_prefix}.hold_seconds must be a finite non-negative number")
                    if type(step.get("acquire")) is not bool:
                        issues.append(f"{step_prefix}.acquire must be a boolean")
    return {
        "structure_valid": not issues,
        "execution_ready": False,
        "device_limits_checked": False,
        "validation_scope": "structure_only",
        "issues": issues,
        "missing_requirements": [
            "verified device identity and feature profile",
            "device limits, calibration, channel definitions and complete vendor program mapping",
            "implemented driver and pre-run checks",
        ],
    }
