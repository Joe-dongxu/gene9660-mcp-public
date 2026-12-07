"""Synthetic offline fixtures only; these tests never connect an instrument."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sys
import unittest

from pcr_mhs.protocol import encode_uint


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from analyze_functional_trial import analyze_fluorescence, analyze_native_fluorescence


def synthetic_events():
    """Encode 40 clearly synthetic 96-well, 11-reading ADC packets."""
    program = {"stages": [{"repetitions": 1, "steps": [{"temperature_c": 95, "hold_seconds": 60, "acquire": False}]},
                          {"repetitions": 40, "steps": [{"temperature_c": 95, "hold_seconds": 10, "acquire": False},
                                                         {"temperature_c": 55, "hold_seconds": 10, "acquire": True}]}]}
    start = datetime(2020, 1, 1, tzinfo=timezone.utc)
    events = [{"event": "fluorescence_configuration", "observed_at": start.isoformat(), "data": {
        "profile": {"well_count": 96, "is_2014": True, "continuous_collection": False},
        "expected_channels_raw": [0], "channel_labels": {"0": "SYNTHETIC_FAM"},
        "stage_index_mapping_verified": True,
        "stage_index_mapping": [{"stage_raw": 1, "program_stage_index": 1, "begin_step_index": 0}],
        "source": "synthetic_offline_fixture_not_hardware",
    }}, {"event": "run_invoking", "observed_at": start.isoformat(), "data": {"program": program}}]
    for cycle in range(40):
        body = bytes([1, cycle + 1, 0]) + encode_uint(550)
        body += b"".join(encode_uint(cycle * 11 + well + sample) for well in range(96) for sample in range(11))
        body += bytes([7 + int(cycle > 20), 2])
        events.append({"event": "packet_received", "observed_at": (start + timedelta(seconds=cycle + 1)).isoformat(),
                       "data": {"command": "l", "body_hex": body.hex()}})
    return events, program


class FluorescenceReportTests(unittest.TestCase):
    def test_synthetic_complete_raw_is_40_times_96_times_11_not_rfu(self):
        events, program = synthetic_events()
        summary, packets = analyze_fluorescence(events, program, True)
        self.assertTrue(summary["raw_acquisition_verified"])
        self.assertEqual(summary["covered_expected_point_count"], 40)
        self.assertEqual(summary["raw_adc_value_count"], 40 * 96 * 11)
        self.assertEqual(packets[0]["raw_readings"][0][0], 0)  # Real encoded zero is retained.
        self.assertEqual(summary["observed_gain_raw_values"], [7, 8])
        self.assertTrue(summary["gain_or_k_changes_observed"])
        self.assertFalse(summary["calibration_verified"])
        self.assertIsNone(summary["amplification_or_ct_result"])

    def test_missing_cycle_is_missing_not_filled(self):
        events, program = synthetic_events()
        del events[20]
        summary, packets = analyze_fluorescence(events, program, True)
        self.assertFalse(summary["raw_acquisition_verified"])
        self.assertEqual(len(packets), 39)
        self.assertEqual(summary["covered_expected_point_count"], 39)
        self.assertEqual(summary["raw_adc_value_count"], 39 * 96 * 11)

    def test_profile_is_never_inferred_from_2119_byte_packet(self):
        events, program = synthetic_events()
        del events[0]["data"]["profile"]
        summary, packets = analyze_fluorescence(events, program, True)
        self.assertEqual(summary["received_l_packet_count"], 40)
        self.assertFalse(summary["raw_acquisition_verified"])
        self.assertEqual(packets, [])

    def test_invalid_and_duplicate_packets_are_not_hidden(self):
        events, program = synthetic_events()
        events.append(copy.deepcopy(events[-1]))
        summary, packets = analyze_fluorescence(events, program, True)
        self.assertFalse(summary["raw_acquisition_verified"])
        self.assertEqual(len(packets), 41)
        self.assertEqual(summary["duplicate_points"][0]["packet_count"], 2)
        events[-1]["data"]["body_hex"] = "00"
        summary, packets = analyze_fluorescence(events, program, True)
        self.assertEqual(len(summary["decode_errors"]), 1)
        self.assertEqual(len(packets), 40)
        self.assertFalse(summary["raw_acquisition_verified"])

    def test_unknown_stage_mapping_cannot_pass(self):
        events, program = synthetic_events()
        del events[0]["data"]["stage_index_mapping_verified"]
        summary, _ = analyze_fluorescence(events, program, True)
        self.assertFalse(summary["raw_acquisition_verified"])

    def test_native_processed_data_has_independent_coverage_and_hash_checks(self):
        events, program = synthetic_events()
        raw, _ = analyze_fluorescence(events, program, True)
        document = {"data_source": "native_processed_model", "run_flr_intensity_version": 40, "records": [
            {"stage_index": 1, "cycle_index": cycle, "channel_index": 0, "well_count": 96,
             "intensities": [float(cycle + well) for well in range(96)],
             "raw_intensities": [float(cycle + well) for well in range(96)]} for cycle in range(40)]}
        digest = hashlib.sha256(json.dumps(document).encode()).hexdigest()
        host = {"capture_succeeded": True, "processed_data_return_verified": True,
                "run_flr_intensity_version_start": 0, "run_flr_intensity_version_end": 40,
                "output_file_sha256": digest, "record_count": 40, "value_count": 3840}
        native, rows = analyze_native_fluorescence(document, raw, host, digest, True)
        self.assertTrue(native["processed_data_return_verified"])
        self.assertEqual(len(rows), 40 * 96)
        self.assertFalse(native["is_wire_adc"])
        native, _ = analyze_native_fluorescence(document, raw, host, "0" * 64, True)
        self.assertFalse(native["processed_data_return_verified"])
        failed_host = dict(host, processed_data_return_verified=False)
        native, _ = analyze_native_fluorescence(document, raw, failed_host, digest, True)
        self.assertFalse(native["processed_data_return_verified"])
        document["records"].pop()
        native, _ = analyze_native_fluorescence(document, raw, host, digest, True)
        self.assertFalse(native["processed_data_return_verified"])
        native, _ = analyze_native_fluorescence(None, raw, {}, None, True)
        self.assertFalse(native["processed_data_return_verified"])


if __name__ == "__main__":
    unittest.main()
