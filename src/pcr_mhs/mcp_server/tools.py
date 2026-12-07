"""MCP endpoints expose working offline services and explicit conditional device operations."""
from typing import Any
from pcr_mhs.mhs.node import InstrumentNode
from pcr_mhs.mcp_server.guard import public_tool


def register_tools(server: Any, node: InstrumentNode) -> None:
    @public_tool(server)
    def get_project_info() -> dict[str, Any]:
        """Read project identity, backend, validation stage and physical-device readiness."""
        return node.describe()

    @public_tool(server)
    def list_capabilities() -> dict[str, Any]:
        """List implemented, conditional and unsupported capabilities with evidence references."""
        return node.capabilities()

    @public_tool(server)
    def get_status() -> dict[str, Any]:
        """Read the actual backend observation, including unknown values and staleness."""
        return node.status()

    @public_tool(server)
    def validate_program(program: dict[str, Any]) -> dict[str, Any]:
        """Check draft structure only; this is not a vendor program or device-safety validation."""
        return node.validate_program(program)

    @public_tool(server)
    def save_program_draft(program: dict[str, Any]) -> dict[str, Any]:
        """Save an immutable draft with a fingerprint. Does not submit or execute an experiment."""
        return node.save_program_draft(program)

    @public_tool(server)
    def list_experiment_files(limit: int = 100) -> dict[str, Any]:
        """List existing fqd/fqt files under configured experiment and local sample directories."""
        return node.list_experiment_files(limit)

    @public_tool(server)
    def inspect_experiment_file(path: str) -> dict[str, Any]:
        """Read magic, GZip container identity, sizes and fingerprints without running vendor code."""
        return node.inspect_experiment_file(path)

    @public_tool(server)
    def read_experiment_file(path: str, section: str = "summary", offset: int = 0, limit: int = 100) -> dict[str, Any]:
        """Read bounded pure-data NRBF sections: summary/data/results/program/plate/temperatures.
        Results are stored file values; no Ct calculation or clinical interpretation is performed.
        """
        return node.read_experiment_file(path, section, offset, limit)

    @public_tool(server)
    def get_fluorescence_curves(path: str, channel_index: int | None = None,
                                well_index: int | None = None, field: str = "RawIntensities",
                                offset: int = 0, limit: int = 100) -> dict[str, Any]:
        """Read stored matrix indices and curves with provenance; indices are not inferred dye names."""
        return node.get_fluorescence_curves(path, channel_index, well_index, field, offset, limit)

    @public_tool(server)
    def export_experiment_file(path: str, format: str = "json", section: str = "all",
                                filename: str | None = None) -> dict[str, Any]:
        """Export real stored values into project data/exports; reject existing destinations."""
        return node.export_experiment_file(path, format, section, filename)

    @public_tool(server)
    def read_calibration(path: str, include_data: bool = False) -> dict[str, Any]:
        """Read calibration identity, dimensions and provenance; this does not apply or write calibration."""
        return node.read_calibration(path, include_data)

    @public_tool(server)
    def inspect_vendor_installation() -> dict[str, Any]:
        """Inspect installed vendor files and the actual XML gate without executing vendor assemblies."""
        return node.inspect_vendor_installation()

    @public_tool(server)
    def decode_protocol_frame(frame_hex: str, length_width: int = 2,
                               feature: dict[str, Any] | None = None) -> dict[str, Any]:
        """Validate and decode an offline hex frame; feature-dependent layouts require an explicit profile."""
        return node.decode_protocol_frame(frame_hex, length_width, feature)

    @public_tool(server)
    def protocol_catalog() -> dict[str, Any]:
        """Read recovered command constants and payload support; no commands are sent."""
        return node.protocol_catalog()

    @public_tool(server)
    def connect_instrument(port: str | None = None, feature: dict[str, Any] | None = None,
                           confirm: bool = False) -> dict[str, Any]:
        """Open an explicitly selected COM port and handshake.
        Requires hardware_enabled in local settings and confirm=true. Never scans ports.
        """
        return node.connect_instrument(port, feature, confirm)

    @public_tool(server)
    def disconnect_instrument() -> dict[str, Any]:
        """Close this node's connection. Disconnecting does not stop a physical experiment."""
        return node.disconnect_instrument()

    @public_tool(server)
    def prepare_run(input_xml: str, output_filename: str | None = None) -> dict[str, Any]:
        """Preflight a user-supplied vendor XML and save its launch plan; never launches software."""
        return node.prepare_run(input_xml, output_filename)

    @public_tool(server)
    def start_run(prepared_id: str, idempotency_key: str, confirm: bool = False) -> dict[str, Any]:
        """Launch a prepared vendor XML only after all gates and explicit hardware settings pass.
        Process startup is not proof the device started. Same idempotency key never repeats a launch.
        """
        return node.start_run(prepared_id, idempotency_key, confirm)

    @public_tool(server)
    def stop_run(run_id: str | None = None, confirm: bool = False, expected_serial_no: str | None = None) -> dict[str, Any]:
        """Request stop through a connected serial backend; acknowledgement is not confirmed physical stop.
        Does not terminate vendor software. XML-only jobs have no verified IPC stop path.
        """
        return node.stop_run(run_id, confirm, expected_serial_no)

    @public_tool(server)
    def get_run_data(run_id: str | None = None) -> dict[str, Any]:
        """Read serial captures or a local vendor-process job observation, with unverified association marked."""
        return node.get_run_data(run_id)

    @public_tool(server)
    def list_runs(limit: int = 50) -> dict[str, Any]:
        """Read persistent local launch records; they do not imply device completion."""
        return node.list_runs(limit)

    @public_tool(server)
    def connect_vendor_instrument(port: str, confirm: bool = False) -> dict[str, Any]:
        """Connect through the compiled .NET bridge and original verified vendor IInstrument.
        Requires hardware_enabled and confirm=true. Never starts an experiment.
        """
        return node.connect_vendor_instrument(port, confirm)

    @public_tool(server)
    def prepare_thermal_run(program: dict[str, Any]) -> dict[str, Any]:
        """Prepare the scoped empty-block 95 C 60 s + 40 x (95 C 10 s / 55 C 10 s) trial.
        Supports no acquisition, or explicit acquisition_channels=[0] with 55 C acquire=true
        for FAM data-return validation. Uses the configured Gene-9660 port and serial number.
        Preparation opens no hardware and pins the device identity.
        """
        return node.prepare_thermal_run(program)

    @public_tool(server)
    def start_thermal_run(prepared_id: str, idempotency_key: str, confirm: bool = False) -> dict[str, Any]:
        """Start a prepared scoped thermal trial through a durable native-controller worker.
        Requires hardware_enabled, a configured matching instrument and confirm=true. Same key never re-launches.
        Worker survives MCP disconnect; process startup alone does not confirm instrument startup.
        """
        return node.start_thermal_run(prepared_id, idempotency_key, confirm)

    @public_tool(server)
    def get_thermal_run_status(run_id: str) -> dict[str, Any]:
        """Read persisted native trial telemetry and final evidence without opening a COM port."""
        return node.get_thermal_run_status(run_id)

    @public_tool(server)
    def request_thermal_run_stop(run_id: str, confirm: bool = False) -> dict[str, Any]:
        """Write the scoped native worker's stop request. Does not kill processes or claim stop confirmed."""
        return node.request_thermal_run_stop(run_id, confirm)
