"""XML and process lifecycle checks never launch the original EXE or DLLs."""
from __future__ import annotations

import copy
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pcr_mhs.driver.vendor_dotnet import VendorDotNetDriver, read_xml_run_gate
from pcr_mhs.driver.xml_runner import XmlRunDriver
from pcr_mhs.workflow.vendor_xml import (VendorXmlError, parse_timespan_seconds,
                                         parse_vendor_xml, vendor_boolean)

ROOT = Path(__file__).resolve().parents[1]
VENDOR = (Path(__file__).resolve().parents[1] / ".vendor/Gene-9660")
BRIDGE = ROOT / "integrations" / "dotnet_bridge" / "bin" / "Gene9660Bridge.exe"
XML = '''<Experiment Type="Absolute" Name="synthetic-only" Comment="no hardware">
<ReferenceDye>R</ReferenceDye><ConcentrationUnit>u</ConcentrationUnit>
<Protocol><Hotlid>105</Hotlid><LiqQuant>20</LiqQuant><Stages><Stage Type="Cycle">
<CycleCount>2</CycleCount><StepTemp>0.1</StepTemp><StepHoldingTime>00:00:01.9</StepHoldingTime>
<Steps><Step Temp="60.5" Time="00:00:03.9" Rate="1" Sampling="true">
<Dissociation>TRUE</Dissociation><SecondTemp>61</SecondTemp><StepSize>0.2</StepSize>
<StepDelayCycle>2</StepDelayCycle><GradTemp>1.5</GradTemp></Step></Steps>
</Stage></Stages></Protocol>
<Detectors><Detector Id="1" Name="D" Dye="FAM"><EndogenousControl>true</EndogenousControl></Detector></Detectors>
<Wells><Well Name="A1" SampleId="synthetic"><Tasks><Task DetectorId="1" Type="Standard"><Concentration>2</Concentration></Task></Tasks></Well></Wells>
<Thresholds><Threshold AutomaticThreshold=" true " ChannelIndex="0" DetectorName="D">100</Threshold></Thresholds>
<Gain Type="Custom"><AutoGainTargetIntensities>1,2.5</AutoGainTargetIntensities><CustomGains>1,2</CustomGains></Gain>
</Experiment>'''


class VendorXmlTests(unittest.TestCase):
    def test_every_recovered_field_maps_and_preserves_scope(self):
        result = parse_vendor_xml(XML)
        self.assertTrue(result["valid"], result["issues"])
        self.assertFalse(result["execution_ready"])
        self.assertFalse(result["vendor_pre_run_checks_performed"])
        model = result["model"]
        self.assertEqual(model["PassiveReferenceDyeName"], "R")
        self.assertEqual(model["ConcentrationUnit"], "u")
        stage = model["Program"]["Stages"][0]
        self.assertEqual(stage["StepHoldingSeconds"], 1)
        step = stage["Steps"][0]
        self.assertEqual(step, {"TargetTemp": 60.5, "HoldingSeconds": 3, "RampRate": 1.0,
                               "IsScan": True, "StepTemp": .2, "IsDissociation": True,
                               "ExtionTargetTemp": 61, "ExtionBeginCycle": 2, "GradTemp": 1.5})
        self.assertTrue(model["Program"]["IsCoverEnabled"])
        self.assertTrue(model["Detectors"][0]["IsEndogenousControl"])
        self.assertEqual(model["Wells"][0]["Tasks"][0]["KnownConcentration"], 2)
        self.assertTrue(model["AssaySettings"][0]["AutomaticThreshold"])
        self.assertEqual(model["Gain"]["CustomGains"], [1, 2])

    def test_boolean_helpers_are_not_conflated(self):
        self.assertFalse(vendor_boolean("1"))
        self.assertFalse(vendor_boolean(" true "))
        self.assertTrue(vendor_boolean("TRUE"))
        self.assertFalse(vendor_boolean(None))
        result = parse_vendor_xml(XML.replace('AutomaticThreshold=" true "', 'AutomaticThreshold="1"'))
        self.assertFalse(result["valid"])

    def test_infinite_holding_override_and_unknown_numeric_enum(self):
        model = parse_vendor_xml(XML.replace('Stage Type="Cycle"', 'Stage Type="4"'))["model"]
        self.assertEqual(model["Program"]["Stages"][0]["Steps"][0]["HoldingSeconds"], 2147483647)
        result = parse_vendor_xml(XML.replace('Stage Type="Cycle"', 'Stage Type="99"'))
        self.assertTrue(any("numeric value 99" in item for item in result["warnings"]))

    def test_unresolved_detector_and_unknown_fields_are_visible(self):
        result = parse_vendor_xml(XML.replace('DetectorId="1"', 'DetectorId="2"').replace("</Protocol>", "<Hidden>1</Hidden></Protocol>"))
        self.assertFalse(result["valid"])
        self.assertIn("Experiment/Protocol/Hidden", result["unknown_paths"])

    def test_xml_entity_and_invalid_numeric_input_rejected(self):
        with self.assertRaises(VendorXmlError):
            parse_vendor_xml('<!DOCTYPE Experiment [<!ENTITY x "boom">]><Experiment Type="Absolute">&x;</Experiment>')
        self.assertFalse(parse_vendor_xml(XML.replace('Temp="60.5"', 'Temp="NaN"'))["valid"])

    def test_timespan_fraction_days_and_overflow(self):
        self.assertEqual(parse_timespan_seconds("1.02:03:04.999"), 93784)
        self.assertEqual(parse_timespan_seconds("-00:00:01.999"), -1)
        with self.assertRaises(VendorXmlError):
            parse_timespan_seconds("00:60:00")
        with self.assertRaises(VendorXmlError):
            parse_timespan_seconds("999999999")


class GateTests(unittest.TestCase):
    def test_gate_uses_exact_lowercase_true_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "bin").mkdir()
            (root / "bin" / "default.conf").write_bytes(b"synthetic")
            for value in (None, "True", "TRUE", " true", "true ", "1", "false", "true"):
                with self.subTest(value=value), patch("pcr_mhs.data.read_software_settings", return_value={"properties": {"IsSingleDocument": value}}):
                    result = read_xml_run_gate(root)
                    self.assertEqual(result["enabled"], value == "true")
                    self.assertEqual(set(result) & {"maintenance_password", "Properties"}, set())

    @unittest.skipUnless(VENDOR.is_dir(), "Original software is not installed on this host")
    def test_real_setting_disables_xml_route_without_exposing_other_keys(self):
        result = read_xml_run_gate(VENDOR)
        self.assertTrue(result["observed"])
        self.assertIsNone(result["value"])
        self.assertFalse(result["enabled"])


class FakeProcess:
    pid = 12345
    exit_code = None
    def poll(self):
        return self.exit_code


class XmlProcessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.runtime = Path(self.temp.name)
        self.source = self.runtime / "input.xml"
        self.source.write_text(XML, encoding="utf-8")
        self.output = self.runtime / "output.fqd"
        self.process = FakeProcess()
        self.calls = []
        def popen(*args, **kwargs):
            self.calls.append((args, kwargs))
            return self.process
        self.driver = XmlRunDriver(self.runtime / "vendor", self.runtime, launch_enabled=True, popen_factory=popen)
        self.inspection = {"report_build_matches": True, "native_architecture_matches": True,
                           "dotnet_framework_present": True, "xml_run_gate": {"enabled": True, "sha256": "gate-a"},
                           "files": [{"sha256": "vendor-a"}]}
        self.patcher = patch("pcr_mhs.driver.xml_runner.inspect_vendor_installation", side_effect=lambda _: copy.deepcopy(self.inspection))
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def test_preparation_does_not_start_anything_and_is_persisted(self):
        prepared = self.driver.prepare_run(self.source, self.output)
        self.assertTrue(prepared["can_launch"], prepared["blockers"])
        self.assertEqual(prepared["command"][1], "/run")
        self.assertEqual(len(prepared["command"]), 4)
        self.assertEqual(self.calls, [])
        self.assertTrue((self.runtime / "prepared" / (prepared["prepared_id"] + ".json")).is_file())

    def test_launch_requires_authorization_and_rechecks_gate(self):
        prepared = self.driver.prepare_run(self.source, self.output)
        with self.assertRaises(PermissionError):
            self.driver.launch(prepared["prepared_id"])
        self.assertFalse(self.driver.last_launch_attempted)
        self.inspection["xml_run_gate"]["enabled"] = False
        with self.assertRaises(ValueError):
            self.driver.launch(prepared["prepared_id"], explicit_authorization=True)
        self.assertFalse(self.driver.last_launch_attempted)
        self.assertEqual(self.calls, [])

    def test_each_attempt_resets_popen_flag_before_authorization(self):
        prepared = self.driver.prepare_run(self.source, self.output)
        self.driver.launch(prepared["prepared_id"], explicit_authorization=True)
        self.assertTrue(self.driver.last_launch_attempted)
        with self.assertRaises(PermissionError):
            self.driver.launch(prepared["prepared_id"])
        self.assertFalse(self.driver.last_launch_attempted)

    def test_popen_exception_preserves_attempted_and_uncertain_lock(self):
        prepared = self.driver.prepare_run(self.source, self.output)
        problem = OSError("synthetic Popen failure")
        def fail(*args, **kwargs):
            raise problem
        self.driver._popen = fail
        with self.assertRaises(OSError) as caught:
            self.driver.launch(prepared["prepared_id"], explicit_authorization=True)
        self.assertIs(caught.exception, problem)
        self.assertTrue(self.driver.last_launch_attempted)
        self.assertTrue((self.runtime / "xml-launch.lock").is_file())

    def test_pre_popen_persistence_error_preserves_exception_and_clears_lock(self):
        prepared = self.driver.prepare_run(self.source, self.output)
        problem = OSError("synthetic record error")
        with patch.object(self.driver, "_write", side_effect=problem):
            with self.assertRaises(OSError) as caught:
                self.driver.launch(prepared["prepared_id"], explicit_authorization=True)
        self.assertIs(caught.exception, problem)
        self.assertFalse(self.driver.last_launch_attempted)
        self.assertFalse((self.runtime / "xml-launch.lock").exists())
        self.assertEqual(self.calls, [])

    def test_launch_detects_input_vendor_and_record_changes(self):
        prepared = self.driver.prepare_run(self.source, self.output)
        self.source.write_text(XML.replace("synthetic-only", "changed"), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.driver.launch(prepared["prepared_id"], explicit_authorization=True)
        self.source.write_text(XML, encoding="utf-8")
        self.inspection["files"][0]["sha256"] = "vendor-b"
        with self.assertRaisesRegex(ValueError, "Vendor files"):
            self.driver.launch(prepared["prepared_id"], explicit_authorization=True)
        path = self.runtime / "prepared" / (prepared["prepared_id"] + ".json")
        record = json.loads(path.read_text(encoding="utf-8"))
        record["command"][1] = "/other"
        path.write_text(json.dumps(record), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "record has changed"):
            self.driver.launch(prepared["prepared_id"], explicit_authorization=True)

    def test_fake_launch_poll_and_stop_preserve_hardware_uncertainty(self):
        prepared = self.driver.prepare_run(self.source, self.output)
        run_id = self.driver.launch(prepared["prepared_id"], explicit_authorization=True, run_id="test-run")
        self.assertEqual(self.driver.launch(prepared["prepared_id"], explicit_authorization=True, run_id=run_id), run_id)
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(self.calls[0][1]["shell"])
        self.assertEqual(self.driver.poll(run_id)["state"], "process_running")
        self.output.write_bytes(b"not a real experiment")
        self.assertEqual(self.driver.poll(run_id)["state"], "output_observed")
        self.process.exit_code = 0
        result = self.driver.poll(run_id)
        self.assertEqual(result["state"], "process_exited_result_unverified")
        self.assertIsNone(result["experiment_completed"])
        self.assertFalse(result["hardware_verified"])
        with self.assertRaises(NotImplementedError):
            self.driver.stop_run(run_id)
        self.assertTrue((self.runtime / "xml-launch.lock").is_file())

    def test_restart_never_guesses_process_or_completed_state(self):
        prepared = self.driver.prepare_run(self.source, self.output)
        run_id = self.driver.launch(prepared["prepared_id"], explicit_authorization=True)
        restarted = XmlRunDriver(self.runtime / "vendor", self.runtime)
        self.assertEqual(restarted.poll(run_id)["state"], "process_tracking_lost")


@unittest.skipUnless(os.name == "nt" and BRIDGE.is_file() and VENDOR.is_dir(), "Built Windows bridge and original static files are required")
class CompiledBridgeStaticTests(unittest.TestCase):
    def test_jsonl_inspection_never_loads_vendor_assemblies(self):
        with tempfile.TemporaryDirectory() as directory:
            driver = VendorDotNetDriver(VENDOR, Path(directory), bridge_executable=BRIDGE)
            try:
                capabilities = driver.request("capabilities")
                self.assertFalse(capabilities["hardware_enabled"])
                self.assertFalse(capabilities["start_run_supported"])
                self.assertIn("request_stop", capabilities["actions"])
                inventory = driver.request("inspect_installation")
                self.assertFalse(inventory["vendor_assemblies_loaded"])
                self.assertTrue(all(item["report_build_match"] for item in inventory["files"]))
                self.assertFalse(driver.request("read_status")["connected"])
                with self.assertRaises(PermissionError):
                    driver.connect("COM999", explicit_authorization=True)
            finally:
                driver.close_static_host()
                self.assertEqual(driver.host_status()["host_state"], "closed")
                with patch("pcr_mhs.driver.vendor_dotnet.subprocess.Popen") as start:
                    driver.close_static_host()
                    with self.assertRaises(RuntimeError):
                        driver.request("capabilities")
                    start.assert_not_called()


class FakeHost:
    def __init__(self, code=None):
        self.code = code
        self.stdin = io.StringIO()
        self.stdout = io.StringIO()
        self.stderr = None
    def poll(self):
        return self.code
    def wait(self, timeout=None):
        if self.code is None:
            raise AssertionError("A possibly connected live host must not be waited/terminated here")
        return self.code
    def terminate(self):
        raise AssertionError("Never terminate a hardware host")
    def kill(self):
        raise AssertionError("Never kill a hardware host")


class BridgeLifecycleTests(unittest.TestCase):
    def driver(self, process=None):
        driver = VendorDotNetDriver(ROOT / "synthetic-vendor", hardware_enabled=True,
                                   request_timeout=.01)
        if process is not None:
            driver._process = process
            driver._host_state = "running"
        return driver

    def test_unstarted_failed_candidate_disconnect_never_creates_host(self):
        driver = self.driver()
        with patch("pcr_mhs.driver.vendor_dotnet.subprocess.Popen") as start:
            self.assertTrue(driver.disconnect(explicit_authorization=True)["connection_closed"])
            driver.close_static_host()
            self.assertEqual(driver.snapshot().connection_state, "not_connected")
            start.assert_not_called()

    def test_exited_host_cleanup_is_idempotent_and_never_restarts(self):
        host = FakeHost(7)
        driver = self.driver(host)
        driver._last_status = {"connected": True}
        with patch("pcr_mhs.driver.vendor_dotnet.subprocess.Popen") as start:
            result = driver.cleanup_exited_host()
            self.assertTrue(result["host_exited"])
            self.assertEqual(result["host_exit_code"], 7)
            self.assertFalse(result["instrument_stop_confirmed"])
            self.assertTrue(host.stdin.closed)
            self.assertTrue(host.stdout.closed)
            self.assertEqual(driver.snapshot().connection_state, "unknown")
            self.assertEqual(driver.snapshot().device_error, "bridge_exited")
            with self.assertRaises(RuntimeError):
                driver.request("capabilities")
            driver.close_static_host()
            self.assertTrue(driver.disconnect(explicit_authorization=True)["connection_closed"])
            start.assert_not_called()

    def test_exited_host_is_detected_by_close_without_read_status_or_restart(self):
        host = FakeHost(0)
        driver = self.driver(host)
        with patch.object(driver, "request") as request:
            driver.close_static_host()
            request.assert_not_called()
        self.assertTrue(host.stdin.closed)
        self.assertEqual(driver.host_status()["host_state"], "exited")

    def test_connected_live_host_is_not_cleaned_or_closed(self):
        host = FakeHost()
        driver = self.driver(host)
        self.assertFalse(driver.cleanup_exited_host()["host_exited"])
        with patch.object(driver, "request", return_value={"connected": True}):
            with self.assertRaises(RuntimeError):
                driver.close_static_host()
        self.assertIs(driver._process, host)
        self.assertFalse(host.stdin.closed)
        self.assertFalse(host.stdout.closed)

    def test_timed_out_live_connect_is_preserved_and_status_remains_unknown(self):
        host = FakeHost()
        driver = self.driver(host)
        with self.assertRaises(TimeoutError):
            driver.connect("COM999", explicit_authorization=True)
        self.assertIs(driver._process, host)
        self.assertFalse(host.stdin.closed)
        self.assertEqual(driver.snapshot().connection_state, "unknown")
        self.assertEqual(driver.host_status()["last_error"], "bridge_request_timeout")
        self.assertFalse(driver.cleanup_exited_host()["connection_closed"])


if __name__ == "__main__":
    unittest.main()
