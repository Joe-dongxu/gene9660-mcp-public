# AI-assisted installation of the public source package

Read the [Chinese](README.zh-CN.md) or [English](README.en.md) instructions. You need local file/terminal access and a client supporting local stdio MCP.

This repository distributes MCP source only. It does not include vendor binaries, saved accounts, calibration, driver binaries, portable Python, wheels, .NET installers or the private complete offline package. Do not promise installation using only COM/serial when vendor software and system prerequisites are absent.

1. Download the named public source ZIP and checksum from this repository's Release. Verify and extract to a writable local path. Confirm Windows x64, Python 3.11+ x64 (prefer 3.11) and full .NET Framework 4.x with the x64 C# compiler. Python dependencies are downloaded during source installation.
2. Guide the owner to follow the instrument's power-off procedure and connect the original screen communication cable to the computer using the original connectors. Close software holding the port. Inspect Windows metadata only; do not open serial ports during installation. The known CP2102 bridge is `VID_10C4 / PID_EA60`. Obtain the CP210x Universal Windows Driver from the official Silicon Labs site if necessary. The owner completes Windows administrator confirmation. Confirm a healthy `Silicon Labs CP210x USB to UART Bridge (COMx)`.
3. Locate the recipient's lawfully obtained matching vendor installation containing `bin` and `config`, asking for its location if needed. Do not retrieve or redistribute a private vendor bundle, request credentials or patch authentication. Nine core fingerprints must match the supported build.
4. Collect the actual COM number and the serial from the PCR instrument label, not the USB bridge serial. Run:

   ```powershell
   powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Install.ps1 -VendorRoot 'C:\PCR\Vendor\Gene-9660' -Port COM7 -SerialNumber YOUR_INSTRUMENT_SERIAL
   ```

   Substitute actual values. Add `-PythonExe` if the interpreter must be specified and `-WithReports` if plotting is needed. Setup creates an isolated vendor copy and generated client settings, and leaves hardware disabled.
5. Check `configs/local.json`, then run `.\.venv\Scripts\python.exe scripts\doctor.py --require-sdk --deployment --list-ports`. Confirm both hardware flags remain false. These are local file/metadata checks, not a handshake or hardware acceptance.
6. Merge the generated `gene9660` entry from `runtime/client-config/codex.toml` or `mcpServers.json` into the AI client's existing configuration. Preserve other services. Reconnect and call `get_project_info`, `get_status` and `list_capabilities`.
7. Report configured target, completed offline checks and remaining recipient hardware acceptance. Stop installation there; do not enable hardware, connect or run a program without separate explicit authorization.

Supported hardware is Gene-9660, Pt96, 96 wells, six channels and version code 5. The actual handshake must return the configured serial. Execution is limited to the two documented fixed 40-cycle empty-block profiles. Do not promise arbitrary programs, calibrated fluorescence, Ct/HRM or sample validation. Actual fluorescence interpretation requires the recipient's calibration.

Do not remove leases or terminate workers to force reconfiguration. An active or uncertain run must be resolved from its actual state. Preserve local runtime and user data. Vendor file mismatch requires matching software or additional compatibility work, not bypassing fingerprints.

This public source snapshot has no selected open-source license. Third-party software retains its own licensing terms. The original private complete bundle is not a public download option.
