"""Persistent idempotency, drafts and path boundaries."""
import tempfile
import unittest
from pathlib import Path
from pcr_mhs.state.store import JobStore
from pcr_mhs.safety.paths import new_output, readable_path
from pcr_mhs.workflow.plans import save_draft


class StateTests(unittest.TestCase):
    def test_idempotency_survives_restart_and_blocks_different_preparation(self):
        with tempfile.TemporaryDirectory() as folder:
            first = JobStore(Path(folder))
            job, created = first.claim_launch("prep1", "key1")
            self.assertTrue(created)
            second = JobStore(Path(folder))
            replay, created = second.claim_launch("prep1", "key1")
            self.assertFalse(created)
            self.assertEqual(job["id"], replay["id"])
            with self.assertRaises(ValueError):
                second.claim_launch("prep2", "key1")
            with self.assertRaises(ValueError):
                second.claim_launch("prep1", "another-key")

    def test_records_keep_uncertain_launch_without_automatic_retry(self):
        with tempfile.TemporaryDirectory() as folder:
            store = JobStore(Path(folder))
            job, _ = store.claim_launch("prep", "key")
            store.update(job["id"], "launch_failed_or_uncertain", {"error": "test only"})
            replay, created = store.claim_launch("prep", "key")
            self.assertFalse(created)
            self.assertEqual(replay["state"], "launch_failed_or_uncertain")

    def test_output_rejects_traversal_and_existing_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ("../out.csv", "sub/out.csv", "sub\\out.csv"):
                with self.assertRaises(ValueError):
                    new_output(root, name)
            target = new_output(root, "new.csv")
            target.write_text("preserved")
            with self.assertRaises(ValueError):
                new_output(root, "new.csv")

    def test_input_rejects_files_outside_allowed_roots(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            allowed = root / "allowed"
            allowed.mkdir()
            outside = root / "outside.fqd"
            outside.write_bytes(b"")
            with self.assertRaises(ValueError):
                readable_path(outside, [allowed])

    def test_saved_draft_has_stable_program_fingerprint(self):
        with tempfile.TemporaryDirectory() as folder:
            program = {"name":"synthetic","well_count":96,"stages":[
                {"repetitions":1,"steps":[{"temperature_c":0,"hold_seconds":0,"acquire":False}]}]}
            a = save_draft(program, Path(folder))
            b = save_draft(program, Path(folder))
            self.assertEqual(a["sha256"], b["sha256"])
            self.assertNotEqual(a["draft_id"], b["draft_id"])
            self.assertFalse(a["execution_ready"])
