"""Single-device services shared by MCP tools, independent of the language model."""
from pathlib import Path
from threading import RLock
from uuid import uuid4

from pcr_mhs import __version__
from pcr_mhs.config import load_json, load_settings
from pcr_mhs.driver.unavailable import UnavailableDriver
from pcr_mhs.safety.paths import new_output, readable_path
from pcr_mhs.safety.policy import require_hardware, require_backend
from pcr_mhs.state.store import JobStore
from pcr_mhs.state.lease import DeviceLease
from pcr_mhs.workflow.plans import save_draft
from pcr_mhs.workflow.validation import validate_program_structure


class InstrumentNode:
    def __init__(self, project_root: Path):
        self.root = project_root.resolve()
        self.settings = load_settings(self.root)
        self.vendor_root = Path(self.settings["vendor_root"]).resolve()
        self.input_roots = [self.root / "data", self.root / "calibration", self.vendor_root, self.root / "runtime/vendor_xml/outputs"]
        self.runtime = self.root / "runtime"
        self.driver = UnavailableDriver()
        self.active_backend = "offline"
        self._lock = RLock()
        self._jobs = None
        self._xml = None
        self._thermal = None
        self._lease = DeviceLease(self.runtime)

    @property
    def jobs(self):
        if self._jobs is None:
            self._jobs = JobStore(self.runtime)
        return self._jobs

    def describe(self) -> dict:
        device = load_json(self.root, "manifest/device.json")
        device["serial_number"] = self.settings["serial"].get("expected_serial")
        return {"version": __version__, "stage": "implemented_offline",
                "device": device,
                "runtime": self.settings, "active_backend": self.active_backend,
                "vendor_files_present": self.vendor_root.is_dir(), "controller_lease": self._lease.inspect(),
                "execution_ready": False, "hardware_verified": False}

    def capabilities(self) -> dict:
        return load_json(self.root, "manifest/capabilities.json")

    def evidence(self) -> dict:
        return load_json(self.root, "manifest/validation.json")

    def status(self) -> dict:
        with self._lock:
            if self.active_backend == "serial":
                diagnostics = self.driver.poll()
            else:
                diagnostics = {}
            snapshot = self.driver.snapshot()
            result = snapshot.to_dict() if hasattr(snapshot, "to_dict") else snapshot
            return {**result, "active_backend": self.active_backend, "diagnostics": diagnostics}

    def validate_program(self, program: dict) -> dict:
        return validate_program_structure(program)

    def save_program_draft(self, program: dict) -> dict:
        return save_draft(program, self.runtime / "drafts")

    def list_experiment_files(self, limit: int = 100) -> dict:
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("limit must be in 1..1000")
        roots = [self.vendor_root, self.root / "data" / "samples", self.runtime / "vendor_xml/outputs"]
        files = []
        for directory in roots:
            if not directory.is_dir():
                continue
            for path in sorted(directory.rglob("*")):
                if path.is_file() and path.suffix.lower() in {".fqd", ".fqt"}:
                    resolved = path.resolve()
                    if not resolved.is_relative_to(directory.resolve()):
                        continue
                    files.append({"path": str(resolved), "kind": path.suffix[1:], "bytes": path.stat().st_size})
        return {"total": len(files), "files": files[:limit], "truncated": len(files) > limit}

    def inspect_experiment_file(self, path: str) -> dict:
        from pcr_mhs.data import inspect_container
        target = readable_path(path, self.input_roots, {".fqd", ".fqt", ".icp", ".conf"})
        return inspect_container(target)

    def read_experiment_file(self, path: str, section: str = "summary", offset: int = 0, limit: int = 100) -> dict:
        from pcr_mhs.data import read_experiment
        target = readable_path(path, self.input_roots, {".fqd", ".fqt"})
        document = read_experiment(target)
        if section == "summary":
            return document.summary()
        return document.read(section=section, offset=offset, limit=limit)

    def get_fluorescence_curves(self, path: str, channel_index: int | None = None,
                                well_index: int | None = None, field: str = "RawIntensities",
                                offset: int = 0, limit: int = 100) -> dict:
        from pcr_mhs.data import read_experiment
        target = readable_path(path, self.input_roots, {".fqd", ".fqt"})
        return read_experiment(target).curves(channel_index=channel_index, well_index=well_index,
                                             field=field, offset=offset, limit=limit)

    def export_experiment_file(self, path: str, format: str = "json", section: str = "all",
                                filename: str | None = None) -> dict:
        from pcr_mhs.data import export_experiment, read_experiment
        if format not in {"json", "csv"}:
            raise ValueError("format must be json or csv")
        target = readable_path(path, self.input_roots, {".fqd", ".fqt"})
        destination = new_output(self.root / "data" / "exports", filename or f"export-{uuid4().hex}.{format}")
        result = export_experiment(read_experiment(target), destination, format=format, section=section)
        self.jobs.audit("export_experiment_file", {"source": str(target), "destination": str(destination)})
        return result

    def read_calibration(self, path: str, include_data: bool = False) -> dict:
        from pcr_mhs.calibration import read_calibration
        target = readable_path(path, self.input_roots, {".icp", ".conf", ".cfg", ".ini"})
        return read_calibration(target, include_data=include_data)

    def inspect_vendor_installation(self) -> dict:
        from pcr_mhs.driver.vendor_dotnet import inspect_vendor_installation
        return inspect_vendor_installation(self.vendor_root)

    def decode_protocol_frame(self, frame_hex: str, length_width: int = 2, feature: dict | None = None) -> dict:
        from pcr_mhs.protocol import InstrumentFeature, decode_packet, parse_packet
        if len(frame_hex) > 200000:
            raise ValueError("Frame input is too large")
        packet = decode_packet(bytes.fromhex(frame_hex), length_width=length_width)
        profile = InstrumentFeature(**feature) if feature else None
        return parse_packet(packet, profile)

    def protocol_catalog(self) -> dict:
        from pcr_mhs.protocol import command_catalog
        return {"source": "implemented_protocol_catalog", "commands": command_catalog(),
                "note": "A command constant is not a validated device operation"}

    def connect_instrument(self, port: str | None = None, feature: dict | None = None,
                           confirm: bool = False) -> dict:
        from pcr_mhs.driver.serial_device import SerialDeviceDriver
        from pcr_mhs.protocol import InstrumentFeature
        require_hardware(self.settings, confirmed=confirm)
        selected = port or self.settings["serial"]["port"]
        if not selected:
            raise ValueError("An explicit COM port is required; ports are not automatically scanned")
        profile_data = feature if feature is not None else self.settings["serial"]["feature"]
        profile = InstrumentFeature(**profile_data) if profile_data else None
        with self._lock:
            if self.active_backend != "offline":
                raise RuntimeError("A device backend is already connected")
            self._lease.acquire("serial_connection")
            try:
                candidate = SerialDeviceDriver(selected, feature=profile,
                                               capture_path=self.runtime / "captures" / f"{uuid4().hex}.jsonl")
                result = candidate.connect()
            except BaseException:
                self._lease.release()
                raise
            self.driver = candidate
            self.active_backend = "serial"
            self.jobs.audit("connect_instrument", {"port": selected, "hardware_verified": False})
            return {"connection": result, "snapshot": self.status(), "hardware_verified": False}


    def connect_vendor_instrument(self, port: str, confirm: bool = False) -> dict:
        from pcr_mhs.driver.vendor_dotnet import VendorDotNetDriver
        require_hardware(self.settings, confirmed=confirm)
        with self._lock:
            if self.active_backend != "offline":
                raise RuntimeError("A device backend is already connected")
            self._lease.acquire("vendor_dotnet_connection")
            candidate = None
            try:
                candidate = VendorDotNetDriver(
                    self.vendor_root, self.runtime / "dotnet", hardware_enabled=True, serial_port=port,
                    bridge_executable=self.root / "integrations/dotnet_bridge/bin/Gene9660Bridge.exe")
                result = candidate.connect(port, explicit_authorization=True)
            except BaseException:
                if candidate is None:
                    self._lease.release()
                else:
                    # A timed-out connection can already own a COM port. Retain a manageable
                    # driver and its lease; do not hide the original error with cleanup errors.
                    self.driver = candidate
                    self.active_backend = "vendor_dotnet"
                raise
            self.driver = candidate
            self.active_backend = "vendor_dotnet"
            self.jobs.audit("connect_vendor_instrument", {"port": port, "hardware_verified": False})
            return {"connection": result, "snapshot": self.status(), "hardware_verified": False}

    def disconnect_instrument(self) -> dict:
        with self._lock:
            if self.active_backend == "serial":
                self.driver.disconnect()
                self._lease.release()
            if self.active_backend == "vendor_dotnet":
                self.driver.disconnect(explicit_authorization=True)
                self.driver.close_static_host()
                self._lease.release()
            self.driver = UnavailableDriver()
            self.active_backend = "offline"
        return {"connection_state": "not_connected", "instrument_stop_confirmed": False}

    def _xml_driver(self):
        from pcr_mhs.driver.xml_runner import XmlRunDriver
        with self._lock:
            if self._xml is None:
                self._xml = XmlRunDriver(self.vendor_root, self.runtime / "vendor_xml",
                                          launch_enabled=self.settings["xml_launch_enabled"] and self.settings["hardware_enabled"])
            return self._xml

    def prepare_run(self, input_xml: str, output_filename: str | None = None) -> dict:
        source = readable_path(input_xml, self.input_roots, {".xml"})
        filename = output_filename or f"run-{uuid4().hex}.fqd"
        if Path(filename).suffix.lower() != ".fqd":
            raise ValueError("Output filename must end in .fqd")
        output = new_output(self.runtime / "vendor_xml" / "outputs" / uuid4().hex, filename)
        result = self._xml_driver().prepare_run(source, output)
        self.jobs.audit("prepare_run", {"prepared_id": result.get("prepared_id"), "input": str(source)})
        return result

    def start_run(self, prepared_id: str, idempotency_key: str, confirm: bool = False) -> dict:
        require_hardware(self.settings, confirmed=confirm, launch=True)
        with self._lock:
            previous = self.jobs.find_by_key(prepared_id, idempotency_key)
            if previous:
                return {**previous, "replayed": True}
            if self.active_backend != "offline":
                raise RuntimeError("Disconnect the existing controller before starting vendor software")
            self._lease.acquire("vendor_xml_launch")
            try:
                job, fresh = self.jobs.claim_launch(prepared_id, idempotency_key)
            except BaseException:
                self._lease.release()
                raise
            if not fresh:
                return {**job, "replayed": True}
            try:
                run_id = self._xml_driver().launch(prepared_id, explicit_authorization=True, run_id=job["id"])
            except Exception as exc:
                attempted = getattr(self._xml_driver(), "last_launch_attempted", True)
                state = "launch_failed_or_uncertain" if attempted else "launch_rejected"
                self.jobs.update(job["id"], state, {"error_type": type(exc).__name__, "error": str(exc)})
                if not attempted:
                    self._lease.release()
                raise
            self.jobs.audit("start_run", {"job_id": job["id"], "vendor_run_id": run_id})
            return self.jobs.update(job["id"], "process_started", {"vendor_run_id": run_id,
                                    "instrument_start_confirmed": False})

    def stop_run(self, run_id: str | None = None, confirm: bool = False, expected_serial_no: str | None = None) -> dict:
        with self._lock:
            require_hardware(self.settings, confirmed=confirm)
            if self.active_backend == "vendor_dotnet":
                if not expected_serial_no:
                    raise ValueError("expected_serial_no is required to target the vendor stop request")
                return self.driver.request_stop(expected_serial_no, explicit_authorization=True)
            if self.active_backend != "serial":
                require_backend("XML/standalone software has no validated IPC stop path")
            result = self.driver.stop_run(run_id)
            self.jobs.audit("stop_run", {"requested_run_id": run_id, "instrument_stop_confirmed": False})
            return {"result": result, "instrument_stop_confirmed": False,
                    "note": "Command acknowledgement is not proof the thermal run has stopped"}

    def get_run_data(self, run_id: str | None = None) -> dict:
        if self.active_backend == "serial":
            with self._lock:
                self.driver.poll()
                return self.driver.get_run_data(run_id)
        if not run_id:
            require_backend("No serial capture or run_id supplied")
        job = self.jobs.get(run_id)
        if job["state"] == "process_started":
            return {"job": job, "observation": self._xml_driver().poll(job["detail"]["vendor_run_id"])}
        return {"job": job, "hardware_state": "unknown"}

    def list_runs(self, limit: int = 50) -> dict:
        return {"jobs": self.jobs.list(limit), "source": "local_job_records"}

    def _thermal_service(self):
        from pcr_mhs.driver.functional_trial import FunctionalTrialService
        if self._thermal is None:
            self._thermal = FunctionalTrialService(self.root)
        return self._thermal

    def prepare_thermal_run(self, program: dict) -> dict:
        return self._thermal_service().prepare(program)

    def start_thermal_run(self, prepared_id: str, idempotency_key: str, confirm: bool = False) -> dict:
        require_hardware(self.settings, confirmed=confirm)
        with self._lock:
            if self.active_backend != "offline":
                raise RuntimeError("Disconnect this node's controller before starting the thermal trial")
            return self._thermal_service().start(prepared_id, idempotency_key, confirm=confirm)

    def get_thermal_run_status(self, run_id: str) -> dict:
        return self._thermal_service().status(run_id)

    def request_thermal_run_stop(self, run_id: str, confirm: bool = False) -> dict:
        require_hardware(self.settings, confirmed=confirm)
        return self._thermal_service().request_stop(run_id, confirm=confirm)
