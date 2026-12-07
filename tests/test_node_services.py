"""Integration regressions for controller ownership and user-facing local services."""
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from pcr_mhs.mhs.node import InstrumentNode

from test_data import synthetic_experiment_bytes

ROOT = Path(__file__).resolve().parents[1]


class NodeServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        for directory in ("configs", "manifest"):
            shutil.copytree(ROOT / directory, self.root / directory)
        (self.root / "data/samples").mkdir(parents=True)
        self.node = InstrumentNode(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def test_serial_constructor_failure_releases_lease(self):
        self.node.settings["hardware_enabled"] = True
        with patch("pcr_mhs.driver.serial_device.SerialDeviceDriver", side_effect=ValueError("bad COM")):
            with self.assertRaises(ValueError):
                self.node.connect_instrument("bad", confirm=True)
        self.assertIsNone(self.node._lease.inspect())

    def test_native_uncertain_connection_stays_manageable(self):
        self.node.settings["hardware_enabled"] = True
        candidate = Mock()
        candidate.connect.side_effect = TimeoutError("uncertain connection")
        with patch("pcr_mhs.driver.vendor_dotnet.VendorDotNetDriver", return_value=candidate):
            with self.assertRaises(TimeoutError):
                self.node.connect_vendor_instrument("COM999", confirm=True)
        self.assertIs(self.node.driver, candidate)
        self.assertEqual(self.node.active_backend, "vendor_dotnet")
        self.assertIsNotNone(self.node._lease.inspect())
        self.node.disconnect_instrument()
        candidate.disconnect.assert_called_once_with(explicit_authorization=True)
        candidate.close_static_host.assert_called_once()
        self.assertIsNone(self.node._lease.inspect())

    def test_existing_controller_prevents_other_backends(self):
        self.node.settings["hardware_enabled"] = True
        self.node._lease.acquire("vendor_xml_launch")
        another = InstrumentNode(self.root)
        another.settings["hardware_enabled"] = True
        with patch("pcr_mhs.driver.serial_device.SerialDeviceDriver") as constructor:
            with self.assertRaises(RuntimeError):
                another.connect_instrument("COM999", confirm=True)
            constructor.assert_not_called()
        self.node._lease.release()

    def test_xml_driver_is_cached_and_outputs_are_compatible(self):
        self.assertIs(self.node._xml_driver(), self.node._xml_driver())
        source = self.root / "data/samples/minimal.xml"
        source.write_text("<root/>", encoding="utf-8")
        prepared = self.node.prepare_run(str(source), "output.fqd")
        self.assertNotIn("output_must_be_inside_runtime_root", prepared["blockers"])
        self.assertNotIn("output_parent_missing", prepared["blockers"])
        self.assertFalse(prepared["can_launch"])

    def test_generated_results_remain_readable(self):
        directory = self.root / "runtime/vendor_xml/outputs/test"
        directory.mkdir(parents=True)
        result = directory / "result.fqd"
        result.write_bytes(synthetic_experiment_bytes())
        self.assertIsInstance(self.node.read_experiment_file(str(result)), dict)

    def test_rejected_launch_releases_lease(self):
        self.node.settings.update(hardware_enabled=True, xml_launch_enabled=True)
        driver = Mock()
        driver.last_launch_attempted = False
        driver.launch.side_effect = ValueError("preflight blocked before Popen")
        self.node._xml = driver
        with self.assertRaises(ValueError):
            self.node.start_run("prepared", "key", confirm=True)
        self.assertIsNone(self.node._lease.inspect())
        replay = self.node.start_run("prepared", "key", confirm=True)
        self.assertEqual(replay["state"], "launch_rejected")
        self.assertTrue(replay["replayed"])
        self.assertEqual(driver.launch.call_count, 1)

    def test_uncertain_launch_retains_lease_and_is_not_retried(self):
        self.node.settings.update(hardware_enabled=True, xml_launch_enabled=True)
        driver = Mock()
        driver.last_launch_attempted = True
        driver.launch.side_effect = OSError("Popen result uncertain")
        self.node._xml = driver
        with self.assertRaises(OSError):
            self.node.start_run("prepared", "key", confirm=True)
        self.assertIsNotNone(self.node._lease.inspect())
        replay = self.node.start_run("prepared", "key", confirm=True)
        self.assertEqual(replay["state"], "launch_failed_or_uncertain")
        self.assertEqual(driver.launch.call_count, 1)

    def test_ini_calibration_is_reachable_through_the_node(self):
        gains = list(Path(self.node.settings["vendor_root"]).rglob("*gain*.ini"))
        if not gains:
            self.skipTest("No gain-setting INI provided")
        self.assertIsInstance(self.node.read_calibration(str(gains[0])), dict)
