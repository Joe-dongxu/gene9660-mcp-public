"""Stable draft fingerprints; structural validity does not imply device readiness."""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from pcr_mhs.workflow.validation import validate_program_structure


def save_draft(program: dict, directory: Path) -> dict:
    validation = validate_program_structure(program)
    if not validation["structure_valid"]:
        raise ValueError("Invalid draft: " + "; ".join(validation["issues"]))
    encoded = json.dumps(program, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    identity = uuid4().hex
    result = {"draft_id": identity, "sha256": hashlib.sha256(encoded).hexdigest(),
              "program": program, "validation": validation,
              "created_at": datetime.now(timezone.utc).isoformat(), "execution_ready": False}
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / (identity + ".json")).open("x", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, allow_nan=False, indent=2)
    return result
