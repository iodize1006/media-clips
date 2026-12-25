"""Stored raw tracks: written as xz; gzip copies are still read."""
import gzip
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import indexer as X

REC = {"src": "/m/a.mkv", "mtime_ns": 1, "tracks": {"3": "[Events]\nDialogue: 0,0:00:01.00,0:00:02.00,,hi"}}


class RawStore(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="raw-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        p = mock.patch.object(X, "RAW_DIR", self.dir)
        p.start()
        self.addCleanup(p.stop)
        X._mem_raw.clear()
        self.key = "ab" + "0" * 38

    def test_written_as_xz_and_read_back(self):
        X.save_raw(self.key, REC)
        path = os.path.join(self.dir, "ab", self.key + ".json.xz")
        with open(path, "rb") as f:
            self.assertEqual(f.read(6), b"\xfd7zXZ\x00")
        self.assertEqual(X.load_raw(self.key), REC)

    def test_old_gzip_copy_still_reads_then_is_replaced(self):
        old = os.path.join(self.dir, "ab", self.key + ".json.gz")
        os.makedirs(os.path.dirname(old))
        with gzip.open(old, "wt", encoding="utf-8") as f:
            json.dump(REC, f)
        self.assertEqual(X.load_raw(self.key), REC)
        X.save_raw(self.key, dict(REC, mtime_ns=2))
        self.assertFalse(os.path.exists(old))
        self.assertEqual(X.load_raw(self.key)["mtime_ns"], 2)

    def test_forget_removes_either(self):
        old = os.path.join(self.dir, "ab", self.key + ".json.gz")
        os.makedirs(os.path.dirname(old))
        with gzip.open(old, "wt", encoding="utf-8") as f:
            json.dump(REC, f)
        with mock.patch.object(X, "file_key", return_value=(self.key, 1)):
            self.assertTrue(X.forget_raw("/m/a.mkv"))
            self.assertIsNone(X.load_raw(self.key))
            self.assertFalse(X.forget_raw("/m/a.mkv"))

    def test_broken_file_reads_as_none(self):
        path = os.path.join(self.dir, "ab", self.key + ".json.xz")
        os.makedirs(os.path.dirname(path))
        with open(path, "wb") as f:
            f.write(b"\xfd7zXZ\x00garbage")
        with self.assertLogs("uvicorn.error", "WARNING"):
            self.assertIsNone(X.load_raw(self.key))


if __name__ == "__main__":
    unittest.main()
