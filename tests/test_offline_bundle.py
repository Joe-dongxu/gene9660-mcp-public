"""Distribution privacy and completeness checks with synthetic vendor inputs."""
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_offline_bundle as bundle


class OfflineBundleTests(unittest.TestCase):
    def test_saved_accounts_calibration_templates_and_history_are_excluded(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, target = root / "original", root / "recipient"
            inputs = {
                "bin/core.dll": b"synthetic core; never execute",
                "bin/default.conf": b"synthetic generic config",
                "bin/zh/resources.dll": b"synthetic resources",
                "bin/UserGuide.pdf": b"synthetic original manual",
                "bin/unins000.exe": b"synthetic uninstall record",
                "bin/open_file.txt": b"private cached path",
                "bin/Gene-9660.exe.log": b"private log",
                "config/user.cfg": b"private saved account",
                "config/PRIVATE-SERIAL/baseline.icp": b"private calibration",
                "config/PCR/template/private.fqt": b"private experiment template",
                "config/report/Absolute/private.xls": b"private report",
                "data/private.fqd": b"private data",
            }
            inputs.update({"config/" + name: b"generic=true\n" for name in bundle.CONFIG_FILES})
            for name, content in inputs.items():
                path = source / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
            originals = {name: hashlib.sha256(data).hexdigest() for name, data in inputs.items()}
            with patch.object(bundle, "EXPECTED_SHA256", {"core.dll": originals["bin/core.dll"]}):
                info = bundle.copy_vendor(source, target)
                self.assertFalse(info["binary_patches"])
                self.assertFalse(info["account_authentication_removed"])
                allowed = {"bin/core.dll", "bin/default.conf", "bin/zh/resources.dll", "bin/UserGuide.pdf"}
                allowed.update("config/" + name for name in bundle.CONFIG_FILES)
                self.assertEqual({p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()}, allowed)
                for name in allowed:
                    self.assertEqual(bundle.file_sha256(target / name), originals[name])
                for name in originals:
                    self.assertEqual(bundle.file_sha256(source / name), originals[name])
                (source / "bin/core.dll").write_bytes(b"changed version")
                with self.assertRaisesRegex(ValueError, "Unsupported vendor core"):
                    bundle.copy_vendor(source, root / "bad")

    def test_missing_offline_wheel_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            wheels = root / "wheels"
            wheels.mkdir()
            (wheels / "example-1.0-py3-none-any.whl").write_bytes(b"synthetic; never install")
            with patch.object(bundle, "requirements", return_value={("example", "1.0"), ("missing", "2.0")}):
                with self.assertRaisesRegex(ValueError, "Missing offline wheels"):
                    bundle.copy_wheels(wheels, root / "output")


if __name__ == "__main__":
    unittest.main()
