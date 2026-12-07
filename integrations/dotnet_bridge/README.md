# Windows bridge hosts

The [Chinese guide](../../README.zh-CN.md), [English guide](../../README.en.md) and [AI installation guide](../../README_AI.md) cover wiring, CP210x drivers and setup.

`build.ps1` builds the x64 .NET Framework JSONL bridge `Gene9660Bridge.exe`. `build_trial.ps1` builds `FunctionalTrialHost.exe` for the fixed thermal profiles. The installer runs both builds.

The generic bridge exposes explicit connection, identity, status and stop-request operations. The thermal host uses the native controller and startup validation. It checks the configured serial number against the actual device, Pt96 plate type, six channels and instrument version code 5. Vendor file fingerprints restrict the supported software build.

`scripts/configure_device.py` creates an isolated vendor deployment. `scripts/run_functional_trial.py --phase preflight --confirm` uses the same deployment and target checks as MCP. Hardware phases require the local hardware flag and explicit confirmation. The default offline phase initializes the vendor model without opening a COM port.

The MCP worker persists run records and holds the device lease. Device completion and stop outcomes are read from the native journal. Uncertain native outcomes retain the lease for operator review.
