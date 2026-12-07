"""Framework checks use synthetic structures, never a device program."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from pcr_mhs.config import load_settings
from pcr_mhs.mhs.node import InstrumentNode
from pcr_mhs.safety.policy import BackendUnavailable, OperationDisabled
from pcr_mhs.workflow.validation import validate_program_structure


def draft():
    return {"name": "structure-test-only", "well_count": 96, "stages": [
        {"repetitions": 1, "steps": [
            {"temperature_c": 0, "hold_seconds": 0, "acquire": False}
        ]}
    ]}


class FrameworkTests(unittest.TestCase):
    def setUp(self):
        self.node = InstrumentNode(ROOT)

    def test_supported_model_preserves_unobserved_device_state(self):
        device = self.node.describe()["device"]
        self.assertEqual(device["well_count"], 96)
        self.assertEqual(device["instrument_model"], "Gene-9660")
        self.assertIsNone(device["serial_number"])
        self.assertIsNone(device["limits"]["temperature_c"])
        self.assertFalse(device["hardware_verified"])

    def test_snapshot_does_not_invent_measurements(self):
        status = self.node.status()
        self.assertEqual(status["source"], "no_device")
        self.assertEqual(status["run_state"], "unknown")
        self.assertIsNone(status["block_temperature_c"])
        self.assertIsNone(status["cycle"])
        self.assertIsNone(status["observed_at"])

    def test_hardware_actions_require_explicit_runtime_configuration(self):
        self.assertFalse(self.node.settings["hardware_enabled"])
        self.assertFalse(self.node.settings["xml_launch_enabled"])
        for method, args in ((self.node.connect_instrument, ("COM999",)),
                             (self.node.start_run, ("prepared", "key")),
                             (self.node.stop_run, ("unknown-run",))):
            with self.assertRaises(OperationDisabled):
                method(*args)

    def test_unavailable_backend_actions_fail_explicitly(self):
        for method, args in ((self.node.driver.connect, ()), (self.node.driver.start_run, ({},)),
                             (self.node.driver.stop_run, ("synthetic-id",)),
                             (self.node.driver.get_run_data, ("synthetic-id",))):
            with self.assertRaises(BackendUnavailable):
                method(*args)

    def test_config_rejects_malformed_flags(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "runtime") as directory:
            root = Path(directory)
            (root / "configs").mkdir()
            settings = dict(load_settings(ROOT), hardware_enabled="true")
            (root / "configs/default.json").write_text(json.dumps(settings), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_settings(root)

    def test_valid_structure_is_never_execution_ready(self):
        result = validate_program_structure(draft())
        self.assertTrue(result["structure_valid"])
        self.assertFalse(result["execution_ready"])
        self.assertFalse(result["device_limits_checked"])

    def test_missing_fields_and_booleans_are_rejected(self):
        for program in ({}, None, {"name": "x", "well_count": True, "stages": []}):
            self.assertFalse(validate_program_structure(program)["structure_valid"])
        program = draft()
        program["stages"][0]["repetitions"] = True
        self.assertFalse(validate_program_structure(program)["structure_valid"])

    def test_unknown_fields_are_rejected_at_every_level(self):
        for path in ((), ("stages", 0), ("stages", 0, "steps", 0)):
            program = draft()
            target = program
            for key in path:
                target = target[key]
            target["unexpected"] = 1
            self.assertFalse(validate_program_structure(program)["structure_valid"])

    def test_nonfinite_or_unrepresentable_values_return_issues(self):
        for value in (float("nan"), float("inf"), 10 ** 400, True):
            program = draft()
            program["stages"][0]["steps"][0]["temperature_c"] = value
            self.assertFalse(validate_program_structure(program)["structure_valid"])

    def test_schema_and_validator_agree_on_json_examples(self):
        from jsonschema import Draft202012Validator
        schema = json.loads((ROOT / "schemas/program.schema.json").read_text(encoding="utf-8"))
        validator = Draft202012Validator(schema)
        good = draft()
        good["well_count"] = 96.0
        good["stages"][0]["repetitions"] = 1.0
        bad = dict(draft(), ignored_field="not-accepted")
        for program in (draft(), good, bad, {}, {"name": " "}):
            with self.subTest(program=program):
                self.assertEqual(validator.is_valid(program),
                                 validate_program_structure(program)["structure_valid"])

    def test_release_validation_metadata_matches_supported_model(self):
        validation = self.node.evidence()
        self.assertEqual(validation["supported_model"], "Gene-9660")
        self.assertEqual(validation["sources"], [])


if __name__ == "__main__":
    unittest.main()
