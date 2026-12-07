"""Evidence checks on stored calibration identities; never imply readiness."""
from __future__ import annotations

from typing import Any


def validate_calibration(profile: dict[str, Any], expected_serial: str | None = None,
                         expected_well_count: int | None = None,
                         expected_channel_count: int | None = None) -> dict:
    problems: list[str] = []
    metadata = profile.get("metadata", {})
    scalars = profile.get("stored_scalar_fields", {})
    checks = {"serial": None, "well_count": None, "channel_count": None}
    for label, expected, actual in (("serial", expected_serial, metadata.get("SerialNo")),
                                    ("well_count", expected_well_count, scalars.get("WellCount")),
                                    ("channel_count", expected_channel_count, scalars.get("ChannelCount"))):
        if expected is not None:
            checks[label] = actual == expected if actual is not None else None
            if actual is None:
                problems.append(f"Stored {label} is unavailable")
            elif actual != expected:
                problems.append(f"Stored {label} does not match the requested identity")
    return {"metadata_checks": checks, "metadata_matches": not problems and any(item is True for item in checks.values()),
            "problems": problems, "execution_ready": False,
            "reason": "Metadata comparison does not verify calibration applicability, algorithm equivalence or instrument readiness."}
