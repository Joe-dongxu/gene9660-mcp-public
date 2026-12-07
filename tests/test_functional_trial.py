"""Offline durable thermal-worker regressions; no COM port or vendor code is opened."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from pcr_mhs.config import DEFAULTS, load_settings
from pcr_mhs.driver.functional_trial import FunctionalTrialService, digest, validate_scoped_program, write_json
from pcr_mhs.safety.policy import OperationDisabled
from pcr_mhs.state.lease import DeviceLease


def program(acquisition=False):
    value = {"name": "offline-thermal-worker-test", "well_count": 96, "cover_temperature_c": 105,
            "tube_volume_ul": 20, "stages": [
                {"repetitions": 1, "steps": [{"temperature_c": 95, "hold_seconds": 60, "acquire": False}]},
                {"repetitions": 40, "steps": [
                    {"temperature_c": 95, "hold_seconds": 10, "acquire": False},
                    {"temperature_c": 55, "hold_seconds": 10, "acquire": False}]}]}
    if acquisition:
        value['acquisition_channels'] = [0]
        value['stages'][1]['steps'][1]['acquire'] = True
    return value


class FunctionalTrialTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        (self.root / "configs").mkdir()
        settings = copy.deepcopy(DEFAULTS)
        settings["hardware_enabled"] = True
        settings["serial"]["port"] = "COM3"
        settings["serial"]["expected_serial"] = "TEST-001"
        write_json(self.root / "configs/default.json", settings)
        self.trial = self.root / "runtime/vendor_trials/test"
        self.shadow = self.trial / "vendor_shadow"
        (self.shadow / "bin").mkdir(parents=True)
        dependency = self.shadow / "bin/vendor.dll"
        dependency.write_bytes(b"SYNTHETIC - NEVER EXECUTE")
        (self.shadow / "config").mkdir()
        configuration = self.shadow / "config/user.properties"
        configuration.write_text("is_single_mode=false\n", encoding="utf-8")
        write_json(self.trial / "source_copy_manifest.json", {"files": [
            {"relative_path": "bin/vendor.dll", "sha256": digest(dependency)},
            {"relative_path": "config/user.properties", "sha256": digest(configuration)}]})
        (self.root / "runtime/functional_plan").mkdir()
        write_json(self.root / "runtime/functional_plan/trial_shadow.json",
                   {"trial_root": str(self.trial), "vendor_shadow": str(self.shadow)})
        bridge = self.root / "integrations/dotnet_bridge"
        (bridge / "bin").mkdir(parents=True)
        (bridge / "bin/FunctionalTrialHost.exe").write_bytes(b"FAKE HOST - NEVER EXECUTE")
        (bridge / "FunctionalTrialHost.cs").write_text("fake host source", encoding="utf-8")
        self.spawn = Mock(return_value=SimpleNamespace(pid=12345))
        self.service = FunctionalTrialService(self.root, process_factory=self.spawn)

    def tearDown(self):
        self.temp.cleanup()

    def start(self):
        prepared = self.service.prepare(program())
        return self.service.start(prepared["prepared_id"], "offline-key", confirm=True)

    def fake_host(self, *, completed=True, closed=True, invoked=True, raises=False):
        def spawn(command, **options):
            self.assertIn("--program-json", command)
            self.assertIn("7200", command)
            self.assertIn(load_settings(self.root)["serial"]["expected_serial"], command)
            self.assertEqual(command[0], str(self.root / "integrations/dotnet_bridge/bin/FunctionalTrialHost.exe"))
            directory = Path(command[command.index("--report-dir") + 1])
            events = []
            if invoked:
                events += [{"event": "run_invoking", "data": {}}]
                events += [{"event": "runtime", "observed_at": "2026-10-16T08:00:00Z", "data": {
                    "run_state": "Completed" if completed else "Running", "wire_runtime": {"cycle_index": 39}}}]
            events += [{"event": "trial_result", "data": {"completed_functional_run": completed}}]
            if closed:
                events += [{"event": "connection_closed", "data": {}}]
            (directory / "trial.events.jsonl").write_text("\n".join(json.dumps(e) for e in events), encoding="utf-8")
            process = Mock(pid=98765)
            process.wait.side_effect = OSError("host observer failure") if raises else None
            process.wait.return_value = 0 if completed else 3
            return process
        return spawn

    def test_rejects_different_run_unknown_fields_and_boolean_numbers(self):
        for mutate in (lambda p: p.update({"extra": 1}),
                       lambda p: p["stages"][1].update(repetitions=39),
                       lambda p: p["stages"][0]["steps"][0].update(acquire=True),
                       lambda p: p["stages"][0].update(repetitions=True),
                       lambda p: p["stages"][1]["steps"][1].update(temperature_c=60)):
            value = program()
            mutate(value)
            with self.assertRaises(ValueError):
                validate_scoped_program(value)
        self.assertEqual(validate_scoped_program(program()), program())

    def test_exact_FAM_55_acquisition_profile_and_unknown_channel_rejection(self):
        value = program(acquisition=True)
        self.assertEqual(validate_scoped_program(value), value)
        prepared = self.service.prepare(value)
        self.assertTrue(prepared['acquisition_requested'])
        self.spawn.assert_not_called()
        for mutate in (lambda p: p.update(acquisition_channels=[1]),
                       lambda p: p.update(acquisition_channels=[False]),
                       lambda p: p.update(acquisition_channels=[0, 1]),
                       lambda p: p['stages'][1]['steps'][1].update(acquire=False),
                       lambda p: p['stages'][1]['steps'][0].update(acquire=True),
                       lambda p: p.pop('acquisition_channels')):
            bad = program(acquisition=True)
            mutate(bad)
            with self.assertRaises(ValueError):
                validate_scoped_program(bad)

    def test_prepare_does_not_spawn_and_pins_deployment(self):
        prepared = self.service.prepare(program())
        self.assertFalse(prepared["hardware_opened"])
        self.assertEqual(prepared["deployment"]["shadow"], str(self.shadow))
        self.assertEqual(len(prepared["program_sha256"]), 64)
        self.spawn.assert_not_called()
        self.assertIsNone(DeviceLease(self.root / "runtime").inspect())

    def test_recipient_port_and_serial_reach_the_worker(self):
        path = self.root / "configs/default.json"
        settings = json.loads(path.read_text(encoding="utf-8"))
        settings["serial"].update(port="COM17", expected_serial="RECIPIENT-007")
        write_json(path, settings)
        started = self.start()
        host = self.fake_host()

        def observe(command, **options):
            self.assertEqual(command[command.index("--port") + 1], "COM17")
            self.assertEqual(command[command.index("--expected-serial") + 1], "RECIPIENT-007")
            return host(command, **options)

        self.assertTrue(self.service.execute_worker(started["run_id"], host_factory=observe)["physical_completion_verified"])

    def test_target_change_after_prepare_or_worker_spawn_cannot_open_host(self):
        prepared = self.service.prepare(program())
        path = self.root / "configs/default.json"
        settings = json.loads(path.read_text(encoding="utf-8"))
        settings["serial"]["expected_serial"] = "OTHER-001"
        write_json(path, settings)
        with self.assertRaisesRegex(ValueError, "instrument changed"):
            self.service.start(prepared["prepared_id"], "changed-target", confirm=True)
        self.spawn.assert_not_called()
        settings["serial"]["expected_serial"] = "TEST-001"
        write_json(path, settings)
        started = self.start()
        settings["serial"]["port"] = "COM19"
        write_json(path, settings)
        host = Mock()
        with self.assertRaisesRegex(ValueError, "instrument changed"):
            self.service.execute_worker(started["run_id"], host_factory=host)
        host.assert_not_called()
        self.assertIsNone(DeviceLease(self.root / "runtime").inspect())

    def test_legacy_preparation_retains_its_recorded_device_identity(self):
        prepared = self.service.prepare(program())
        path = self.service._directory("prepared", prepared["prepared_id"]) / "preparation.json"
        legacy = json.loads(path.read_text(encoding="utf-8"))
        legacy.pop("target")
        legacy["scope"] = "COM3/TEST-001_empty_block_no_acquisition"
        write_json(path, legacy)
        restored, _ = self.service._preparation(prepared["prepared_id"])
        self.assertEqual(restored["target"], {"port": "COM3", "expected_serial": "TEST-001"})
        settings_path = self.root / "configs/default.json"
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
        settings["serial"]["expected_serial"] = "OTHER-001"
        write_json(settings_path, settings)
        with self.assertRaisesRegex(ValueError, "instrument changed"):
            self.service.start(prepared["prepared_id"], "legacy-key", confirm=True)
        self.spawn.assert_not_called()

    def test_disabled_hardware_and_missing_confirm_cannot_spawn(self):
        prepared = self.service.prepare(program())
        with self.assertRaises(OperationDisabled):
            self.service.start(prepared["prepared_id"], "key")
        config = self.root / "configs/default.json"
        value = json.loads(config.read_text(encoding="utf-8"))
        value["hardware_enabled"] = False
        write_json(config, value)
        with self.assertRaises(OperationDisabled):
            self.service.start(prepared["prepared_id"], "key", confirm=True)
        self.spawn.assert_not_called()

    def test_idempotency_and_exclusive_lease_survive_new_service(self):
        started = self.start()
        other = FunctionalTrialService(self.root, process_factory=self.spawn)
        replay = other.start(started["prepared_id"], "offline-key", confirm=True)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["run_id"], started["run_id"])
        self.assertEqual(self.spawn.call_count, 1)
        another = other.prepare(program())
        with self.assertRaises(RuntimeError):
            other.start(another["prepared_id"], "different-key", confirm=True)
        self.assertIsNotNone(DeviceLease(self.root / "runtime").inspect())

    def test_prepare_fingerprint_change_prevents_launch(self):
        prepared = self.service.prepare(program())
        source = self.root / "integrations/dotnet_bridge/FunctionalTrialHost.cs"
        source.write_text("changed host source", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.service.start(prepared["prepared_id"], "key", confirm=True)
        self.spawn.assert_not_called()
        self.assertIsNone(DeviceLease(self.root / "runtime").inspect())

    def test_configuration_change_after_prepare_is_rejected(self):
        prepared = self.service.prepare(program())
        (self.shadow / "config/user.properties").write_text("is_single_mode=false\nnew_gain=300\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.service.start(prepared["prepared_id"], "key", confirm=True)
        self.spawn.assert_not_called()

    def test_only_declared_shadow_configuration_change_is_accepted_and_pinned(self):
        path = self.shadow / "config/user.properties"
        before = digest(path)
        path.write_text("is_single_mode=true\n", encoding="utf-8")
        info_path = self.root / "runtime/functional_plan/trial_shadow.json"
        info = json.loads(info_path.read_text(encoding="utf-8"))
        info["config_changes"] = [{"relative_path": "config/user.properties", "key": "is_single_mode",
                                   "value": "true", "before_sha256": before, "after_sha256": digest(path)}]
        write_json(info_path, info)
        prepared = self.service.prepare(program())
        self.assertEqual(len(prepared["deployment"]["verified_input_files"]), 2)
        self.assertEqual(len(prepared["deployment"]["verified_input_fingerprint"]), 64)
        info["config_changes"][0]["key"] = "arbitrary_gain"
        write_json(info_path, info)
        with self.assertRaises(ValueError):
            self.service.prepare(program())

    def test_spawn_failure_releases_lease_without_retry(self):
        self.spawn.side_effect = OSError("cannot spawn")
        with self.assertRaises(OSError):
            self.start()
        self.assertIsNone(DeviceLease(self.root / "runtime").inspect())
        self.assertEqual(self.service.jobs.list()[0]["state"], "worker_launch_rejected")

    def test_complete_and_disconnect_releases_only_worker_lease(self):
        started = self.start()
        final = self.service.execute_worker(started["run_id"], host_factory=self.fake_host())
        self.assertTrue(final["physical_completion_verified"])
        self.assertTrue(final["device_lease_released"])
        status = FunctionalTrialService(self.root).status(started["run_id"])
        self.assertEqual(status["job"]["state"], "completed")
        self.assertEqual(status["observation"]["latest_runtime_at"], "2026-10-16T08:00:00Z")
        self.assertTrue(status["instrument_start_confirmed"])
        self.assertIsNone(DeviceLease(self.root / "runtime").inspect())

    def test_unconfirmed_native_outcome_retains_lease_and_no_repeat_worker(self):
        started = self.start()
        final = self.service.execute_worker(started["run_id"], host_factory=self.fake_host(completed=False))
        self.assertTrue(final["needs_state_review"])
        self.assertFalse(final["device_lease_released"])
        with self.assertRaises(FileExistsError):
            self.service.execute_worker(started["run_id"], host_factory=Mock())
        self.assertIsNotNone(DeviceLease(self.root / "runtime").inspect())

    def test_host_exception_preserves_lease(self):
        started = self.start()
        with self.assertRaises(OSError):
            self.service.execute_worker(started["run_id"], host_factory=self.fake_host(raises=True))
        status = self.service.status(started["run_id"])
        self.assertTrue(status["invocation"]["needs_state_review"])
        self.assertIsNotNone(status["controller_lease"])

    def test_stop_before_host_launch_never_opens_host_and_releases(self):
        started = self.start()
        self.service.request_stop(started["run_id"], confirm=True)
        fake = Mock()
        with self.assertRaises(RuntimeError):
            self.service.execute_worker(started["run_id"], host_factory=fake)
        fake.assert_not_called()
        self.assertIsNone(DeviceLease(self.root / "runtime").inspect())

    def test_paths_and_escaped_shadow_manifest_are_rejected(self):
        for identity in ("../outside", "a" * 31, "a" * 32 + "/x"):
            with self.assertRaises(ValueError):
                self.service.status(identity)
        write_json(self.trial / "source_copy_manifest.json", {"files": [
            {"relative_path": "../../../../outside.exe", "sha256": "fake"}]})
        with self.assertRaises(ValueError):
            self.service.prepare(program())

    def test_real_mcp_tool_path_and_client_shutdown_keep_worker_lease(self):
        import asyncio
        from mcp import Client
        from pcr_mhs.mcp_server.server import create_server
        from pcr_mhs.mhs.node import InstrumentNode
        node = InstrumentNode(self.root)
        node._thermal = self.service

        async def invoke():
            async with Client(create_server(node), raise_exceptions=True) as client:
                prepared = await client.call_tool("prepare_thermal_run", {"program": program()})
                self.assertFalse(prepared.is_error)
                acquisition = await client.call_tool("prepare_thermal_run", {"program": program(acquisition=True)})
                self.assertFalse(acquisition.is_error)
                self.assertTrue(acquisition.structured_content['acquisition_requested'])
                started = await client.call_tool("start_thermal_run", {
                    "prepared_id": prepared.structured_content["prepared_id"],
                    "idempotency_key": "MCP-fixture-key", "confirm": True})
                self.assertFalse(started.is_error)
                run_id = started.structured_content["run_id"]
                status = await client.call_tool("get_thermal_run_status", {"run_id": run_id})
                self.assertFalse(status.structured_content["instrument_start_confirmed"])
                stop = await client.call_tool("request_thermal_run_stop", {"run_id": run_id, "confirm": True})
                self.assertFalse(stop.structured_content["instrument_stop_confirmed"])
            return run_id

        run_id = asyncio.run(invoke())
        self.assertEqual(self.spawn.call_count, 1)
        self.assertIsNotNone(DeviceLease(self.root / "runtime").inspect())
        self.assertTrue((self.service._directory("runs", run_id) / "stop.request").exists())

    def launcher(self):
        import importlib.util
        source = Path(__file__).resolve().parents[1] / 'scripts/thermal_run_checks.py'
        spec = importlib.util.spec_from_file_location('thermal_launcher_test', source)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def acquisition_fixture(self, cycles=40):
        from pcr_mhs.protocol.codec import encode_uint
        directory = self.root / 'runtime/acquisition_fixture'
        directory.mkdir(parents=True)
        journal, values = [], []
        for cycle in range(cycles):
            body = bytes([1, cycle + 1, 0]) + encode_uint(550, 2) + bytes(96 * 11 * 2) + bytes(2)
            journal.append({'event': 'packet_received', 'data': {'command': 'l', 'body_hex': body.hex()}})
            values.append({'stage_raw': 1, 'cycle_index': cycle, 'channel_raw': 0, 'raw_readings': [[0] * 11 for _ in range(96)]})
        (directory / 'trial.events.jsonl').write_text('\n'.join(json.dumps(row) for row in journal), encoding='utf-8')
        (directory / 'fluorescence.raw.jsonl').write_text('\n'.join(json.dumps(row) for row in values), encoding='utf-8')
        acquisition = {'requested': True, 'channels': [0], 'expected_cycle_count': 40,
                       'raw_packet_count': cycles, 'decoded_value_count': cycles * 96 * 11,
                       'observed_cycle_indices': list(range(cycles)), 'observed_channel_indices': [0],
                       'raw_values_file': 'fluorescence.raw.jsonl', 'wire_data_return_verified': True,
                       'acquisition_data_return_verified': True}
        native_records = [{'stage_index': 1, 'cycle_index': cycle, 'channel_index': 0,
                           'well_count': 96, 'intensities': [0.0] * 96, 'raw_intensities': [0.0] * 96}
                          for cycle in range(cycles)]
        native_path = directory / 'fluorescence.native.json'
        write_json(native_path, {'format_version': '1', 'data_source': 'native_processed_model',
                                 'units': 'native_processed_intensity_units_unknown',
                                 'records': native_records, 'run_flr_intensity_version': cycles})
        native = {'capture_succeeded': True, 'processed_data_return_verified': True,
                  'expected_cycle_count': 40, 'observed_cycle_indices': list(range(cycles)),
                  'observed_channel_indices': [0], 'record_count': cycles, 'value_count': cycles * 96,
                  'run_flr_intensity_version_start': 0, 'run_flr_intensity_version_end': cycles,
                  'output_file': 'fluorescence.native.json', 'output_file_sha256': digest(native_path), 'error': None}
        preparation = {'program_sha256': 'synthetic-program-sha256'}
        status = {'physical_completion_verified': True, 'controller_lease': None,
                  'invocation': {'report_dir': str(directory), 'device_lease_released': True,
                                 'trial_result': {'program': {'source_sha256': preparation['program_sha256']},
                                                  'acquisition': acquisition, 'native_processed_data': native}}}
        return preparation, status, directory

    def test_acquisition_zero_ADC_values_pass_with_independent_raw_evidence(self):
        preparation, status, directory = self.acquisition_fixture()
        result = self.launcher().assess_terminal_run(program(acquisition=True), preparation, status)
        self.assertTrue(result['thermal_control_passed'])
        self.assertTrue(result['acquisition_data_return_verified'])
        self.assertTrue(result['acquisition_full_coverage_verified'])
        self.assertTrue(result['native_processed_data_return_verified'])
        self.assertTrue(result['overall_test_passed'])
        self.assertEqual(result['acquisition_evidence']['independent_wire_audit']['decoded_value_count'], 40 * 96 * 11)

    def test_partial_fluorescence_preserves_successful_thermal_outcome(self):
        preparation, status, directory = self.acquisition_fixture(cycles=1)
        result = self.launcher().assess_terminal_run(program(acquisition=True), preparation, status)
        self.assertTrue(result['thermal_control_passed'])
        self.assertTrue(result['acquisition_data_return_verified'])
        self.assertFalse(result['acquisition_full_coverage_verified'])
        self.assertFalse(result['overall_test_passed'])
        self.assertTrue(result['safe_to_restore_configuration'])

    def test_claimed_acquisition_without_matching_raw_file_does_not_pass(self):
        preparation, status, directory = self.acquisition_fixture()
        (directory / 'fluorescence.raw.jsonl').write_text('{"raw_readings": [[0]]}', encoding='utf-8')
        result = self.launcher().assess_terminal_run(program(acquisition=True), preparation, status)
        self.assertTrue(result['thermal_control_passed'])
        self.assertFalse(result['acquisition_data_return_verified'])
        self.assertFalse(result['overall_test_passed'])

    def test_wire_pass_does_not_claim_native_model_processing_pass(self):
        preparation, status, directory = self.acquisition_fixture()
        status['invocation']['trial_result']['native_processed_data']['processed_data_return_verified'] = False
        status['invocation']['trial_result']['acquisition']['acquisition_data_return_verified'] = False
        result = self.launcher().assess_terminal_run(program(acquisition=True), preparation, status)
        self.assertTrue(result['thermal_control_passed'])
        self.assertTrue(result['acquisition_data_return_verified'])
        self.assertTrue(result['acquisition_full_coverage_verified'])
        self.assertFalse(result['native_processed_data_return_verified'])
        self.assertFalse(result['overall_test_passed'])

    def test_MCP_status_exposes_live_wire_and_native_progress_separately(self):
        started = self.start()
        directory = self.service._directory('runs', started['run_id'])
        events = [
            {'event': 'packet_received', 'data': {'command': 'l'}},
            {'event': 'packet_received', 'data': {'command': 'd'}},
            {'event': 'fluorescence_data_received', 'observed_at': '2026-10-16T09:00:00Z',
             'data': {'cycle_index': 0, 'channel_raw': 0, 'decoded_value_count': 1056}},
            {'event': 'fluorescence_native_progress', 'observed_at': '2026-10-16T09:00:01Z',
             'data': {'record_count': 1, 'value_count': 96, 'run_flr_intensity_version_end': 1,
                      'processed_data_return_verified': False}}]
        (directory / 'trial.events.jsonl').write_text('\n'.join(json.dumps(row) for row in events), encoding='utf-8')
        status = self.service.status(started['run_id'])
        self.assertEqual(status['observation']['raw_acquisition_packet_count'], 1)
        self.assertEqual(status['observation']['latest_native_processed']['value_count'], 96)
        self.assertEqual(status['native_processed_data']['run_flr_intensity_version_end'], 1)
        self.assertFalse(status['physical_completion_verified'])

    def test_native_snapshot_requires_matching_hash_finite_values_and_version_growth(self):
        preparation, status, directory = self.acquisition_fixture()
        summary = status['invocation']['trial_result']['native_processed_data']
        summary['run_flr_intensity_version_end'] = 0
        result = self.launcher().assess_terminal_run(program(acquisition=True), preparation, status)
        self.assertFalse(result['native_processed_data_return_verified'])
        summary['run_flr_intensity_version_end'] = 40
        summary['output_file_sha256'] = 'wrong-fingerprint'
        result = self.launcher().assess_terminal_run(program(acquisition=True), preparation, status)
        self.assertFalse(result['native_processed_data_return_verified'])
        native_path = directory / 'fluorescence.native.json'
        invalid = json.loads(native_path.read_text(encoding='utf-8'))
        invalid['records'][0]['intensities'][0] = float('nan')
        native_path.write_text(json.dumps(invalid), encoding='utf-8')
        summary['output_file_sha256'] = digest(native_path)
        result = self.launcher().assess_terminal_run(program(acquisition=True), preparation, status)
        self.assertFalse(result['native_processed_data_return_verified'])
        self.assertIn('finite', result['native_processed_data_evidence']['file_error'])

    def test_acquisition_path_escape_is_rejected_without_losing_thermal_result(self):
        preparation, status, directory = self.acquisition_fixture()
        status['invocation']['trial_result']['acquisition']['raw_values_file'] = '../outside.jsonl'
        result = self.launcher().assess_terminal_run(program(acquisition=True), preparation, status)
        self.assertTrue(result['thermal_control_passed'])
        self.assertFalse(result['acquisition_data_return_verified'])
        self.assertIsNotNone(result['acquisition_evidence']['file_error'])


if __name__ == "__main__":
    unittest.main()
