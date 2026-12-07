"""Static installation inventory and an opt-in independent .NET bridge client.

Python never loads a vendor assembly. Explicitly authorized commands can ask
the separate host to load the fingerprinted DLLs for recovered connection,
read and stop-request APIs. Full experiment startup remains unsupported until
the vendor pre-run and calibration/algorithm initialization chain is recovered.
"""

from __future__ import annotations

import hashlib
import json
import os
import queue
import struct
import subprocess
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from pcr_mhs.state.models import NodeSnapshot

EXPECTED_SHA256 = {
    "Gene-9660.exe": "3352814c13cfcba806d409d3ef94282f72ad7ca94bcafec025ff6cfe990fa63b",
    "Services.dll": "f05807d03e9c1020293d0ce55932efbc7dd48df03ca4de93aca54772ace5d926",
    "Models.dll": "aee1f837da429a9ed28f52c7e3d7f2d4c626fdd815cbb0a8592eb9d498d003d6",
    "Communictaions.dll": "7ce7d5e79d53e111b9b4c94b8505def64cd95852f74f5089dd689e763fc49779",
    "Commons.dll": "f27fc6a080c0ceca573c40658b514a7206b76eeef3cb63d589a93fc983ffd901",
    "Algorithms.dll": "63b4a4cfbccd77e027f57fb717391477cd08366848bc2cd28aa6b73820089151",
    "alg01.dll": "d6e963819bdaf0a18896096f2ead1e84c1feb5a2ee5e0de3aebdbfb132d497c7",
    "alg02.dll": "17653c3ea2d8fefbfeec1f9ec8b4216869cbcd5fa8c28a6a0a17b92f36b93fea",
    "alg03.dll": "b70f683d23171223e16ff42a884fb170dca7cdf2b095c3d25a97bdc9475f6f8c",
}


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def vendor_bin(vendor_root: str | Path) -> Path:
    root = Path(vendor_root).resolve()
    return root if root.name.lower() == "bin" else root / "bin"


def _pe_identity(path: Path) -> dict:
    with path.open("rb") as stream:
        if stream.read(2) != b"MZ":
            raise ValueError("Missing DOS MZ header")
        stream.seek(0x3C)
        location = stream.read(4)
        if len(location) != 4:
            raise ValueError("Truncated DOS header")
        offset = struct.unpack("<I", location)[0]
        if offset > path.stat().st_size - 26:
            raise ValueError("PE header points outside file")
        stream.seek(offset)
        data = stream.read(26)
    if data[:4] != b"PE\0\0":
        raise ValueError("Missing PE signature")
    machine, optional_magic = struct.unpack_from("<H", data, 4)[0], struct.unpack_from("<H", data, 24)[0]
    return {"pe_machine": hex(machine), "optional_header_magic": hex(optional_magic),
            "machine_architecture": {0x14C: "x86", 0x8664: "x64", 0xAA64: "arm64"}.get(machine, "unknown"),
            "managed_architecture": "not_determined_from_machine_alone"}


def read_xml_run_gate(vendor_root: str | Path) -> dict:
    """Read only the single allowed key; do not expose maintenance credentials.

    GetSystemSettingFile uses the Services.dll directory/default.conf in this
    build (0x0600047a); Startup assigns that model to Config.Setting.
    """
    path = vendor_bin(vendor_root) / "default.conf"
    result = {"path": str(path), "key": "IsSingleDocument", "value": None,
              "enabled": False, "observed": False, "comparison": "exact_string_true",
              "source": "Services.GenericConfigFile.GetSystemSettingFile/0x0600047a"}
    if not path.is_file():
        return {**result, "reason": "setting_file_missing"}
    result["sha256"] = file_sha256(path)
    try:
        from pcr_mhs.data import read_software_settings

        setting = read_software_settings(path, keys=["IsSingleDocument"])
        value = setting["properties"].get("IsSingleDocument")
        # Only this key leaves the parser. Other setting fields include secrets.
        if value is not None and not isinstance(value, str):
            return {**result, "reason": "setting_value_not_string"}
        return {**result, "value": value, "observed": True, "enabled": value == "true",
                "reason": "enabled" if value == "true" else "exact_true_not_present"}
    except (ImportError, ValueError, TypeError, KeyError, OSError) as exc:
        # Errors may include serialized strings, so do not copy their messages.
        return {**result, "reason": "setting_parse_failed", "error_type": type(exc).__name__}


def inspect_vendor_installation(vendor_root: str | Path) -> dict:
    directory = vendor_bin(vendor_root)
    files: list[dict] = []
    for name, expected in EXPECTED_SHA256.items():
        path = directory / name
        item = {"name": name, "path": str(path), "exists": path.is_file(), "expected_sha256": expected}
        if item["exists"]:
            try:
                digest = file_sha256(path)
                item.update({"bytes": path.stat().st_size, "sha256": digest, "report_build_match": digest == expected})
                item.update(_pe_identity(path))
            except (ValueError, OSError, struct.error) as exc:
                item["inspection_error"] = type(exc).__name__
        files.append(item)
    native = [item for item in files if item["name"] in {"alg01.dll", "alg02.dll", "alg03.dll"}]
    dotnet_present: bool | None = None
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full") as key:
                dotnet_present = winreg.QueryValueEx(key, "Install")[0] == 1
        except OSError:
            dotnet_present = False
    return {
        "vendor_bin": str(directory), "files": files,
        "report_build_matches": all(item.get("report_build_match") is True for item in files),
        "required_native_architecture": "x64", "native_architecture_matches": all(item.get("machine_architecture") == "x64" for item in native),
        "required_runtime": ".NET Framework 4.x (original target: 4.0 Client Profile)",
        "dotnet_framework_present": dotnet_present, "xml_run_gate": read_xml_run_gate(vendor_root),
        "inspection_scope": "file_bytes_only", "vendor_assemblies_loaded": False,
        "device_connected": False, "dll_experiment_run_supported": False,
        "dll_control_blockers": ["PcrRunHelper.CheckIsRunEnable and its UI-dependent checks are not reconstructed",
                                 "calibration/configuration/algorithm initialization and post-run report dependencies are not fully recovered",
                                 "no device/firmware/feature identity or observed experiment lifecycle",
                                 "alg01.dll has no named Richards_LM_CPP export declared by Algorithms.dll"],
    }


class VendorDotNetDriver:
    """Opt-in client for the independent bridge's recovered, narrow DLL API.

    Inventory never starts the host. Connection requires configured hardware
    enablement and explicit command authorization. Request timeout never kills
    the host and never asserts that an instrument operation was cancelled.
    """

    def __init__(self, vendor_root: str | Path, runtime_root: str | Path | None = None,
                 *, bridge_executable: str | Path | None = None, hardware_enabled: bool = False,
                 serial_port: str | None = None, request_timeout: float = 20.0):
        self.vendor_root = Path(vendor_root).resolve()
        self.runtime_root = Path(runtime_root).resolve() if runtime_root is not None else None
        self.bridge_executable = Path(bridge_executable).resolve() if bridge_executable is not None else None
        self.hardware_enabled = hardware_enabled
        self.serial_port = serial_port
        if request_timeout <= 0 or request_timeout > 120:
            raise ValueError("request_timeout must be between 0 and 120 seconds")
        self.request_timeout = request_timeout
        self._process = None
        self._responses: queue.Queue = queue.Queue()
        self._lock = threading.RLock()
        self._last_status: dict = {"connected": False}
        self._host_state = "not_started"
        self._host_exit_code: int | None = None
        self._reader: threading.Thread | None = None
        self._last_error: str | None = None

    def inspect(self) -> dict:
        return {**inspect_vendor_installation(self.vendor_root),
                "bridge_executable": str(self.bridge_executable) if self.bridge_executable else None,
                "bridge_exists": self.bridge_executable.is_file() if self.bridge_executable else False,
                "bridge_hardware_enabled": self.hardware_enabled,
                "implemented_dll_commands": ["connect_serial", "read_status", "read_serial", "read_run_minutes", "request_stop", "disconnect"],
                "dll_commands_hardware_tested": False}

    def _start_host(self) -> None:
        if self._process is not None:
            if self._process.poll() is not None:
                self.cleanup_exited_host()
                raise RuntimeError("Bridge exited; hardware state is unknown")
            if self._host_state == "closing":
                raise RuntimeError("Bridge session is closing; no new command may be submitted")
            return
        if self._host_state != "not_started":
            raise RuntimeError("Bridge session has ended; create a new explicitly managed driver to reconnect")
        if self.bridge_executable is None or not self.bridge_executable.is_file():
            raise FileNotFoundError("Build and configure the independent Gene9660Bridge executable first")
        command = [str(self.bridge_executable), "--vendor-root", str(self.vendor_root)]
        if self.hardware_enabled:
            command.append("--allow-hardware")
        if self.runtime_root:
            self.runtime_root.mkdir(parents=True, exist_ok=True)
        self._process = subprocess.Popen(command, cwd=str(self.runtime_root or self.bridge_executable.parent),
                                         stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, encoding="utf-8", text=True,
                                         shell=False, bufsize=1)
        self._host_state = "running"
        process = self._process
        responses = self._responses

        def receive() -> None:
            try:
                for line in process.stdout:
                    try:
                        response = json.loads(line.lstrip("\ufeff"))
                        if isinstance(response, dict) and "id" in response:
                            responses.put(response)
                    except (ValueError, UnicodeError):
                        continue
            except (OSError, ValueError):
                pass  # An already-exited process may have its pipes cleaned up.
            finally:
                responses.put({"bridge_closed": True})

        self._reader = threading.Thread(target=receive, name="gene9660-bridge-reader", daemon=True)
        self._reader.start()

    def host_status(self) -> dict:
        """Observe host lifecycle without starting a process or sending commands."""
        with self._lock:
            if self._process is not None and self._process.poll() is not None:
                self.cleanup_exited_host()
            return {"host_state": self._host_state, "host_exit_code": self._host_exit_code,
                    "host_running": self._process is not None and self._process.poll() is None,
                    "connected": self._last_status.get("connected") is True and self._host_state == "running",
                    "last_error": self._last_error, "instrument_stop_confirmed": False}

    def cleanup_exited_host(self) -> dict:
        """Release pipes/reader only after observed process exit, never terminate.

        This is safe in a connect-error cleanup path. It does not restart a
        session, send disconnect/stop, or replace the original operation error.
        A live host is left intact because it may still own a connection.
        """
        with self._lock:
            process = self._process
            if process is None:
                return {"host_exited": self._host_state in {"exited", "closed"},
                        "host_state": self._host_state, "host_exit_code": self._host_exit_code,
                        "connection_closed": self._host_state in {"not_started", "exited", "closed"},
                        "instrument_stop_confirmed": False}
            code = process.poll()
            if code is None:
                return {"host_exited": False, "host_state": self._host_state,
                        "connection_closed": False, "instrument_stop_confirmed": False}
            reader = self._reader
            if reader is not None and reader is not threading.current_thread():
                reader.join(timeout=1.0)
            for name in ("stdin", "stdout", "stderr"):
                stream = getattr(process, name, None)
                if stream is not None:
                    try:
                        stream.close()
                    except (OSError, ValueError):
                        pass
            self._host_exit_code = code
            self._host_state = "closed" if self._host_state == "closing" else "exited"
            if self._host_state == "exited":
                self._last_error = "bridge_exited"
            self._last_status = {"connected": False}
            self._process = None
            self._reader = None
            self._responses = queue.Queue()
            return {"host_exited": True, "host_state": self._host_state,
                    "host_exit_code": code, "connection_closed": True,
                    "instrument_stop_confirmed": False}

    def request(self, action: str, *, explicit_authorization: bool = False, **arguments) -> dict:
        readonly = {"capabilities", "inspect_installation", "read_status"}
        supported = readonly | {"connect_serial", "read_serial", "read_run_minutes", "request_stop", "disconnect"}
        if action not in supported:
            raise NotImplementedError(f"Unsupported bridge action: {action}")
        if action not in readonly and (not self.hardware_enabled or explicit_authorization is not True):
            raise PermissionError("Hardware is disabled or explicit command authorization is missing")
        if {"id", "action", "explicit_authorization"} & arguments.keys():
            raise ValueError("Reserved bridge request field")
        with self._lock:
            self._start_host()
            identifier = uuid.uuid4().hex
            request = {"id": identifier, "action": action,
                       "explicit_authorization": explicit_authorization, **arguments}
            try:
                self._process.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
                self._process.stdin.flush()
            except (OSError, ValueError):
                self._last_error = "bridge_write_failed"
                self.cleanup_exited_host()
                raise
            import time
            deadline = time.monotonic() + self.request_timeout
            while True:
                try:
                    response = self._responses.get(timeout=max(0, deadline - time.monotonic()))
                except queue.Empty as exc:
                    self._last_error = "bridge_request_timeout"
                    raise TimeoutError("Bridge request timed out; the operation may still be in progress and no process was terminated") from exc
                if response.get("bridge_closed"):
                    self._last_error = "bridge_pipe_closed"
                    self.cleanup_exited_host()
                    raise RuntimeError("Bridge pipe closed; hardware state is unknown")
                if response.get("id") != identifier:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Bridge response was not received before the deadline")
                    continue
                if response.get("ok") is not True:
                    error = response.get("error", {})
                    raise RuntimeError(f"Bridge {error.get('code', 'error')}: {error.get('message', 'operation failed')}")
                result = response["result"]
                self._last_error = None
                if action in {"read_status", "connect_serial"}:
                    self._last_status = result
                elif action == "disconnect":
                    self._last_status = {"connected": False}
                return result

    def snapshot(self) -> NodeSnapshot:
        with self._lock:
            lifecycle = self.host_status()
            if lifecycle["host_running"] and lifecycle["host_state"] == "running":
                try:
                    self.request("read_status")
                except (OSError, ValueError, RuntimeError, TimeoutError) as exc:
                    self._last_error = self._last_error or type(exc).__name__
                lifecycle = self.host_status()
            uncertain = lifecycle["host_state"] in {"exited", "closing"} or self._last_error is not None
            return NodeSnapshot(source="vendor_local_properties" if lifecycle["host_state"] != "not_started" else "vendor_static_inventory",
                                connection_state="unknown" if uncertain else ("connected" if lifecycle["connected"] else "not_connected"),
                                device_error=self._last_error,
                                observed_at=datetime.now(timezone.utc).isoformat())

    def connect(self, address: str | None = None, *, explicit_authorization: bool = False) -> dict:
        address = address or self.serial_port
        if not address:
            raise ValueError("An explicit serial port is required")
        return self.request("connect_serial", address=address, explicit_authorization=explicit_authorization)

    def request_stop(self, expected_serial_no: str, *, explicit_authorization: bool = False) -> dict:
        return self.request("request_stop", expected_serial_no=expected_serial_no,
                            explicit_authorization=explicit_authorization)

    def disconnect(self, *, explicit_authorization: bool = False) -> dict:
        if not self.hardware_enabled or explicit_authorization is not True:
            raise PermissionError("Hardware is disabled or explicit command authorization is missing")
        with self._lock:
            lifecycle = self.host_status()
            if not lifecycle["host_running"]:
                return {"connection_closed": True, "host_state": lifecycle["host_state"],
                        "host_exit_code": lifecycle["host_exit_code"], "instrument_stopped": None,
                        "instrument_stop_confirmed": False}
            if lifecycle["host_state"] == "closing":
                self._process.wait(timeout=self.request_timeout)
                return self.cleanup_exited_host()
            return self.request("disconnect", explicit_authorization=explicit_authorization)

    def close_static_host(self) -> None:
        """Close only a host with no connected instrument; never terminate it."""
        with self._lock:
            lifecycle = self.host_status()
            if not lifecycle["host_running"]:
                return
            if lifecycle["host_state"] != "closing":
                status = self.request("read_status")
                if status.get("connected"):
                    raise RuntimeError("Explicitly disconnect the instrument before closing its bridge session")
                self._host_state = "closing"
                self._process.stdin.close()
            self._process.wait(timeout=self.request_timeout)
            self.cleanup_exited_host()

    def start_run(self, prepared_program: dict) -> str:
        raise NotImplementedError("DLL Run would bypass unrecovered PcrRunHelper pre-run checks, calibration initialization and algorithm configuration")

    def stop_run(self, run_id: str) -> None:
        raise NotImplementedError("No DLL-owned experiment exists for this run_id; request_stop requires explicit connected serial identity and returns an unconfirmed stop request")

    def get_run_data(self, run_id: str) -> dict:
        raise NotImplementedError("No vendor DLL run context has been created")
