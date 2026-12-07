"""Independent wire-layout assertions from retained CIL; no hardware I/O."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pcr_mhs.protocol.frames import Packet
from pcr_mhs.protocol.codec import ProtocolError
from pcr_mhs.protocol.recovered_run import (
    StepV5, VENDOR_DEFAULT_GAIN_SETTING, build_alarm, build_light_v5,
    build_read_pmt, build_stage_v5, parse_pmt_v5, validate_programming_reply,
)


class RecoveredStageTests(unittest.TestCase):
    def test_two_step_stage_independent_field_offsets(self):
        body = build_stage_v5(1, 3, [StepV5(95, 15, 4, False), StepV5(60, 60, 4, True)]).body
        self.assertEqual(len(body), 245)
        self.assertEqual(body[:8], bytes([1, 3, 2, 1, 9, 50, 6, 0]))
        self.assertEqual(body[8:44], bytes(36))
        self.assertEqual(body[44:64], bytes(20))
        self.assertEqual(body[64:84], bytes([40, 40]) + bytes(18))
        self.assertEqual(body[84:144], bytes([0, 0, 15, 0, 1, 0]) + bytes(54))
        self.assertEqual(body[144:224], bytes(80))
        self.assertEqual(body[224:244], bytes([0, 1]) + bytes(18))
        self.assertEqual(body[244], 0)

    def test_hms_boundary_and_decimal_target(self):
        body = build_stage_v5(0, 1, [StepV5(95.5, 3661, 0.5, False)], is_tube_mode=True).body
        self.assertEqual(body[4:6], bytes([9, 55]))
        self.assertEqual(body[64], 5)
        self.assertEqual(body[84:87], bytes([1, 1, 1]))
        self.assertEqual(body[-1], 1)

    def test_fail_closed_for_unsupported_or_lossy_parameters(self):
        ordinary = [StepV5(95, 15, 4, False)]
        for kwargs in ({"run_mode": 2}, {"is_fast_mode": True}, {"is_tube_mode": 1}):
            with self.assertRaises(ValueError):
                build_stage_v5(0, 1, ordinary, **kwargs)
        for value in (StepV5(float("nan"), 15, 4, False), StepV5(95.55, 15, 4, False),
                      StepV5(95, 0, 4, False), StepV5(95, 15, 0, False),
                      StepV5(95, 15, 4, 1)):
            with self.assertRaises(ValueError):
                build_stage_v5(0, 1, [value])
        with self.assertRaises(ValueError):
            build_stage_v5(0, 256, ordinary)
        with self.assertRaises(ValueError):
            build_stage_v5(0, 1, ordinary * 21)


class RecoveredLightTests(unittest.TestCase):
    def light(self, **overrides):
        arguments = dict(gains=list(range(8)), gain_type=2, sampling_channels=[1, 4, 5, 6],
                         scan_all=True, scan_lines=[], **VENDOR_DEFAULT_GAIN_SETTING)
        arguments.update(overrides)
        return build_light_v5(**arguments)

    def test_full_scan_overrides_stored_row_flags_like_vendor(self):
        packet = self.light()
        self.assertEqual(packet.command, ord("i"))
        self.assertEqual(packet.body, bytes(range(8)) + b"\x00" + b"\x5a" * 16
                         + bytes([9, 3, 0, 15, 15, 30, 46, 2]))

    def test_partial_row_and_channel_nibbles(self):
        body = self.light(gain_type=1, sampling_channels=[2, 5], scan_all=False, scan_lines=[0, 4, 7]).body
        self.assertEqual(body[8], 1)
        self.assertEqual(body[25:], bytes([2, 1, 1, 1, 9, 30, 46, 2]))

    def test_no_implicit_gain_source_and_strict_indices(self):
        for overrides in ({"gains": [0] * 7}, {"sampling_channels": [7]},
                          {"scan_lines": [8]}, {"gain_type": 0},
                          {"baseline_start_cycle_gain": True}):
            with self.assertRaises(ValueError):
                self.light(**overrides)
        with self.assertRaises(TypeError):
            build_light_v5(gains=[0] * 8, gain_type=2, sampling_channels=[1], scan_all=True, scan_lines=[])


class RecoveredPmtAndReplyTests(unittest.TestCase):
    def test_pmt_serials_precede_both_sensitivity_fields(self):
        self.assertEqual(build_read_pmt(), Packet(ord("y"), b"00"))
        body = b"PMT00001PMT00002" + bytes([1, 23, 45, 2, 67, 89])
        result = parse_pmt_v5(Packet(ord("y"), body))
        self.assertEqual(result["pmt"], [
            {"serial_number": "PMT00001", "sensitivity": 123.45},
            {"serial_number": "PMT00002", "sensitivity": 267.89}])
        self.assertFalse(result["calibration_applied"])
        with self.assertRaises(ProtocolError):
            parse_pmt_v5(Packet(ord("y"), body[:-1]))

    def test_ack_shape_does_not_claim_completion(self):
        result = validate_programming_reply(Packet(ord("f"), b"00"), ord("f"))
        self.assertIsNone(result["device_action_completed"])
        for packet in (Packet(ord("f"), b"0"), Packet(ord("r"), b"00")):
            with self.assertRaises(ProtocolError):
                validate_programming_reply(packet, ord("f"))
        self.assertEqual(build_alarm(enabled=False, seconds=1), Packet(ord("k"), b"\x00\x01"))
        for seconds in (0, 100, True):
            with self.assertRaises(ValueError):
                build_alarm(enabled=True, seconds=seconds)


if __name__ == "__main__":
    unittest.main()
