"""Keep in vault that fails or is cut off."""
import os
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault("SETTINGS_DB", os.path.join(tempfile.mkdtemp(), "s.db"))
import app as A           # noqa: E402
import clipper as c       # noqa: E402


class KeepFail(unittest.TestCase):
    def setUp(self):
        self.jobs = A.JB._jobs.jobs
        self.saved = dict(self.jobs)
        self.addCleanup(lambda: (self.jobs.clear(), self.jobs.update(self.saved)))

    def test_failed_keep_unlinks_the_temporary_clip(self):
        self.jobs["tmp1"] = {"kept": "keep1", "meta": {"dest": "share"}}
        self.jobs["keep1"] = {"meta": {"kept_from": "tmp1"}}
        with mock.patch.object(A.JB._jobs, "save"):
            A.JB._jobs._unkeep("keep1")
        self.assertIsNone(self.jobs["tmp1"]["kept"])

    def test_kept_gone_needs_the_vault_file(self):
        d = tempfile.mkdtemp()
        there = os.path.join(d, "a.mp4")
        open(there, "w").close()
        self.jobs["t1"] = {"meta": {"vault_target": there}}
        self.jobs["t2"] = {"meta": {"vault_target": os.path.join(d, "missing.mp4")}}
        self.assertEqual(A.ACL._kept_gone("t1"), "done")
        self.assertIsNone(A.ACL._kept_gone("t2"))

    def test_half_written_vault_clips_cleared_at_start(self):
        d = tempfile.mkdtemp()
        old, new = os.path.join(d, "old.mp4"), os.path.join(d, "new.mp4")
        for f in (old, new):
            open(f, "w").close()
        os.utime(old, (time.time() - 7200, time.time() - 7200))
        with mock.patch.object(c, "VAULT_STAGING", d):
            A.JB._clear_staging()
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(new))


if __name__ == "__main__":
    unittest.main()
