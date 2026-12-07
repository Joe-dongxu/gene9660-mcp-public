"""Portable device setup and configuration migration, using synthetic files only."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from pcr_mhs.config import DEFAULTS, configured_target, load_settings
from pcr_mhs.deployment import configure_device, write_client_configs
from pcr_mhs.driver.functional_trial import FunctionalTrialService, digest, write_json
from pcr_mhs.state.lease import DeviceLease


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.temp) / "project with spaces"
        (self.root / "configs").mkdir(parents=True)
        write_json(self.root / "configs/default.json", copy.deepcopy(DEFAULTS))
        self.vendor = Path(self.temp) / "vendor"
        (self.vendor / "bin").mkdir(parents=True)
        (self.vendor / "bin/vendor.dll").write_bytes(b"SYNTHETIC - NEVER EXECUTE")
        (self.vendor / "config").mkdir()
        (self.vendor / "config/user.properties").write_bytes(b"other=true\r\nis_single_mode=false\r\n")
        self.enterContext(patch("pcr_mhs.deployment.inspect_vendor_installation", return_value={
            "report_build_matches": True, "native_architecture_matches": True}))

    def test_setup_is_local_preserves_source_and_generates_absolute_client_paths(self):
        original = digest(self.vendor / "config/user.properties")
        result = configure_device(self.root, self.vendor, "com17", "RECIPIENT-007")
        settings = load_settings(self.root)
        self.assertEqual(configured_target(settings), {"port": "COM17", "expected_serial": "RECIPIENT-007"})
        self.assertFalse(settings["hardware_enabled"])
        self.assertFalse(result["hardware_opened"])
        self.assertEqual(digest(self.vendor / "config/user.properties"), original)
        shadow = Path(result["vendor_shadow"])
        self.assertEqual((shadow / "config/user.properties").read_bytes(), b"other=true\r\nis_single_mode=true\r\n")
        pointer = json.loads((self.root / "runtime/functional_plan/trial_shadow.json").read_text())
        self.assertEqual(pointer["target"], result["target"])
        self.assertEqual(pointer["config_changes"][0]["before_sha256"], original)
        bridge = self.root / "integrations/dotnet_bridge"
        (bridge / "bin").mkdir(parents=True)
        (bridge / "bin/FunctionalTrialHost.exe").write_bytes(b"SYNTHETIC HOST - NEVER EXECUTE")
        (bridge / "FunctionalTrialHost.cs").write_text("synthetic host source", encoding="utf-8")
        program_path = Path(__file__).resolve().parents[1] / "configs/programs/empty-block-no-acquisition.json"
        prepared = FunctionalTrialService(self.root).prepare(json.loads(program_path.read_text(encoding="utf-8")))
        self.assertEqual(prepared["target"], result["target"])
        self.assertEqual(len(prepared["deployment"]["verified_input_files"]), 2)
        paths = write_client_configs(self.root)
        import tomllib
        toml = tomllib.loads(Path(paths["toml"]).read_text(encoding="utf-8"))
        self.assertIn(str(self.root.resolve()), toml["mcp_servers"]["gene9660"]["args"])

    def test_active_device_lease_prevents_reconfiguration(self):
        lease = DeviceLease(self.root / "runtime")
        lease.acquire("synthetic-existing-worker")
        with self.assertRaises(RuntimeError):
            configure_device(self.root, self.vendor, "COM17", "RECIPIENT-007")
        self.assertFalse((self.root / "configs/local.json").exists())
        self.assertEqual(lease.inspect()["owner"], lease.owner)
        lease.release()

    def test_invalid_target_and_failed_copy_leave_previous_configuration(self):
        local = self.root / "configs/local.json"
        write_json(local, {"hardware_enabled": False})
        previous = local.read_bytes()
        for port, serial in (("COM0", "SERIAL"), ("COM7", "../SERIAL")):
            with self.assertRaises(ValueError):
                configure_device(self.root, self.vendor, port, serial)
        with patch("pcr_mhs.deployment.shutil.copy2", side_effect=OSError("synthetic copy failure")):
            with self.assertRaises(OSError):
                configure_device(self.root, self.vendor, "COM17", "RECIPIENT-007")
        self.assertEqual(local.read_bytes(), previous)
        self.assertFalse((self.root / "runtime/functional_plan/trial_shadow.json").exists())
        self.assertIsNone(DeviceLease(self.root / "runtime").inspect())

    def test_legacy_serial_shape_and_partial_local_overlay_remain_readable(self):
        settings = copy.deepcopy(DEFAULTS)
        settings["serial"] = {"port": "COM7", "feature": None}
        write_json(self.root / "configs/default.json", settings)
        write_json(self.root / "configs/local.json", {"serial": {"expected_serial": "RECIPIENT-007"}})
        loaded = load_settings(self.root)
        self.assertEqual(configured_target(loaded), {"port": "COM7", "expected_serial": "RECIPIENT-007"})
        self.assertEqual(loaded["vendor_root"], str((self.root / ".vendor/Gene-9660").resolve()))
