"""Prepared, opt-in process adapter for the recovered /run XML entry point.

Process observations are never promoted to instrument completion. Killing this
process cannot stop PCR hardware and is deliberately not exposed as stop_run.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from pcr_mhs.driver.vendor_dotnet import file_sha256, inspect_vendor_installation, vendor_bin
from pcr_mhs.state.models import NodeSnapshot
from pcr_mhs.workflow.vendor_xml import VendorXmlError, inspect_vendor_xml


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_id(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", value):
        raise ValueError("Invalid preparation/run identifier")
    return value


def _record_digest(record: dict) -> str:
    value = {key: item for key, item in record.items() if key != "record_sha256"}
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


class XmlRunDriver:
    def __init__(self, vendor_root: Path, runtime_root: Path, *, launch_enabled: bool = False,
                 popen_factory=None):
        self.vendor_root = Path(vendor_root).resolve()
        self.runtime_root = Path(runtime_root).resolve()
        self.launch_enabled = launch_enabled
        self._popen = popen_factory or subprocess.Popen
        self._processes: dict[str, object] = {}
        self._lock = threading.RLock()
        self.last_launch_attempted = False

    def preflight(self, input_xml: str | Path, output_fqd: str | Path) -> dict:
        source = Path(input_xml).resolve()
        output = Path(output_fqd).resolve()
        installation = inspect_vendor_installation(self.vendor_root)
        blockers: list[str] = []
        validation: dict | None = None
        try:
            validation = inspect_vendor_xml(source)
            if not validation["valid"]:
                blockers.append("xml_mapping_invalid")
            if validation["unknown_paths"]:
                blockers.append("xml_contains_unreviewed_unknown_paths")
            if any("numeric value" in item for item in validation["warnings"]):
                blockers.append("xml_contains_unmapped_numeric_enum")
        except (OSError, VendorXmlError) as exc:
            blockers.append("xml_unreadable_or_invalid")
            validation = {"valid": False, "issues": [str(exc)], "execution_ready": False}
        if output.suffix.lower() != ".fqd":
            blockers.append("output_extension_must_be_fqd")
        if not output.is_relative_to(self.runtime_root):
            blockers.append("output_must_be_inside_runtime_root")
        if output == source or output.exists() or Path(str(output) + ".error").exists():
            blockers.append("output_or_error_already_exists")
        if output.is_relative_to(self.vendor_root):
            blockers.append("vendor_directory_is_read_only")
        if not output.parent.is_dir():
            blockers.append("output_parent_missing")
        if not installation["report_build_matches"]:
            blockers.append("vendor_build_differs_or_missing")
        if not installation["xml_run_gate"]["enabled"]:
            blockers.append("IsSingleDocument_is_not_exact_true")
        if installation["dotnet_framework_present"] is False:
            blockers.append("dotnet_framework_missing")
        if not installation["native_architecture_matches"]:
            blockers.append("native_dependencies_not_x64")
        command = [str(vendor_bin(self.vendor_root) / "Gene-9660.exe"), "/run", str(source), str(output)]
        return {"entry_point": "Gene-9660.exe /run input.xml output.fqd", "command": command,
                "input_xml": str(source), "output_fqd": str(output), "validation": validation,
                "installation": installation, "blockers": blockers, "can_launch": not blockers,
                "launch_enabled": self.launch_enabled, "hardware_verified": False,
                "vendor_pre_run_checks": "retained in the original executable and not yet executed",
                "completion_detection": "file/process observations only; instrument completion requires output model validation"}

    def _write(self, path: Path, record: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
        try:
            with temporary.open("x", encoding="utf-8") as stream:
                json.dump(record, stream, ensure_ascii=False, indent=2)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    def _read(self, kind: str, identifier: str) -> dict:
        path = self.runtime_root / kind / (_safe_id(identifier) + ".json")
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError("Invalid persisted record")
        return value

    def prepare_run(self, input_xml: str | Path, output_fqd: str | Path) -> dict:
        report = self.preflight(input_xml, output_fqd)
        record = {"prepared_id": uuid.uuid4().hex, "created_at": _now(), **report}
        record["record_sha256"] = _record_digest(record)
        self._write(self.runtime_root / "prepared" / (record["prepared_id"] + ".json"), record)
        return record

    def launch(self, prepared_id: str, *, explicit_authorization: bool = False,
               run_id: str | None = None) -> str:
        with self._lock:
            # The caller uses this to distinguish a rejected preparation from
            # an operation whose Popen call may already have changed the world.
            # Reset before authorization as well, never reuse a prior attempt.
            self.last_launch_attempted = False
            return self._launch_impl(prepared_id, explicit_authorization=explicit_authorization,
                                     run_id=run_id)

    def _launch_impl(self, prepared_id: str, *, explicit_authorization: bool = False,
                     run_id: str | None = None) -> str:
        if not self.launch_enabled or explicit_authorization is not True:
            raise PermissionError("XML launch is disabled or no explicit experiment authorization was supplied")
        with self._lock:
            prepared = self._read("prepared", prepared_id)
            if prepared.get("record_sha256") != _record_digest(prepared):
                raise ValueError("Prepared record has changed")
            run_id = _safe_id(run_id or uuid.uuid4().hex)
            run_path = self.runtime_root / "runs" / (run_id + ".json")
            if run_path.exists():
                current = self._read("runs", run_id)
                if current.get("prepared_id") == prepared_id and current.get("pid") is not None:
                    return run_id
                raise ValueError("Run identifier is already reserved")
            fresh = self.preflight(prepared["input_xml"], prepared["output_fqd"])
            if not fresh["can_launch"]:
                raise ValueError("Launch preflight blocked: " + ", ".join(fresh["blockers"]))
            old_validation = prepared.get("validation") or {}
            if fresh["command"] != prepared.get("command") or fresh["validation"].get("sha256") != old_validation.get("sha256"):
                raise ValueError("Prepared input or command has changed")
            old_installation = prepared.get("installation", {})
            if fresh["installation"]["files"] != old_installation.get("files"):
                raise ValueError("Vendor files have changed since preparation")
            if fresh["installation"]["xml_run_gate"] != old_installation.get("xml_run_gate"):
                raise ValueError("Vendor setting file changed since preparation")
            if os.name != "nt" and self._popen is subprocess.Popen:
                raise OSError("The vendor executable requires Windows")
            self.runtime_root.mkdir(parents=True, exist_ok=True)
            lock_path = self.runtime_root / "xml-launch.lock"
            try:
                with lock_path.open("x", encoding="utf-8") as lock:
                    json.dump({"run_id": run_id, "created_at": _now()}, lock)
            except FileExistsError as exc:
                raise RuntimeError("An XML run is active or its lifecycle is unresolved; inspect its record before another launch") from exc
            record = {"run_id": run_id, "prepared_id": prepared_id, "created_at": _now(),
                      "command": fresh["command"], "output_fqd": fresh["output_fqd"],
                      "state": "launching", "hardware_state": "unknown", "hardware_verified": False,
                      "pid": None, "process_exit_code": None}
            try:
                self._write(run_path, record)
            except Exception:
                # Popen was never called, so this lock owns no hardware
                # lifecycle. Cleanup must not replace the original error.
                try:
                    lock_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            try:
                self.last_launch_attempted = True
                process = self._popen(fresh["command"], cwd=str(vendor_bin(self.vendor_root)),
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL, shell=False)
                self._processes[run_id] = process
                record.update({"pid": process.pid, "state": "process_started", "started_at": _now()})
                self._write(run_path, record)
            except OSError as exc:
                record.update({"state": "launch_outcome_unknown", "error_type": type(exc).__name__})
                try:
                    self._write(run_path, record)
                except OSError:
                    pass
                # Once Popen was called, retain the lifecycle lock even if an
                # exception leaves startup or record persistence uncertain.
                raise
            return run_id

    def poll(self, run_id: str) -> dict:
        with self._lock:
            record = self._read("runs", run_id)
            output = Path(record["output_fqd"]).resolve()
            if not output.is_relative_to(self.runtime_root):
                raise ValueError("Persisted output is outside the runtime root")
            error = Path(str(output) + ".error")
            process = self._processes.get(run_id)
            exit_code = process.poll() if process is not None else record.get("process_exit_code")
            record.update({"observed_at": _now(), "process_exit_code": exit_code,
                           "tracking_lost": process is None and record.get("pid") is not None and exit_code is None,
                           "output_exists": output.is_file(), "error_marker_exists": error.is_file(),
                           "experiment_completed": None, "hardware_state": "unknown", "hardware_verified": False})
            if output.is_file():
                record["output_bytes"] = output.stat().st_size
                record["output_sha256"] = file_sha256(output)
            if error.is_file():
                record["state"] = "vendor_error_marker"
            elif exit_code is not None:
                record["state"] = "process_exited_result_unverified" if exit_code == 0 else "process_failed"
            elif process is not None:
                record["state"] = "output_observed" if output.is_file() else "process_running"
            elif record["tracking_lost"]:
                record["state"] = "process_tracking_lost"
            self._write(self.runtime_root / "runs" / (_safe_id(run_id) + ".json"), record)
            # A process exit is not sufficient to release the hardware lease.
            # The lock stays until an operator verifies the instrument lifecycle.
            return record

    def snapshot(self) -> NodeSnapshot:
        return NodeSnapshot(source="xml_process_adapter", connection_state="not_connected",
                            run_state="unknown", observed_at=_now())

    def connect(self) -> None:
        raise NotImplementedError("The XML executable route exposes no independent connect/status API")

    def start_run(self, prepared_program: dict) -> str:
        return self.launch(prepared_program["prepared_id"],
                           explicit_authorization=prepared_program.get("explicit_authorization") is True,
                           run_id=prepared_program.get("run_id"))

    def stop_run(self, run_id: str) -> None:
        raise NotImplementedError("No verified IPC exists to stop the XML-owned controller; closing/killing the EXE does not stop the instrument")

    def get_run_data(self, run_id: str) -> dict:
        return self.poll(run_id)
