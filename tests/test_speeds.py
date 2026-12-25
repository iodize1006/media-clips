"""Export speeds learnt from this server's exports (speeds.py)."""
import os
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest import mock

import settings as S
import speeds as V


def plan(length=30.0, enc="h264_qsv", hdr=False, image=False, height=720, fmt="mp4", sub=True):
    return NS(start=100.0, end=100.0 + length, encoder=enc, fmt=fmt, height=height, image_sub=image,
              sub={"id": 1} if sub else None, item=NS(hdr=hdr))


class Speeds(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        p = mock.patch.object(S, "DB_PATH", os.path.join(d, "t.db"))
        p.start()
        self.addCleanup(p.stop)

    def test_classes_match_the_page(self):
        self.assertEqual(V.klass(True, True, 2160), "hdr4k")
        self.assertEqual(V.klass(True, True, 1080), "image")
        self.assertEqual(V.klass(True, False, 720), "hdr")
        self.assertEqual(V.klass(False, False, 720), "sdr")

    def test_needs_three(self):
        V.record(plan(), 10)
        V.record(plan(), 10)
        self.assertEqual(V.learnt("h264_qsv"), {})
        V.record(plan(), 6)
        self.assertEqual(V.learnt("h264_qsv"), {"sdr": 3.0})     # median of 3, 3, 5

    def test_median_of_last_five(self):
        for secs in (30, 30, 30, 30, 30, 3, 3, 3):       # old slow runs drop out
            V.record(plan(), secs)
        self.assertEqual(V.learnt("h264_qsv"), {"sdr": 10.0})

    def test_per_encoder_and_class(self):
        for _ in range(3):
            V.record(plan(enc="libx264", hdr=True), 15)
            V.record(plan(image=True), 20)
        self.assertEqual(V.learnt("libx264"), {"hdr": 2.0})
        self.assertEqual(V.learnt("h264_qsv"), {"image": 1.5})
        self.assertEqual(V.learnt("h264_nvenc"), {})

    def test_image_only_when_burned(self):
        for _ in range(3):
            V.record(plan(image=True, sub=False), 10)
        self.assertEqual(V.learnt("h264_qsv"), {"sdr": 3.0})

    def test_skips_short_gif_and_bad(self):
        V.record(plan(length=5), 1)
        V.record(plan(fmt="gif"), 1)
        V.record(plan(), 0)
        with V._connect() as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM export_speeds").fetchone()[0], 0)

    def test_no_database(self):
        with mock.patch.object(S, "DB_PATH", "/nonexistent/dir/x.db"):
            V.record(plan(), 10)            # logs, doesn't raise
            self.assertEqual(V.learnt("h264_qsv"), {})


if __name__ == "__main__":
    unittest.main()
