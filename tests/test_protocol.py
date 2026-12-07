"""Offline wire checks use synthetic bytes; no device or vendor code runs."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from pcr_mhs.protocol import (
    Command, FeatureUnknown, FrameDecoder, InstrumentFeature, Packet, ProtocolError,
    UnsupportedCommand, automatic_ack, build_request, command_catalog, decode_frame,
    decode_int, decode_string, decode_uint, encode_int, encode_packet, encode_string,
    encode_uint, fluorescence_body_size, parse_end, parse_fault, parse_fluorescence,
    parse_origin, parse_packet, parse_runtime, validate_reply,
)


def runtime_body(extra=b""):
    return (encode_uint(951) + encode_uint(952) + encode_uint(953) + encode_uint(105)
            + bytes([2, 3, 4, 1, 2, 3]) + encode_uint(960) + bytes([1, 40]) + extra)


def fluorescence_body(feature):
    samples = b"".join(encode_uint(well * 11 + sample)
                       for well in range(feature.well_count) for sample in range(11))
    return (bytes([1, 2, 3]) + encode_uint(601) + samples + bytes([7])
            + (bytes([9]) if feature.is_2014 else b"")
            + (encode_uint(612) if feature.continuous_collection else b""))


class NumberCodecTests(unittest.TestCase):
    def test_base100_is_not_binary_or_ascii(self):
        self.assertEqual(encode_uint(1234), b"\x0c\x22")
        self.assertEqual(decode_uint(b"\x0c\x22"), 1234)
        self.assertEqual(encode_uint(123456, 3), bytes([12, 34, 56]))
        self.assertEqual(encode_uint(12345678, 4), bytes([12, 34, 56, 78]))

    def test_lossless_vendor_first_byte_range_and_overflow(self):
        for width in (1, 2, 3, 4):
            maximum = 256 * 100 ** (width - 1) - 1
            self.assertEqual(decode_uint(encode_uint(maximum, width)), maximum)
            for bad in (-1, maximum + 1, True, 1.5):
                with self.subTest(width=width, value=bad):
                    with self.assertRaises(ValueError):
                        encode_uint(bad, width)

    def test_signed_fields_and_ascii_padding(self):
        self.assertEqual(encode_int(-1234), b"-\x0c\x22")
        self.assertEqual(decode_int(b"-\x0c\x22"), -1234)
        self.assertEqual(encode_int(-255, 1), b"-\xff")
        self.assertEqual(decode_int(b"+\xff"), 255)
        self.assertEqual(encode_string("AB", 4), b"AB\0\0")
        self.assertEqual(encode_string("ABCDE", 3), b"ABC")
        self.assertEqual(decode_string(b"AB\0CD"), "AB")
        with self.assertRaises(ProtocolError):
            decode_int(b"?\0\1")
        with self.assertRaises(UnicodeEncodeError):
            encode_string("中", 4)


class FrameTests(unittest.TestCase):
    def test_exact_handshake_frame_and_both_length_widths(self):
        packet = build_request(Command.CONNECT)
        self.assertEqual(encode_packet(packet), b"{|\x00\x04g017\x00\x51|}")
        for width in (2, 4):
            self.assertEqual(decode_frame(encode_packet(packet, width), width), packet)

    def test_split_at_every_position_and_multiple_frames(self):
        packets = [Packet(ord("g"), b"017"), Packet(ord("l"), b"{|\x00|}\xff"), Packet(ord("K"), b"")]
        raw = b"".join(encode_packet(packet) for packet in packets)
        for split in range(len(raw) + 1):
            decoder = FrameDecoder()
            self.assertEqual(decoder.feed(raw[:split]) + decoder.feed(raw[split:]), packets)
        decoder = FrameDecoder()
        decoded = []
        for value in raw:
            decoded.extend(decoder.feed(bytes([value])))
        self.assertEqual(decoded, packets)

    def test_corruption_noise_and_resynchronization(self):
        good = encode_packet(Packet(ord("s"), b"00"))
        bad_checksum = bytearray(good)
        bad_checksum[-4] ^= 1
        bad_footer = good[:-2] + b"??"
        decoder = FrameDecoder()
        self.assertEqual(decoder.feed(b"noise" + bytes(bad_checksum) + bad_footer + good), [Packet(ord("s"), b"00")])
        self.assertEqual(decoder.rejected_frames, 2)
        self.assertGreater(decoder.discarded_bytes, 0)

    def test_zero_oversize_and_noncanonical_lengths_rejected(self):
        good = encode_packet(Packet(ord("K")))
        decoder = FrameDecoder(max_body_size=10)
        invalid = b"{|\0\0" + b"{|\0\x0c" + b"{|\0\xff"
        self.assertEqual(decoder.feed(invalid + good), [Packet(ord("K"))])
        self.assertEqual(decoder.rejected_frames, 3)
        self.assertLessEqual(len(decoder.buffer), 1)

    def test_strict_single_frame_rejects_truncation_noise_and_duplicates(self):
        raw = encode_packet(Packet(ord("p"), b"00"))
        for bad in (raw[:-1], b"x" + raw, raw + b"x", raw * 2):
            with self.subTest(raw=bad):
                with self.assertRaises(ProtocolError):
                    decode_frame(bad)


class PayloadTests(unittest.TestCase):
    def test_all_44_constants_do_not_imply_44_implemented_operations(self):
        catalog = command_catalog()
        self.assertEqual(len(catalog), 44)
        self.assertEqual(len({entry["byte"] for entry in catalog}), 44)
        self.assertFalse(all(entry["request_payload_implemented"] for entry in catalog))
        with self.assertRaises(UnsupportedCommand):
            build_request(Command.SEND_RUN_STAGE)
        with self.assertRaises(UnsupportedCommand):
            build_request(Command.START_RUN_UPPER)

    def test_evidenced_requests_do_not_scale_cover_temperature(self):
        self.assertEqual(build_request(Command.OPEN_OR_CLOSE_COVER, is_open=True).body, b"\0")
        self.assertEqual(build_request(Command.OPEN_OR_CLOSE_COVER, is_open=False).body, b"\1")
        self.assertEqual(build_request(Command.PLUS_AND_MINUS_CYCLE, increase=True).body, b"\0\1")
        self.assertEqual(build_request(Command.GET_COVER_STATUS).body, b"")
        self.assertEqual(build_request(Command.SET_COVER_TEMP_OR_TUBE_VOLUME,
                                      cover_temperature=105, cover_enabled=True, tube_volume=25).body,
                         bytes([1, 5, 1, 0, 25]))
        with self.assertRaises(ValueError):
            build_request(Command.CONNECT, ignored=True)
        with self.assertRaises(ValueError):
            build_request(Command.OPEN_OR_CLOSE_COVER, is_open=1)

    def test_connect_fields_follow_recovered_vendor_branches(self):
        for body, version, channels, plate in ((b"\1\2", 1, None, None),
                                               (b"\1\2\3\0", 2, 3, "Pt96"),
                                               (b"\1\2\3\4", 2, 3, "Pt48"),
                                               (bytes.fromhex("0500000606"), 5, 6, "Pt96")):
            result = validate_reply(Packet(Command.CONNECT, body))
            self.assertEqual(result["raw_body_hex"], body.hex())
            self.assertEqual(result["instrument_version"], version)
            self.assertEqual(result["channel_count"], channels)
            self.assertEqual(result["plate_type"], plate)
            self.assertFalse(result["feature_mapping_verified"])
        with self.assertRaises(ProtocolError):
            validate_reply(Packet(Command.CONNECT, b"123"))
        with self.assertRaises(ProtocolError):
            validate_reply(Packet(Command.CONNECT, b"\1\2\3\4\5"))

    def test_serial_number_query_matches_recovered_prefix_and_lengths(self):
        self.assertEqual(build_request(Command.READ_SERIAL_NO).body, b"00")
        for body, expected in ((b"X123456", "123456"), (b"X123456789", "123456789")):
            self.assertEqual(validate_reply(Packet(Command.READ_SERIAL_NO, body))["serial_number"], expected)
        with self.assertRaises(ProtocolError):
            validate_reply(Packet(Command.READ_SERIAL_NO, b"123456"))

    def test_runtime_units_indices_and_feature_extensions(self):
        result = parse_runtime(runtime_body())
        self.assertEqual(result["middle_temperature_c"], 95.2)
        self.assertEqual(result["cover_temperature_c"], 105)
        self.assertEqual(result["run_cycle"], 3)
        self.assertEqual(result["step_remaining_seconds"], 3723)
        self.assertIsNone(result["temperature_4_c"])
        extra = encode_uint(501) + encode_uint(502) + encode_uint(503)
        self.assertIsNone(parse_runtime(runtime_body(extra))["temperature_4_c"])
        result = parse_runtime(runtime_body(extra), InstrumentFeature(three_step_temperature=True))
        self.assertEqual([result[f"temperature_{value}_c"] for value in (4, 5, 6)], [50.1, 50.2, 50.3])
        with self.assertRaises(ProtocolError):
            parse_runtime(runtime_body(), InstrumentFeature(three_step_temperature=True))
        with self.assertRaises(ProtocolError):
            parse_runtime(runtime_body(b"x"))

    def test_all_evidenced_fluorescence_sizes_and_readings(self):
        for wells, version, continuous, expected in (
            (96, False, False, 2118), (96, True, False, 2119), (96, True, True, 2121),
            (16, False, False, 358), (16, True, False, 359),
            (48, False, False, 1062), (48, True, False, 1063),
        ):
            with self.subTest(wells=wells, version=version, continuous=continuous):
                feature = InstrumentFeature(wells, version, continuous)
                body = fluorescence_body(feature)
                self.assertEqual(len(body), expected)
                self.assertEqual(fluorescence_body_size(feature), expected)
                result = parse_fluorescence(body, feature)
                self.assertEqual(result["raw_readings"][0], list(range(11)))
                self.assertEqual(result["raw_readings"][-1][-1], wells * 11 - 1)
                self.assertEqual(result["cycle"], 1)
                self.assertEqual(result["channel_temperature_c"], 61.2 if continuous else 60.1)
                self.assertEqual(result["coefficient_k_raw"], 9 if version else None)
                self.assertFalse(result["calibrated"])
                with self.assertRaises(ProtocolError):
                    parse_fluorescence(body[:-1], feature)

    def test_missing_or_unproven_feature_combinations_fail(self):
        for feature in (None, InstrumentFeature(well_count=96), InstrumentFeature(16, True, True),
                        InstrumentFeature(96, False, True)):
            with self.subTest(feature=feature):
                with self.assertRaises(FeatureUnknown):
                    parse_fluorescence(b"", feature)

    def test_fault_origin_end_and_ack(self):
        self.assertEqual(parse_fault(b"\x07"), {"fault_code_raw": 7, "fault_name": None, "fatal": None})
        origin = b"".join(encode_uint(index * 10101, 3) for index in range(16))
        self.assertEqual(parse_origin(origin)["positions"], [[(row * 2) * 10101, (row * 2 + 1) * 10101] for row in range(8)])
        self.assertTrue(parse_end(b"x0")["run_completed"])
        self.assertFalse(parse_end(b"x1")["run_completed"])
        for parser, value in ((parse_fault, b""), (parse_origin, b"\0" * 47), (parse_end, b"0")):
            with self.assertRaises(ProtocolError):
                parser(value)
        self.assertIsNone(automatic_ack(Packet(Command.RECEIVED_RUNTIME, runtime_body())))
        self.assertEqual(automatic_ack(Packet(Command.RECEIVED_FLUORESCENCE, b"\1\2\3")), Packet(ord("l"), b"\3"))
        self.assertEqual(automatic_ack(Packet(Command.RECEIVED_FALT, b"\x07")), Packet(ord("o"), b"\x07"))
        self.assertEqual(automatic_ack(Packet(Command.RECEIVED_ORIGIN, origin)), Packet(ord("v"), b"00"))
        self.assertEqual(automatic_ack(Packet(Command.RECEIVED_DRY_OR_RUN_END, b"x0")), Packet(ord("d"), b"00"))
        with self.assertRaises(ProtocolError):
            automatic_ack(Packet(ord("l"), b"x"))

    def test_read_runtime_formula_cover_and_offline_dispatch(self):
        self.assertEqual(validate_reply(Packet(Command.READ_RUN_TIME, bytes([1, 2, 3, 4])))["run_minutes"], 147064)
        self.assertIsNone(validate_reply(Packet(Command.GET_COVER_STATUS, b"\1"))["is_open"])
        result = parse_packet(Packet(Command.RECEIVED_RUNTIME, runtime_body()))
        self.assertEqual(result["kind"], "runtime")
        self.assertEqual(result["data"]["middle_temperature_c"], 95.2)


if __name__ == "__main__":
    unittest.main()
