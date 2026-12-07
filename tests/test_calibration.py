"""Calibration files are evidence, never implicit permission to run."""
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from pcr_mhs.calibration import read_calibration, validate_calibration

SAMPLE_ROOT = (Path(__file__).resolve().parents[1] / ".vendor/Gene-9660")
CALIBRATION_ROOT = next((path for path in (SAMPLE_ROOT / "config").glob("*")
                         if path.is_dir() and all((path / name).is_file() for name in
                             ("baseline.icp", "crosstalk.icp", "gain_setting.ini"))), None)


class CalibrationValidationTests(unittest.TestCase):
    def test_match_does_not_establish_execution_readiness(self):
        result = validate_calibration({"metadata": {"SerialNo": "synthetic"},
                                       "stored_scalar_fields": {"WellCount": 96}}, "synthetic", 96)
        self.assertTrue(result["metadata_matches"])
        self.assertFalse(result["execution_ready"])

    def test_missing_or_mismatching_identity_blocks_match(self):
        for metadata in ({}, {"SerialNo": "other"}):
            result = validate_calibration({"metadata": metadata}, "synthetic")
            self.assertFalse(result["metadata_matches"])
            self.assertTrue(result["problems"])


@unittest.skipUnless(CALIBRATION_ROOT is not None, "Instrument calibration samples are not present")
class RealCalibrationTests(unittest.TestCase):
    def test_baseline_has_two_streams_and_stored_dimensions(self):
        profile = read_calibration(CALIBRATION_ROOT / "baseline.icp")
        self.assertEqual(profile["stream_count"], 2)
        self.assertEqual(profile["stored_scalar_fields"]["WellCount"], 96)
        self.assertEqual(profile["stored_scalar_fields"]["ChannelCount"], 6)
        self.assertEqual(profile["stored_scalar_fields"]["GainCount"], 10)
        self.assertEqual(profile["arrays"][0]["shape"], [96, 6, 10])
        self.assertIn("SaveTime", profile["metadata"])
        self.assertFalse(profile["compatibility_verified"])

    def test_crosstalk_and_dye_configuration_parse(self):
        for path in (CALIBRATION_ROOT / "crosstalk.icp", SAMPLE_ROOT / "config/dye.cfg"):
            with self.subTest(path=path.name):
                profile = read_calibration(path, include_data=True)
                self.assertEqual(profile["stream_count"], 2)
                self.assertEqual(len(profile["source"]["sha256"]), 64)
                self.assertIn("stored_data", profile)

    def test_legacy_sectionless_gain_settings(self):
        profile = read_calibration(CALIBRATION_ROOT / "gain_setting.ini", include_data=True)
        self.assertEqual(profile["stored_data"]["settings"]["MaxGainNum"], "10")
        self.assertTrue(profile["sectionless"])
        self.assertFalse(profile["write_supported"])


if __name__ == "__main__":
    unittest.main()
