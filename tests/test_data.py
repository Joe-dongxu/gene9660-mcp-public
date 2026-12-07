"""Offline parser safety and real supplied-container regression checks."""
import gzip
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from pcr_mhs.data import (ContainerError, ContainerLimits, NrbfError, NrbfLimits,
                          export_experiment, parse_nrbf, parse_nrbf_streams,
                          read_container, read_experiment, read_software_settings)
from pcr_mhs.data.containers import ContainerInfo
from pcr_mhs.data.experiment_reader import ExperimentDocument, ProjectionBudget, plain
from pcr_mhs.data.nrbf import NrbfDocument

SAMPLE_ROOT = (Path(__file__).resolve().parents[1] / ".vendor/Gene-9660")


def header(root=1):
    return b"\x00" + struct.pack("<iiii", root, -1, 1, 0)


def string(value):
    encoded = value.encode("utf-8")
    if len(encoded) >= 128:
        raise ValueError("Synthetic helper only handles short strings")
    return bytes([len(encoded)]) + encoded


def string_stream(value="sample"):
    return header() + b"\x06" + struct.pack("<i", 1) + string(value) + b"\x0b"


def synthetic_experiment_bytes():
    """Create a minimal, data-only FQD with the expected experiment members."""
    fields = ("Properties", "Program", "Plate")
    root = b"\x04" + struct.pack("<i", 1) + string("Synthetic.Experiment")
    root += struct.pack("<i", len(fields)) + b"".join(map(string, fields))
    root += b"\x02" * len(fields) + b"\x0a" * len(fields)
    return b"pcrfqd0001" + gzip.compress(header() + root + b"\x0b")


def repeated_array_experiment(array_length=250_000, record_count=1000):
    """A small graph that would expand enormously if each record reset limits."""
    def node(members):
        return {"kind": "class", "class": "Synthetic.DataOnly", "members": members}
    objects = {
        1: node({"RawData": {"$ref": 2}}),
        2: node({"Items.Count": record_count,
                 **{f"Items[{index}]": {"$ref": 3} for index in range(record_count)}}),
        3: node({"RawIntensities": {"$ref": 4}}),
        4: {"kind": "array", "shape": [array_length], "lower_bounds": [0],
            "binary_type": 0, "element_type": 6, "values": [0.0] * array_length},
    }
    info = ContainerInfo("synthetic-source.fqd", "synthetic-source.fqd", "experiment_or_template",
                         "pcrfqd0001", "0001", 0, 0, 0, "0" * 64, "1" * 64)
    return ExperimentDocument(info, NrbfDocument(1, objects, {}, 0), [])


class ProjectionAmplificationTests(unittest.TestCase):
    def test_entire_page_shares_budget_for_repeated_large_array(self):
        experiment = repeated_array_experiment()
        # One record is readable. A thousand aliases must not expand the same
        # 250,000-value array a thousand times in a single response.
        self.assertEqual(experiment.read("data", limit=1)["total"], 1000)
        with self.assertRaisesRegex(NrbfError, "shared projection node limit"):
            experiment.read("data", limit=1000)

    def test_json_and_csv_exports_share_budget_across_streamed_records(self):
        experiment = repeated_array_experiment(array_length=100, record_count=1000)
        with tempfile.TemporaryDirectory() as directory:
            for format in ("json", "csv"):
                output = Path(directory) / ("bounded." + format)
                with self.subTest(format=format), patch("pcr_mhs.data.exporters.EXPORT_MAX_PROJECTED_NODES", 350):
                    with self.assertRaisesRegex(NrbfError, "shared projection node limit"):
                        export_experiment(experiment, output, format, "data")
                self.assertFalse(output.exists())
                self.assertEqual(list(Path(directory).glob("*.tmp")), [])

    def test_exports_are_bounded_even_without_reference_expansion(self):
        experiment = repeated_array_experiment(array_length=10, record_count=10)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "graph.json"
            with patch("pcr_mhs.data.exporters.EXPORT_MAX_BYTES", 128):
                with self.assertRaisesRegex(NrbfError, "output byte limit"):
                    export_experiment(experiment, output, "json", "all")
            self.assertFalse(output.exists())
            self.assertEqual(list(Path(directory).glob("*.tmp")), [])

    def test_repeated_string_references_charge_expanded_text(self):
        experiment = repeated_array_experiment(array_length=2, record_count=1)
        document = experiment.document
        document.objects[5] = "123456"
        document.objects[4]["values"] = [{"$ref": 5}, {"$ref": 5}]
        with self.assertRaisesRegex(NrbfError, "projection text limit"):
            plain(document, {"$ref": 4}, budget=ProjectionBudget(max_text_chars=10))

    def test_result_collection_cycle_terminates(self):
        experiment = repeated_array_experiment(array_length=1, record_count=1)
        document = experiment.document
        document.root["members"]["Analysis"] = {"$ref": 6}
        document.objects[6] = {"kind": "class", "class": "Analysis", "members": {"Result": {"$ref": 7}}}
        document.objects[7] = {"kind": "class", "class": "Result", "members": {"Nested": {"$ref": 8}}}
        document.objects[8] = {"kind": "class", "class": "CyclicCollection", "members": {
            "Items.Count": 1, "Items[0]": {"$ref": 8}}}
        self.assertEqual(experiment.read("results", limit=10)["total"], 0)


class NrbfSafetyTests(unittest.TestCase):
    def test_string_only_data(self):
        d = parse_nrbf(string_stream("plain data"))
        self.assertEqual(d.root, "plain data")

    def test_truncation_and_trailing_input_rejected(self):
        for payload in [b"", string_stream()[:-1], string_stream() + b"garbage"]:
            with self.assertRaises(NrbfError):
                parse_nrbf(payload)

    def test_separate_metadata_streams_are_explicit(self):
        documents = parse_nrbf_streams(string_stream("model") + string_stream("metadata"))
        self.assertEqual([item.root for item in documents], ["model", "metadata"])

    def test_stream_count_is_bounded(self):
        with self.assertRaises(NrbfError):
            parse_nrbf_streams(string_stream() * 5)

    def test_huge_array_count_rejected_before_allocation(self):
        stream = header() + b"\x0f" + struct.pack("<iiB", 1, 2**31 - 1, 2) + b"\x0b"
        with self.assertRaises(NrbfError):
            parse_nrbf(stream)

    def test_negative_array_count_rejected(self):
        stream = header() + b"\x10" + struct.pack("<ii", 1, -1) + b"\x0b"
        with self.assertRaises(NrbfError):
            parse_nrbf(stream)

    def test_rectangular_shape_and_lower_bounds_retained(self):
        stream = (header() + b"\x07" + struct.pack("<iBi", 1, 5, 2) + struct.pack("<iiii", 2, 2, 3, 7)
                  + b"\x00\x08" + struct.pack("<iiii", 10, 11, 12, 13) + b"\x0b")
        array = parse_nrbf(stream).root
        self.assertEqual(array["shape"], [2, 2])
        self.assertEqual(array["lower_bounds"], [3, 7])
        self.assertEqual(array["values"], [10, 11, 12, 13])

    def test_oversized_null_run_rejected(self):
        stream = header() + b"\x10" + struct.pack("<ii", 1, 2) + b"\x0e" + struct.pack("<i", 1000) + b"\x0b"
        with self.assertRaises(NrbfError):
            parse_nrbf(stream)

    def test_dangling_reference_rejected(self):
        stream = header() + b"\x10" + struct.pack("<ii", 1, 1) + b"\x09" + struct.pack("<i", 999) + b"\x0b"
        with self.assertRaises(NrbfError):
            parse_nrbf(stream)

    def test_cyclic_references_stay_data(self):
        stream = header() + b"\x10" + struct.pack("<ii", 1, 1) + b"\x09" + struct.pack("<i", 1) + b"\x0b"
        d = parse_nrbf(stream)
        self.assertEqual(d.root["values"], [{"$ref": 1}])

    def test_byte_limit_enforced(self):
        with self.assertRaises(NrbfError):
            parse_nrbf(string_stream(), NrbfLimits(max_bytes=10))

    def test_unsupported_method_call_is_not_executed(self):
        with self.assertRaises(NrbfError):
            parse_nrbf(header() + b"\x15\x0b")


class ContainerSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "synthetic.fqd"

    def tearDown(self):
        self.temp.cleanup()

    def test_known_magic_and_fingerprint(self):
        self.path.write_bytes(b"pcrfqd0001" + gzip.compress(string_stream()))
        info, payload = read_container(self.path)
        self.assertEqual(payload, string_stream())
        self.assertEqual(info.magic, "pcrfqd0001")
        self.assertEqual(len(info.sha256), 64)

    def test_unknown_magic_not_accepted_from_extension(self):
        self.path.write_bytes(b"something" + gzip.compress(string_stream()))
        with self.assertRaises(ContainerError):
            read_container(self.path)

    def test_compression_bomb_is_bounded(self):
        self.path.write_bytes(b"pcrfqd0001" + gzip.compress(b"\x00" * 100_000))
        with self.assertRaises(ContainerError):
            read_container(self.path, ContainerLimits(max_payload_bytes=1024))

    def test_gzip_truncation_and_trailing_members_rejected(self):
        encoded = gzip.compress(string_stream())
        for tail in (encoded[:-4], encoded + encoded, encoded + b"junk"):
            self.path.write_bytes(b"pcrfqd0001" + tail)
            with self.assertRaises(ContainerError):
                read_container(self.path)


@unittest.skipUnless(SAMPLE_ROOT.is_dir(), "Original read-only samples are not present")
class RealSampleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sample = read_experiment(SAMPLE_ROOT / "experiment/20241017_182047.fqd")

    def test_reference_sample_shape(self):
        summary = self.sample.summary()
        self.assertEqual(summary["counts"]["wells"], 96)
        self.assertEqual(summary["counts"]["raw_records"], 60)
        self.assertEqual(summary["raw_array_shapes"], [{"shape": [8, 96], "record_count": 60}])
        self.assertFalse(summary["provenance"]["algorithm_equivalence_verified"])

    def test_raw_curve_exact_file_value_and_coordinates(self):
        result = self.sample.curves(channel_index=1, well_index=0, limit=1)
        curve = result["records"][0]
        self.assertEqual(len(curve["points"]), 60)
        self.assertEqual(curve["points"][0]["value"], 355.32)
        self.assertEqual(curve["points"][0]["cycle_index_stored"], 0)

    def test_stored_ct_is_not_recomputed(self):
        result = self.sample.read("results", 0, 1)
        self.assertEqual(result["analysis"], "stored_values_only")
        self.assertIn("Ct", result["records"][0]["stored"])
        self.assertEqual(result["records"][0]["stored"]["Ct"], 0.0)

    def test_every_supplied_experiment_and_template_parses(self):
        files = list((SAMPLE_ROOT / "experiment").glob("*.fqd"))
        files += list((SAMPLE_ROOT / "config/PCR/template").rglob("*.fqt"))
        self.assertEqual(len(files), 47)
        for path in files:
            with self.subTest(filename=path.name):
                experiment = read_experiment(path)
                self.assertEqual(experiment.summary()["counts"]["wells"], 96)
                experiment.read("results", 0, 1)

    def test_json_and_csv_exports_preserve_sources_and_reject_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            for kind in ("json", "csv"):
                path = Path(directory) / ("export." + kind)
                result = export_experiment(self.sample, path, kind, "results")
                self.assertEqual(result["source_sha256"], self.sample.info.sha256)
                self.assertGreater(result["size"], 100)
                with self.assertRaises(FileExistsError):
                    export_experiment(self.sample, path, kind, "results")
                if kind == "json":
                    exported = json.loads(path.read_text(encoding="utf-8"))
                    self.assertEqual(exported["records"][0]["stored"]["Ct"], 0.0)

    def test_settings_missing_gate_not_invented_or_sensitive_fields_returned(self):
        result = read_software_settings(SAMPLE_ROOT / "bin/default.conf", ["IsSingleDocument"])
        self.assertIsNone(result["properties"]["IsSingleDocument"])
        self.assertEqual(result["missing_keys"], ["IsSingleDocument"])
        safe = read_software_settings(SAMPLE_ROOT / "bin/default.conf")
        self.assertFalse(any("password" in key.lower() for key in safe["properties"]))

    def test_pagination_and_indices_checked(self):
        with self.assertRaises(ValueError):
            self.sample.read("data", limit=1001)
        with self.assertRaises(ValueError):
            self.sample.curves(channel_index=999, well_index=0)


if __name__ == "__main__":
    unittest.main()
