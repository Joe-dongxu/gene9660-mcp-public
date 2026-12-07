"""Prepare a fingerprinted local vendor deployment without opening hardware."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
import sys
from uuid import uuid4

from pcr_mhs.config import load_settings
from pcr_mhs.driver.functional_trial import digest, write_json
from pcr_mhs.driver.vendor_dotnet import inspect_vendor_installation, vendor_bin
from pcr_mhs.state.lease import DeviceLease


def write_client_configs(root: Path) -> dict:
    root = root.resolve()
    python = root / ".venv/Scripts/python.exe"
    command = str(python if python.is_file() else Path(sys.executable))
    arguments = ["-m", "pcr_mhs", "--project-root", str(root)]
    directory = root / "runtime/client-config"
    directory.mkdir(parents=True, exist_ok=True)
    json_path = directory / "mcpServers.json"
    write_json(json_path, {"mcpServers": {"gene9660": {
        "command": command, "args": arguments, "env": {"PYTHONUTF8": "1"}}}})
    toml_path = directory / "codex.toml"
    toml_path.write_text(
        "[mcp_servers.gene9660]\ncommand = " + json.dumps(command)
        + "\nargs = " + json.dumps(arguments)
        + '\nenv = { PYTHONUTF8 = "1" }\n', encoding="utf-8")
    return {"json": str(json_path), "toml": str(toml_path)}


def configure_device(root: Path, vendor_root: Path, port: str, serial_number: str) -> dict:
    root = root.resolve()
    if not re.fullmatch(r"COM[1-9][0-9]*", port, re.IGNORECASE):
        raise ValueError("Port must be an explicit Windows COM port")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", serial_number):
        raise ValueError("Use the instrument serial number from its label")
    source = vendor_bin(vendor_root).parent
    if root.is_relative_to(source) or source.is_relative_to(root / "runtime"):
        raise ValueError("Use a vendor installation separate from the project runtime")
    inspection = inspect_vendor_installation(source)
    if not inspection["report_build_matches"] or not inspection["native_architecture_matches"]:
        raise ValueError("Vendor components do not match the supported Gene-9660 software build")
    base = (root / "runtime/vendor_trials").resolve()
    if not base.is_relative_to(root):
        raise ValueError("Vendor deployment must remain inside project runtime")
    trial = base / uuid4().hex
    shadow = trial / "vendor_shadow"
    target = {"port": port.upper(), "expected_serial": serial_number}
    lease = DeviceLease(root / "runtime")
    lease.acquire("configure_gene9660_deployment")
    try:
        shadow.mkdir(parents=True)
        files = []
        for directory in ("bin", "config"):
            for original in sorted((source / directory).rglob("*")):
                if original.is_symlink() or getattr(original.lstat(), "st_file_attributes", 0) & 0x400:
                    raise ValueError("Vendor installation contains a linked file or directory")
                if not original.is_file() or original.suffix.lower() == ".log":
                    continue
                relative = original.relative_to(source)
                copied = shadow / relative
                copied.parent.mkdir(parents=True, exist_ok=True)
                fingerprint = digest(original)
                shutil.copy2(original, copied)
                if digest(copied) != fingerprint or digest(original) != fingerprint:
                    raise ValueError("A vendor input changed during deployment")
                files.append({"relative_path": relative.as_posix(), "sha256": fingerprint})
        for item in files:
            if digest(source / item["relative_path"]) != item["sha256"]:
                raise ValueError("Vendor installation changed during deployment")
        properties = shadow / "config/user.properties"
        before_bytes = properties.read_bytes()
        before_hash = digest(properties)
        pattern = rb"(?m)^[ \t]*is_single_mode[ \t]*=[^\r\n]*"
        if len(re.findall(pattern, before_bytes)) > 1:
            raise ValueError("Duplicate is_single_mode settings in vendor configuration")
        after_bytes, replacements = re.subn(pattern, b"is_single_mode=true", before_bytes)
        if not replacements:
            separator = b"\r\n" if b"\r\n" in before_bytes else b"\n"
            after_bytes = before_bytes.rstrip(b"\r\n") + separator + b"is_single_mode=true" + separator
        properties.write_bytes(after_bytes)
        changes = []
        if before_bytes != after_bytes:
            changes = [{"relative_path": "config/user.properties", "key": "is_single_mode", "value": "true",
                        "before_sha256": before_hash, "after_sha256": digest(properties)}]
        write_json(trial / "source_copy_manifest.json", {"files": files})
        info = {"trial_root": str(trial), "vendor_shadow": str(shadow), "source_root": str(source),
                "target": target, "config_changes": changes,
                "created_at": datetime.now(timezone.utc).isoformat()}
        pointer = root / "runtime/functional_plan/trial_shadow.json"
        pointer.parent.mkdir(parents=True, exist_ok=True)
        local = root / "configs/local.json"
        settings = load_settings(root)
        settings.update(vendor_root=str(source), adapter="offline", hardware_enabled=False, xml_launch_enabled=False)
        settings["serial"] = {**target, "feature": None}
        previous_pointer = pointer.read_bytes() if pointer.exists() else None
        previous_local = local.read_bytes() if local.exists() else None
        try:
            write_json(pointer, info)
            write_json(local, settings)
        except BaseException:
            for path, previous in ((pointer, previous_pointer), (local, previous_local)):
                if previous is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_bytes(previous)
            raise
        return {"target": target, "vendor_shadow": str(shadow), "verified_files": len(files),
                "hardware_enabled": False, "hardware_opened": False}
    finally:
        lease.release()
