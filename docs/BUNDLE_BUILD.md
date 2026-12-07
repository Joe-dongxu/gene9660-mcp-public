# Build the private complete Windows bundle

`scripts/build_offline_bundle.py` copies tracked MCP files, the fingerprint-matched vendor runtime and explicit third-party inputs. The third-party payload belongs in the private ZIP release asset, outside Git. Run the build from a clean checkout after committing source changes.

Inputs used for v0.4.0:

| Component | Pinned input |
| --- | --- |
| Vendor | Nine core hashes in `vendor_dotnet.EXPECTED_SHA256`; installed `bin` plus four generic config files |
| Python | CPython 3.11.18 x64, Astral python-build-standalone 20261026; SHA-256 pinned in builder |
| Python wheels | `requirements.lock.txt`, `requirements.reports.lock.txt`; pip 26.3, setuptools 84.2.1, wheel 0.48.0 |
| CP210x | Silicon Laboratories 11.6.0.420 x64, INF/CAT/SYS exported from Windows DriverStore; Microsoft WHCP signature verified |
| .NET | Original Microsoft .NET Framework 4.8 offline installer; Microsoft signature verified |

Download the Python archive from the URL pinned in the builder; compare its hash with the upstream GitHub release asset digest. Download the .NET installer from Microsoft's official site. Export the CP210x package from a verified installation or use the official driver package. Do not substitute unsigned driver files.

Download wheels with CPython 3.11 / Windows amd64 tags and `--only-binary=:all: --no-deps`, using the two lock files and the three build requirements. `pip check` during a clean, offline recipient installation verifies the complete closure, including report plotting dependencies. Keep the license files in the original wheels and Python archive.

Create component metadata after checking Authenticode on the exact inputs. The JSON contains `cp210x.version`, `cp210x.signature_status`, `cp210x.signer`, `cp210x.catalog_sha256`, `cp210x.source`, and `dotnet.signature_status`, `dotnet.signer`, `dotnet.sha256`, `dotnet.source_url`. All signature statuses must be `Valid`.

```powershell
python scripts\build_offline_bundle.py --vendor-root C:\Vendor\Gene-9660 --python-archive C:\Assets\python.tar.gz --wheels-dir C:\Assets\wheels --driver-dir C:\Assets\CP210x --dotnet-installer C:\Assets\NDP48-x86-x64-AllOS-ENU.exe --component-metadata C:\Assets\components.json --output-dir C:\Output
```

The builder rejects unmatched core binaries, missing wheels, unsafe archive paths and linked input files. It excludes saved `user.cfg`, cached paths, logs, uninstall records, calibration, user templates, experiment data and the reverse-engineering material. Core vendor binaries remain unchanged. Generic configuration files remain unchanged during packaging; recipient setup records the `is_single_mode=true` change in its isolated local copy.

Before distributing: compare the ZIP hash, extract to a new path, verify `bundle/manifest.json`, run `Install.ps1` with a synthetic COM and serial using an empty pip cache, then run the doctor, offline native initialization and stdio MCP checks. Do not connect or run an instrument as part of package validation. Verify repository privacy before uploading a release asset.
