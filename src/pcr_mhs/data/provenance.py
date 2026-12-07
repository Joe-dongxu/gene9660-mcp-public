"""Provenance attached to offline file readings and exports."""
from __future__ import annotations

from .containers import ContainerInfo


def provenance(info: ContainerInfo, *, schema: int | None = None,
               software_version: str | None = None, file_version: str | None = None,
               run_fluorescence_version: int | None = None) -> dict:
    return {"source": info.to_dict(), "reader": "gene9660-mcp.data-only-nrbf.v1",
            "model_schema": schema, "software_version": software_version,
            "file_version": file_version, "run_fluorescence_version": run_fluorescence_version,
            "analysis": "stored_values_only", "algorithm_equivalence_verified": False,
            "calibration_compatibility_verified": False}
