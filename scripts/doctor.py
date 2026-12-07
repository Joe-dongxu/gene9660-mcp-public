"""Verify project configuration/provenance without accessing hardware."""
import argparse
import importlib.metadata
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from pcr_mhs.mhs.node import InstrumentNode
from pcr_mhs.driver.functional_trial import FunctionalTrialService


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--require-sdk", action="store_true")
    parser.add_argument("--deployment", action="store_true", help="Check the local isolated vendor deployment")
    parser.add_argument("--list-ports", action="store_true", help="Enumerate COM port metadata without opening a port")
    args = parser.parse_args()
    errors, checked = [], []
    paths = [p for directory in ("configs", "manifest", "schemas")
             for p in (ROOT / directory).rglob("*.json")]
    for path in sorted(paths):
        try:
            json.loads(path.read_text(encoding="utf-8"))
            checked.append(str(path.relative_to(ROOT)))
        except (ValueError, OSError) as exc:
            errors.append(f"{path.name}: {exc}")
    sdk_version = None
    try:
        node = InstrumentNode(ROOT)
        device = node.describe()["device"]
        if device["hardware_verified"] is not False:
            errors.append("Global hardware verification is not established by the limited thermal trial")
        capabilities = node.capabilities()["capabilities"]
        if len({c["id"] for c in capabilities}) != len(capabilities):
            errors.append("Duplicate capability identifiers")
        if not {"get_project_info", "read_experiment_file", "prepare_run"} <= {c["id"] for c in capabilities}:
            errors.append("Required services are missing")
        try:
            from jsonschema import Draft202012Validator
            schema = json.loads((ROOT / "schemas/device.schema.json").read_text(encoding="utf-8"))
            Draft202012Validator(schema).validate(device)
        except ImportError:
            if args.require_sdk:
                errors.append("jsonschema dependency is missing")
        sdk_version = importlib.metadata.version("mcp")
        if int(sdk_version.split(".")[0]) != 2:
            errors.append(f"MCP SDK v2 required; installed: {sdk_version}")
        importlib.metadata.version("pyserial")
        if args.deployment:
            FunctionalTrialService(ROOT)._deployment()
    except importlib.metadata.PackageNotFoundError as exc:
        if args.require_sdk:
            errors.append(f"Missing dependency: {exc}")
    except Exception as exc:
        errors.append(f"{type(exc).__name__}: {exc}")
    ports = None
    if args.list_ports:
        from serial.tools.list_ports import comports
        ports = [{"port": port.device, "description": port.description, "hardware_id": port.hwid}
                 for port in comports()]
    print(json.dumps({"project_stage": "implemented_offline", "json_files_checked": len(checked),
                      "mcp_sdk": sdk_version, "errors": errors,
                      "hardware_validation": "not_performed_by_doctor",
                      "serial_ports": ports}, ensure_ascii=False, indent=2))
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
