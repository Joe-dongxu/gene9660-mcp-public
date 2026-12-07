# Gene-9660 96-well PCR MCP: public source preview

[中文说明](README.zh-CN.md) · [AI installation guide](README_AI.md)

A local stdio MCP for a recipient's computer, using their separately and lawfully obtained matching vendor software to communicate with their connected Gene-9660.

## Download and requirements

Download `gene9660-mcp-v0.4.0-public-source.zip` and the matching `.sha256` from the [public release](https://github.com/Joe-dongxu/gene9660-mcp-public/releases/tag/v0.4.0-public.1). This package contains MCP source, configuration, installation helpers and tests. It excludes vendor software, driver binaries and the complete offline dependency bundle. See [public release scope](docs/PUBLIC_RELEASE.md).

```powershell
Get-FileHash .\gene9660-mcp-v0.4.0-public-source.zip -Algorithm SHA256
```

Verify and extract the whole ZIP into a writable local folder. Prepare Windows 10/11 x64, Python 3.11+ x64 (3.11 recommended), full .NET Framework 4.x including the x64 C# compiler, matching vendor software with `bin` and `config`, a CP210x driver and a client supporting local stdio MCP. Nine core vendor file hashes are enforced; another software build for the same model may not match. Source installation downloads Python dependencies and requires internet access. Vendor software is not downloaded from a private bundle by these instructions.

## Wiring and driver

With the instrument powered off according to its procedure, move the communication cable previously attached to the original screen to the computer using the original connectors. Power on as specified. Close vendor software that occupies the port.

The observed bridge is CP2102, `VID_10C4 / PID_EA60`. A missing driver can produce a USB device without a COM port and error code 28. Obtain the CP210x Universal Windows Driver from [Silicon Labs](https://www.silabs.com/software-and-tools/usb-to-uart-bridge-vcp-drivers) and follow its Device Manager installation instructions, completing Windows administrator confirmation when needed.

Confirm a healthy `Silicon Labs CP210x USB to UART Bridge (COMx)`. Use its actual COM number and the serial on the PCR instrument label. Do not substitute the USB bridge serial. Recheck the port after changing USB sockets.

## Installation and AI configuration

An AI with local file/terminal access can read `README_AI.md`, or run this command in the project folder:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Install.ps1 -VendorRoot 'C:\PCR\Vendor\Gene-9660' -Port COM7 -SerialNumber YOUR_INSTRUMENT_SERIAL
```

Replace the vendor path, port and instrument serial. Add `-PythonExe 'C:\Python311\python.exe'` for an explicit interpreter and `-WithReports` for plotting support.

Setup creates `.venv`, installs dependencies, compiles the bridge hosts, fingerprints an isolated vendor copy under `runtime/vendor_trials` and selects the vendor's local serial mode with `is_single_mode=true` only in that copy. Device settings are saved to ignored `configs/local.json`. Vendor binaries are not patched and GUI/online authentication is not removed.

Merge only the generated `gene9660` entry from `runtime/client-config/codex.toml` or `mcpServers.json` into your client's existing MCP configuration and reconnect. Preserve other entries.

```powershell
.\.venv\Scripts\python.exe scripts\doctor.py --require-sdk --deployment --list-ports
```

Doctor verifies local files and Windows metadata without opening serial ports. Call `get_project_info` and `get_status` to inspect the service. Setup leaves `hardware_enabled` and `xml_launch_enabled` false.

## Operation limits

Hardware is scoped to Gene-9660, Pt96, 96 wells, six channels and instrument version code 5. The actual handshake serial must match the configured target. Each recipient must validate their own instrument installation.

The two fixed empty-block programs use 95 C for 60 seconds and 40 cycles of 95 C for 10 seconds and 55 C for 10 seconds, with a 105 C lid and a 20 µL vendor model volume field. One disables acquisition; the other acquires FAM wire channel 0 at 55 C. This does not establish sample amplification, Ct/HRM, other-channel or calibration validation. Fluorescence interpretation requires the recipient instrument's calibration.

Only after explicit authorization and checking wiring, model, COM and instrument serial, set `hardware_enabled=true` in `configs/local.json`. The following command actually connects to hardware:

```powershell
.\.venv\Scripts\python.exe scripts\run_functional_trial.py --phase preflight --confirm
```

Use `prepare_thermal_run`, `start_thermal_run`, `get_thermal_run_status` and `request_thermal_run_stop` for scoped runs. Starting also requires `confirm=true` and an idempotency key. Installation never performs preflight or starts a run. Reconfigure and prepare again after changing targets; regenerate absolute client settings after moving the directory.

Offline tests: `python -m unittest discover -s tests -q`; plotting tests require `requirements.reports.lock.txt`. Missing real samples or vendor inputs cause conditional skips, not hardware validation.

The owner has not selected an open-source license for this MCP snapshot. Publication does not license third-party vendor software.
