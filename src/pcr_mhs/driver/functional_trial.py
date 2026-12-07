"""Durable MCP orchestration of the narrowly scoped native thermal trial host.

The detached worker, rather than the MCP stdio process, owns the controller lease.
An uncertain native outcome deliberately retains that lease for operator review.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4

from pcr_mhs.config import configured_target, load_settings
from pcr_mhs.safety.policy import require_hardware
from pcr_mhs.state.lease import DeviceLease
from pcr_mhs.state.store import JobStore


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path: Path, data: dict):
    temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    temporary.replace(path)


def validate_scoped_program(program: dict) -> dict:
    """Accept only the two authorized empty-block thermal/data-return profiles."""
    expected = {
        "name": "placeholder", "well_count": 96, "cover_temperature_c": 105,
        "tube_volume_ul": 20,
        "stages": [
            {"repetitions": 1, "steps": [{"temperature_c": 95, "hold_seconds": 60, "acquire": False}]},
            {"repetitions": 40, "steps": [
                {"temperature_c": 95, "hold_seconds": 10, "acquire": False},
                {"temperature_c": 55, "hold_seconds": 10, "acquire": False}]}]}
    if not isinstance(program, dict) or not isinstance(program.get("name"), str):
        raise ValueError("A named thermal program object is required")
    if not program["name"].strip() or len(program["name"]) > 120 or any(ord(c) < 32 for c in program["name"]):
        raise ValueError("Program name must contain 1..120 printable characters")
    expected["name"] = program["name"]
    if "acquisition_channels" in program:
        # Vendor FAM channel 1 maps to zero-based fluorescence wire channel 0.
        # This does not enable the remaining optical channels or fluorescence analysis.
        expected["acquisition_channels"] = [0]
        expected["stages"][1]["steps"][1]["acquire"] = True
    # Canonical JSON distinguishes booleans from numbers and rejects unknown nested fields.
    encoded = json.dumps(program, sort_keys=True, allow_nan=False, separators=(",", ":"))
    if encoded != json.dumps(expected, sort_keys=True, separators=(",", ":")):
        raise ValueError("Only the authorized 95 C 60 s, 40 x (95 C 10 s / 55 C 10 s) empty-block program is enabled: either no acquisition, or FAM wire channel [0] at 55 C only")
    return json.loads(encoded)


class FunctionalTrialService:
    def __init__(self, project_root: Path, *, process_factory=None):
        self.root = project_root.resolve()
        self.runtime = (self.root / "runtime").resolve()
        if not self.runtime.is_relative_to(self.root):
            raise ValueError("Project runtime must remain inside the project")
        self.base = (self.runtime / "thermal_runs").resolve()
        if not self.base.is_relative_to(self.runtime):
            raise ValueError("Thermal run storage must remain inside project runtime")
        self.jobs = JobStore(self.runtime)
        self.process_factory = process_factory or subprocess.Popen

    def _identity(self, identity):
        if not isinstance(identity, str) or not re.fullmatch(r"[0-9a-f]{32}", identity):
            raise ValueError("Expected a thermal preparation/run UUID")
        return identity

    def _inside(self, path, boundary):
        result = path.resolve()
        if not result.is_relative_to(boundary.resolve()):
            raise ValueError("Thermal trial path escapes its project runtime boundary")
        return result

    def _directory(self, kind, identity):
        return self._inside(self.base / kind / self._identity(identity), self.base)

    def _deployment(self):
        info_path = self.runtime / "functional_plan/trial_shadow.json"
        info = json.loads(info_path.read_text(encoding="utf-8"))
        settings = load_settings(self.root)
        if "target" in info and info["target"] != configured_target(settings):
            raise ValueError("Device configuration differs from the local deployment; configure it again")
        if "source_root" in info and Path(info["source_root"]).resolve() != Path(settings["vendor_root"]):
            raise ValueError("Vendor installation differs from the local deployment; configure it again")
        trial = self._inside(Path(info["trial_root"]), self.runtime / "vendor_trials")
        shadow = self._inside(Path(info["vendor_shadow"]), trial)
        if shadow == Path(settings["vendor_root"]):
            raise ValueError("Thermal operations require the isolated vendor copy")
        manifest_path = trial / "source_copy_manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        executable_count = 0
        verified_inputs, skipped_logs = [], []
        changes = {}
        for change in info.get("config_changes", []):
            relative = change["relative_path"].replace("\\", "/").lower()
            if relative != "config/user.properties" or change.get("key") != "is_single_mode" or change.get("value") != "true":
                raise ValueError("Only the declared shadow user.properties is_single_mode change is permitted")
            if relative in changes:
                raise ValueError("Duplicate shadow configuration change declaration")
            changes[relative] = change
        observed_changes = set()
        for item in manifest["files"]:
            copied = self._inside(shadow / item["relative_path"], shadow)
            relative = copied.relative_to(shadow).as_posix().lower()
            if copied.suffix.lower() == ".log":
                # Log contents are output observations, not inputs to the thermal program.
                skipped_logs.append(relative)
                continue
            expected_hash = item["sha256"]
            if relative in changes:
                change = changes[relative]
                if change.get("before_sha256") != expected_hash:
                    raise ValueError("Declared shadow change does not match the copied source fingerprint")
                expected_hash = change["after_sha256"]
                observed_changes.add(relative)
            actual_hash = digest(copied)
            if actual_hash != expected_hash:
                raise ValueError("A copied vendor executable/configuration/input dependency changed: " + relative)
            verified_inputs.append({"relative_path": relative, "sha256": actual_hash})
            if copied.suffix.lower() in {".dll", ".exe"}:
                executable_count += 1
        if not executable_count:
            raise ValueError("No vendor executable dependencies were verified")
        if observed_changes != set(changes):
            raise ValueError("A declared shadow configuration change is absent from the copied input manifest")
        verified_inputs.sort(key=lambda entry: entry["relative_path"])
        input_fingerprint = hashlib.sha256(json.dumps(verified_inputs, sort_keys=True,
                                                    separators=(",", ":")).encode("utf-8")).hexdigest()
        executable = self.root / "integrations/dotnet_bridge/bin/FunctionalTrialHost.exe"
        source = self.root / "integrations/dotnet_bridge/FunctionalTrialHost.cs"
        return {"shadow": str(shadow), "executable": str(executable),
                "executable_sha256": digest(executable), "source_sha256": digest(source),
                "shadow_manifest_sha256": digest(manifest_path), "shadow_info_sha256": digest(info_path),
                "verified_input_files": verified_inputs, "verified_input_fingerprint": input_fingerprint,
                "skipped_log_files": skipped_logs}

    def prepare(self, program):
        program = validate_scoped_program(program)
        target = configured_target(load_settings(self.root))
        deployment = self._deployment()
        identity = uuid4().hex
        directory = self._directory("prepared", identity)
        directory.mkdir(parents=True, exist_ok=False)
        plan = directory / "program.json"
        write_json(plan, program)
        record = {"prepared_id": identity, "created_at": now(), "program": program,
                  "program_sha256": digest(plan), "deployment": deployment,
                  "target": target,
                  "scope": "Gene9660_empty_block_FAM0_data_return" if program.get("acquisition_channels") else "Gene9660_empty_block_no_acquisition",
                  "acquisition_requested": bool(program.get("acquisition_channels")),
                  "native_preflight_pending": True,
                  "hardware_opened": False, "hardware_verified": False}
        write_json(directory / "preparation.json", record)
        self.jobs.audit("prepare_thermal_run", {"prepared_id": identity, "program_sha256": record["program_sha256"]})
        return record

    def _preparation(self, identity):
        directory = self._directory("prepared", identity)
        record = json.loads((directory / "preparation.json").read_text(encoding="utf-8"))
        plan = directory / "program.json"
        program = validate_scoped_program(json.loads(plan.read_text(encoding="utf-8")))
        if record["prepared_id"] != identity or record["program"] != program or record["program_sha256"] != digest(plan):
            raise ValueError("Prepared thermal program fingerprint changed")
        target = record.get("target")
        if target is None:
            # v0.2 stored the device identity in its scope string.
            identity = record.get("scope", "").split("_empty_block_", 1)[0].split("/", 1)
            if len(identity) != 2:
                raise ValueError("Legacy preparation has no device identity; prepare a new run")
            target = {"port": identity[0], "expected_serial": identity[1]}
        if target != configured_target(load_settings(self.root)):
            raise ValueError("Configured instrument changed after preparation; prepare a new run")
        record["target"] = target
        deployment = self._deployment()
        if deployment != record["deployment"]:
            raise ValueError("The thermal host or verified vendor deployment changed after preparation")
        return record, plan

    def start(self, prepared_id, idempotency_key, *, confirm=False):
        settings = load_settings(self.root)
        require_hardware(settings, confirmed=confirm)
        target = configured_target(settings)
        prepared_id = self._identity(prepared_id)
        previous = self.jobs.find_by_key(prepared_id, idempotency_key)
        if previous:
            return {**self.status(previous["id"]), "replayed": True}
        preparation, plan = self._preparation(prepared_id)
        lease = DeviceLease(self.runtime)
        lease.acquire("mcp_scoped_thermal_run_" + target["port"] + "_" + target["expected_serial"])
        spawned = False
        record = None
        try:
            job, fresh = self.jobs.claim_launch(prepared_id, idempotency_key)
            if not fresh:
                lease.release()
                return {**self.status(job["id"]), "replayed": True}
            directory = self._directory("runs", job["id"])
            directory.mkdir(parents=True, exist_ok=False)
            record = {"kind": "scoped_thermal_run", "run_id": job["id"], "prepared_id": prepared_id,
                      "created_at": now(), "lease_owner": lease.owner, "program_sha256": preparation["program_sha256"],
                      "worker_pid": None, "host_pid": None, "report_dir": str(directory),
                      "program_json": str(plan), "physical_completion_verified": False,
                      "device_lease_released": False, "needs_state_review": False}
            write_json(directory / "invocation.json", record)
            self.jobs.update(job["id"], "worker_launch_requested", record)
            command = [sys.executable, "-m", "pcr_mhs.driver.functional_trial", "--worker",
                       "--project-root", str(self.root), "--run-id", job["id"]]
            options = {"cwd": str(self.root), "stdin": subprocess.DEVNULL}
            if os.name == "nt":
                options["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
            else:
                options["start_new_session"] = True
            with (directory / "worker.stdout.log").open("wb") as stdout, (directory / "worker.stderr.log").open("wb") as stderr:
                process = self.process_factory(command, stdout=stdout, stderr=stderr, **options)
                spawned = True
            # Worker owns invocation.json and SQLite once spawned; do not overwrite its state.
            self.jobs.audit("start_thermal_run", {"run_id": job["id"], "worker_pid": process.pid,
                                                   "program_sha256": preparation["program_sha256"]})
            return {"run_id": job["id"], "prepared_id": prepared_id, "worker_pid": process.pid,
                    "state": "worker_spawned", "report_dir": str(directory), "replayed": False,
                    "instrument_start_confirmed": False, "physical_completion_verified": False}
        except BaseException as exc:
            if not spawned:
                lease.release()
                if record is not None:
                    record.update({"device_lease_released": True, "error": str(exc), "finished_at": now()})
                    write_json(Path(record["report_dir"]) / "invocation.json", record)
                    self.jobs.update(record["run_id"], "worker_launch_rejected", record)
            raise

    def _events(self, directory):
        path = directory / "trial.events.jsonl"
        result = {"event_count": 0, "run_invoked": False, "connection_closed": False,
                  "native_preflight": None, "latest_runtime": None, "latest_runtime_at": None,
                  "trial_result": None, "stop_requested": False,
                  "raw_acquisition_packet_count": 0, "fluorescence_event_count": 0,
                  "latest_fluorescence": None, "latest_fluorescence_at": None,
                  "latest_native_processed": None, "latest_native_processed_at": None}
        if not path.exists():
            return result
        if path.stat().st_size > 128 * 1024 * 1024:
            raise ValueError("Thermal journal exceeds the supported read bound")
        with path.open(encoding="utf-8") as handle:
            for line in handle:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue  # The host may be writing the last line concurrently.
                result["event_count"] += 1
                kind, data = event.get("event"), event.get("data")
                if kind == "run_invoking": result["run_invoked"] = True
                if kind == "connection_closed": result["connection_closed"] = True
                if kind == "stop_requested": result["stop_requested"] = True
                if kind == "native_preflight": result["native_preflight"] = data
                if kind == "trial_result": result["trial_result"] = data
                if kind == "packet_received" and isinstance(data, dict) and data.get("command") == "l":
                    result["raw_acquisition_packet_count"] += 1
                if kind == "fluorescence_data_received":
                    result["fluorescence_event_count"] += 1
                    result["latest_fluorescence"], result["latest_fluorescence_at"] = data, event.get("observed_at")
                if kind == "fluorescence_native_progress":
                    result["latest_native_processed"], result["latest_native_processed_at"] = data, event.get("observed_at")
                if kind == "runtime":
                    result["latest_runtime"], result["latest_runtime_at"] = data, event.get("observed_at")
        return result

    def status(self, run_id):
        directory = self._directory("runs", run_id)
        job = self.jobs.get(run_id)
        if job["detail"].get("kind") != "scoped_thermal_run":
            raise ValueError("The requested job is not a scoped thermal trial")
        record = json.loads((directory / "invocation.json").read_text(encoding="utf-8"))
        events = self._events(directory)
        runtime = events["latest_runtime"] or {}
        final = events["trial_result"] or {}
        return {"run_id": run_id, "job": job, "invocation": record, "observation": events,
                "native_run_invoked": events["run_invoked"],
                "instrument_start_confirmed": bool(events["run_invoked"] and runtime.get("wire_runtime")
                                                     and runtime.get("run_state") in {"Running", "Completed"}),
                "physical_completion_verified": record.get("physical_completion_verified", False),
                "acquisition": final.get("acquisition"),
                "native_processed_data": final.get("native_processed_data") or events["latest_native_processed"],
                "controller_lease": DeviceLease(self.runtime).inspect(), "source": "native_host_journal"}

    def request_stop(self, run_id, *, confirm=False):
        require_hardware(load_settings(self.root), confirmed=confirm)
        status = self.status(run_id)
        if status["invocation"].get("finished_at"):
            return {"run_id": run_id, "stop_request_written": False, "already_finished": True,
                    "physical_completion_verified": status["physical_completion_verified"]}
        directory = self._directory("runs", run_id)
        stop_path = directory / "stop.request"
        try:
            with stop_path.open("x", encoding="ascii") as handle:
                handle.write("MCP operator stop request")
        except FileExistsError:
            pass
        self.jobs.audit("request_thermal_run_stop", {"run_id": run_id})
        return {"run_id": run_id, "stop_request_written": True, "instrument_stop_confirmed": False}

    def execute_worker(self, run_id, *, host_factory=None):
        directory = self._directory("runs", run_id)
        record = json.loads((directory / "invocation.json").read_text(encoding="utf-8"))
        job = self.jobs.get(run_id)
        if record["kind"] != "scoped_thermal_run" or record["run_id"] != run_id or job["detail"]["lease_owner"] != record["lease_owner"]:
            raise ValueError("Worker launch record mismatch")
        lease = DeviceLease(self.runtime)
        lease.owner = record["lease_owner"]
        current_lease = lease.inspect()
        if not current_lease or current_lease["owner"] != lease.owner:
            raise RuntimeError("Worker does not own the recorded controller lease")
        # No second worker may execute the same durable launch, even while its lease is live.
        with (directory / "worker.claim").open("x", encoding="ascii") as handle:
            handle.write(str(os.getpid()))
        spawned = False
        record["worker_pid"] = os.getpid()

        def save(state):
            write_json(directory / "invocation.json", record)
            self.jobs.update(run_id, state, record)

        try:
            settings = load_settings(self.root)
            require_hardware(settings, confirmed=True)
            target = configured_target(settings)
            if (directory / "stop.request").exists():
                raise RuntimeError("Stop requested before native host launch")
            preparation, plan = self._preparation(record["prepared_id"])
            if record["program_sha256"] != preparation["program_sha256"]:
                raise ValueError("Worker program fingerprint mismatch")
            deployment = preparation["deployment"]
            command = [deployment["executable"], "--vendor-root", deployment["shadow"],
                       "--report-dir", str(directory), "--program-json", str(plan),
                       "--port", target["port"], "--expected-serial", target["expected_serial"],
                       "--max-seconds", "7200", "--execute"]
            record["command"] = command
            save("worker_started")
            options = {"cwd": str(Path(deployment["shadow"]) / "bin"), "stdin": subprocess.DEVNULL}
            if os.name == "nt": options["creationflags"] = subprocess.CREATE_NO_WINDOW
            with (directory / "stdout.log").open("wb") as stdout, (directory / "stderr.log").open("wb") as stderr:
                process = (host_factory or subprocess.Popen)(command, stdout=stdout, stderr=stderr, **options)
                spawned = True
                record["host_pid"] = process.pid
                save("native_host_started")
                while True:
                    try:
                        record["exit_code"] = process.wait()
                        break
                    except KeyboardInterrupt:
                        (directory / "stop.request").write_text("worker_interrupt", encoding="ascii")
            events = self._events(directory)
            final = events["trial_result"]
            record.update({"finished_at": now(), "run_invoked": events["run_invoked"],
                           "trial_result": final, "native_preflight": events["native_preflight"],
                           "connection_closed": events["connection_closed"],
                           "acquisition": final.get("acquisition") if isinstance(final, dict) else None,
                           "native_processed_data": final.get("native_processed_data") if isinstance(final, dict) else None})
            record["physical_completion_verified"] = bool(final and final.get("completed_functional_run") is True)
            # A clean native disconnect plus no Run invocation proves no ongoing trial.
            safe_release = events["connection_closed"] and (record["physical_completion_verified"] or not events["run_invoked"])
            if safe_release:
                lease.release()
                record["device_lease_released"] = True
            record["needs_state_review"] = not safe_release
            state = "completed" if record["physical_completion_verified"] else "failed_or_uncertain"
            save(state)
            self.jobs.audit("thermal_worker_finished", {"run_id": run_id, "state": state,
                            "physical_completion_verified": record["physical_completion_verified"]})
            return record
        except BaseException as exc:
            record.update({"worker_error": type(exc).__name__ + ": " + str(exc), "finished_at": now(),
                           "needs_state_review": spawned})
            if not spawned:
                lease.release()
                record["device_lease_released"] = True
            save("worker_failed_or_uncertain" if spawned else "worker_rejected")
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", action="store_true", required=True)
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args()
    FunctionalTrialService(args.project_root).execute_worker(args.run_id)


if __name__ == "__main__":
    main()
