"""Build a private Windows x64 bundle from tracked MCP source and verified inputs.

No vendor assemblies are executed and no serial port is opened.
Large third-party components are release assets, never Git objects.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from pcr_mhs.driver.vendor_dotnet import EXPECTED_SHA256, file_sha256

VERSION = "0.4.0"
PYTHON_ARCHIVE_SHA256 = "67215a7bf1643e33d01b17ee3f1e91a8b0b39163746855ee02594bf0608f68b4"
PYTHON_URL = "https://github.com/astral-sh/python-build-standalone/releases/download/20261026/cpython-3.11.18%2B20261026-x86_64-pc-windows-msvc-install_only_stripped.tar.gz"
DOTNET_URL = "https://download.microsoft.com/download/f/3/a/f3a6af84-da23-40a5-8d1c-49cc10c8e76f/NDP48-x86-x64-AllOS-ENU.exe"
CONFIG_FILES = ("calculate.cfg", "dye.cfg", "selectable_columns.txt", "user.properties")
DRIVER_FILES = ("silabser.inf", "silabser.cat", "x64/silabser.sys")
BUILD_REQUIREMENTS = ("pip==26.3", "setuptools==84.2.1", "wheel==0.48.0")


def safe_input(path: Path) -> None:
    for entry in (path, *path.parents):
        if entry.is_symlink() or getattr(entry.lstat(), "st_file_attributes", 0) & 0x400:
            raise ValueError("Linked input paths are not accepted")


def copy_vendor(source: Path, destination: Path) -> dict:
    """Keep matched runtime binaries; omit per-user and per-device content."""
    for name, expected in EXPECTED_SHA256.items():
        if file_sha256(source / "bin" / name) != expected:
            raise ValueError(f"Unsupported vendor core: {name}")
    included = []
    for original in sorted((source / "bin").rglob("*")):
        safe_input(original)
        if not original.is_file():
            continue
        relative = original.relative_to(source)
        # Keep the installed vendor runtime, satellite resources and manual.
        # Exclude uninstall records, cached paths, logs and crash/temp files.
        if original.suffix.lower() not in {".exe", ".dll", ".config", ".conf", ".ini", ".xml", ".pdf"}:
            continue
        if original.name.lower().startswith("unins"):
            continue
        included.append(relative)
    included.extend(Path("config") / name for name in CONFIG_FILES)
    for relative in included:
        original = source / relative
        safe_input(original)
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        before = file_sha256(original)
        shutil.copy2(original, target)
        if before != file_sha256(target) or before != file_sha256(original):
            raise ValueError("A vendor input changed during packaging")
    return {"core_sha256": EXPECTED_SHA256, "included_files": len(included),
            "scope": "matched installed runtime and generic configuration; not a factory installer",
            "excluded": ["saved login user.cfg", "open_file.txt", "logs", "uninstaller",
                         "instrument calibration", "PCR templates", "report user templates",
                         "data", "experiment"],
            "binary_patches": False, "account_authentication_removed": False}


def convert_python(archive: Path, output: Path) -> None:
    if file_sha256(archive) != PYTHON_ARCHIVE_SHA256:
        raise ValueError("Unexpected standalone Python archive checksum")
    with tarfile.open(archive, "r:gz") as source, zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as target:
        for member in source:
            path = Path(member.name)
            if path.is_absolute() or ".." in path.parts or not path.parts or path.parts[0] != "python":
                raise ValueError("Unsafe Python archive member")
            if member.isdir():
                continue
            if not member.isfile():
                raise ValueError("Python archive must contain regular files only")
            with source.extractfile(member) as stream:
                target.writestr(path.as_posix(), stream.read())


def requirements() -> set[tuple[str, str]]:
    result = set()
    for line in [*(ROOT / "requirements.lock.txt").read_text().splitlines(),
                 *(ROOT / "requirements.reports.lock.txt").read_text().splitlines(), *BUILD_REQUIREMENTS]:
        line = line.strip()
        if line and not line.startswith("#"):
            name, version = line.split("==")
            result.add((re.sub(r"[-_.]+", "_", name).lower(), version))
    return result


def copy_wheels(source: Path, target: Path) -> int:
    needed = requirements()
    selected = {}
    for wheel in sorted(source.glob("*.whl")):
        safe_input(wheel)
        fields = wheel.name.split("-")
        key = (fields[0].lower(), fields[1])
        if key not in needed:
            continue
        if key in selected:
            raise ValueError(f"Ambiguous wheel for {key[0]}")
        selected[key] = wheel
    missing = needed - set(selected)
    if missing:
        raise ValueError(f"Missing offline wheels: {sorted(missing)}")
    target.mkdir(parents=True)
    for wheel in selected.values():
        shutil.copy2(wheel, target / wheel.name)
    return len(selected)


def build(args) -> Path:
    if subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT).strip():
        raise ValueError("Commit tracked source changes and remove untracked build inputs before packaging")
    source_commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT).decode().strip()
    for path in (args.vendor_root, args.python_archive, args.wheels_dir, args.driver_dir, args.dotnet_installer):
        safe_input(path.absolute())
    # Signing metadata is checked at build time and again before elevated setup.
    components = json.loads(args.component_metadata.read_text(encoding="utf-8-sig"))
    for key in ("cp210x", "dotnet"):
        if components[key].get("signature_status") != "Valid":
            raise ValueError(f"Unverified {key} input")
    archive_name = f"gene9660-mcp-v{VERSION}-windows-x64-complete"
    args.output_dir.mkdir(parents=True, exist_ok=True)
    archive = args.output_dir / (archive_name + ".zip")
    if archive.exists():
        raise FileExistsError(archive)
    with tempfile.TemporaryDirectory(prefix="gene9660-bundle-") as staging:
        project = Path(staging) / archive_name
        project.mkdir()
        tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).decode().split("\0")
        for name in filter(None, tracked):
            path = ROOT / name
            safe_input(path)
            target = project / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
        bundle = project / "bundle"
        bundle.mkdir()
        components["vendor"] = copy_vendor(args.vendor_root, bundle / "vendor/Gene-9660")
        for name in DRIVER_FILES:
            path = args.driver_dir / name
            safe_input(path)
            target = bundle / "drivers/CP210x" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
        if file_sha256(bundle / "drivers/CP210x/silabser.cat") != components["cp210x"]["catalog_sha256"]:
            raise ValueError("Driver catalog changed after signature verification")
        components["cp210x"]["package_scope"] = "exported signed Windows x64 driver package (INF/CAT/SYS)"
        (bundle / "system").mkdir()
        dotnet = bundle / "system/NDP48-x86-x64-AllOS-ENU.exe"
        shutil.copy2(args.dotnet_installer, dotnet)
        if file_sha256(dotnet) != components["dotnet"]["sha256"]:
            raise ValueError(".NET installer changed after signature verification")
        (bundle / "python").mkdir()
        convert_python(args.python_archive, bundle / "python/runtime.zip")
        components["python"] = {"version": "3.11.18", "distribution": "Astral python-build-standalone 20261026",
                                "source_url": PYTHON_URL, "source_sha256": PYTHON_ARCHIVE_SHA256,
                                "license": "Inside runtime.zip: python/LICENSE.txt and bundled package license files"}
        components["wheels"] = {"count": copy_wheels(args.wheels_dir, bundle / "wheels"),
                                "source": "PyPI; pinned by the bundled requirements files",
                                "licenses": "Preserved in each wheel's dist-info metadata"}
        (bundle / "build-requirements.lock.txt").write_text("\n".join(BUILD_REQUIREMENTS) + "\n", encoding="utf-8")
        shutil.copy2(ROOT / "docs/OFFLINE_BUNDLE.md", project / "START_HERE.md")
        (bundle / "THIRD_PARTY_NOTICES.txt").write_text(
            "Private recipient bundle. Third-party components retain their original ownership and licenses.\n"
            "Gene-9660: matched unmodified vendor binaries; not an installer and no saved account or calibration.\n"
            "CP210x: Silicon Laboratories Inc.; Microsoft WHCP-signed Windows driver package.\n"
            "Official driver information: https://www.silabs.com/software-and-tools/usb-to-uart-bridge-vcp-drivers\n"
            "Python: Astral python-build-standalone; PSF and bundled dependency licenses in runtime.zip.\n"
            "Python package license files remain in their original wheels.\n"
            "Microsoft .NET Framework 4.8: original signed offline installer and its embedded license.\n",
            encoding="utf-8")
        files = [{"path": p.relative_to(project).as_posix(), "bytes": p.stat().st_size, "sha256": file_sha256(p)}
                 for p in sorted(project.rglob("*")) if p.is_file()]
        manifest = {"format_version": 1, "package_version": VERSION, "source_commit": source_commit, "platform": "Windows x64",
                    "created_at": datetime.now(timezone.utc).isoformat(), "components": components, "files": files,
                    "installation_opens_hardware": False, "required_device_inputs": ["port", "instrument_serial"]}
        (bundle / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as output:
            for path in sorted(project.rglob("*")):
                if path.is_file():
                    output.write(path, path.relative_to(project.parent).as_posix())
    checksum = archive.with_suffix(archive.suffix + ".sha256")
    checksum.write_text(f"{file_sha256(archive)}  {archive.name}\n", encoding="ascii")
    return archive


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("vendor-root", "python-archive", "wheels-dir", "driver-dir", "dotnet-installer", "component-metadata", "output-dir"):
        parser.add_argument("--" + name, type=Path, required=True)
    print(build(parser.parse_args()))
