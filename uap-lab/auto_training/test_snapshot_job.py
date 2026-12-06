import fcntl
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import snapshot_job as job


class SnapshotJobTests(unittest.TestCase):
    def test_existing_worker_and_completed_result_are_reused(self):
        with tempfile.TemporaryDirectory() as temporary:
            lab = Path(temporary) / "lab"
            out = Path(temporary) / "exports"
            request = "1" * 32
            folder = job.job_dir(out, request)
            folder.mkdir(parents=True)
            with patch.object(job.subprocess, "Popen") as launch:
                with (folder / "worker.lock").open("a") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX)
                    self.assertEqual(job.check(lab, out, request)["phase"], "preparing")
                    launch.assert_not_called()
                fp = "b" * 64
                (out / fp).mkdir(parents=True)
                (out / fp / "reviews.json").write_text(json.dumps({"fingerprint":fp}))
                job.record_result(folder, lab, out, request, phase="complete", fingerprint=fp, examples=3)
                self.assertEqual(job.check(lab, out, request)["examples"], 3)
                launch.assert_not_called()
                with self.assertRaisesRegex(ValueError,"different inputs"):
                    job.check(lab / "other", out, request)

    def test_missing_result_spawns_detached_worker_with_lock(self):
        with tempfile.TemporaryDirectory() as temporary, patch.object(job.subprocess, "Popen") as launch:
            lab = Path(temporary)
            out = lab / "exports"
            self.assertEqual(job.check(lab, out, "1" * 32)["phase"], "preparing")
            self.assertTrue(launch.call_args.kwargs["start_new_session"])
            self.assertEqual(len(launch.call_args.kwargs["pass_fds"]), 1)
