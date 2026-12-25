"""telemetry.py: error grouping, phone batches, usage summary, export detail.

A unittest TestCase, not pytest-style module functions: `python3 -m unittest`
runs none of those ("NO TESTS RAN"), and these include the privacy rule that
Usage off records nothing."""
import os
import shutil
import tempfile
import time
import unittest
from types import SimpleNamespace

import settings as S
import telemetry as T


class Telemetry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="telem-")
        cls.saved = (S.DB_PATH, os.environ.get("SETTINGS_DB"), S._vals)
        os.environ["SETTINGS_DB"] = S.DB_PATH = os.path.join(cls.tmp, "t.db")
        S._vals = None
        T._ready = False
        S.update({"usage_days": S.USAGE_KEEP_DAYS})   # Keep usage is off by default

    @classmethod
    def tearDownClass(cls):
        S.DB_PATH, env, S._vals = cls.saved
        if env is None:
            os.environ.pop("SETTINGS_DB", None)
        else:
            os.environ["SETTINGS_DB"] = env
        T._ready = False
        shutil.rmtree(cls.tmp, ignore_errors=True)


    def test_usage_off_by_default(self):
        assert S.SPECS["usage_days"]["default"] == 0


    def test_fingerprint_ignores_numbers_and_paths(self):
        a = T.fingerprint("export", "ffmpeg exited 1 on /data/media/A (2001)/a.mkv at 32.5")
        b = T.fingerprint("export", "ffmpeg exited 7 on /data/media/B/b.mkv at 10")
        assert a == b
        assert a != T.fingerprint("server", "ffmpeg exited 1 on /x/y.mkv at 1")


    def test_fingerprint_keeps_http_status_and_blanks_uuids(self):
        """401 and 500 are different problems; one bug with
        different job ids is one group."""
        f = T.fingerprint
        self.assertNotEqual(f("server", "Plex answered 401"), f("server", "Plex answered 500"))
        self.assertNotEqual(f("server", "HTTP 404 from Tautulli"), f("server", "HTTP 502 from Tautulli"))
        self.assertNotEqual(f("server", "status: 403"), f("server", "status: 429"))
        self.assertEqual(f("server", "Plex answered 401"), f("server", "Plex answered 401 "))
        self.assertEqual(f("server", "job abcdef12-3456-7890-abcd-ef1234567890 failed"),
                         f("server", "job 1a2b3c4d-5e6f-7a8b-9c0d-1e2f3a4b5c6d failed"))
        self.assertEqual(f("export", "ffmpeg exited 137"), f("export", "ffmpeg exited 1"))

    def test_errors_group_resolve_and_recur(self):
        T.error("export", "The encode ran out of memory on this file.", account="7", detail={"title": "Desert Crossing"})
        T.error("export", "The encode ran out of memory on this file.", account="8")
        g = [r for r in T.problems()["rows"] if r["message"].startswith("The encode")][0]
        assert g["count"] == 2 and set(g["accounts"]) == {"7", "8"}
        T.act(g["fingerprint"], "resolve")
        assert g["fingerprint"] not in [r["fingerprint"] for r in T.problems()["rows"]]
        T.error("export", "The encode ran out of memory on this file.", account="7")
        assert g["fingerprint"] in [r["fingerprint"] for r in T.problems()["rows"]]


    def test_ingest_trail_and_usage(self):
        now = time.time() * 1000
        got = T.ingest("42", {"session": "s1", "now": now, "events": [
            {"t": now - 9000, "screen": "history", "kind": "screen", "value": 5, "props": {"prev": None, "next": "clip"}},
            {"t": now - 8000, "screen": "clip", "kind": "screen", "value": 1.0, "props": {"prev": "history", "next": "history"}},
            {"t": now - 7000, "screen": "history", "kind": "rage", "target": "#exportBtn"},
            {"t": now - 6000, "screen": "history", "kind": "search", "value": 0, "props": {"dialogue": True}},
            {"kind": "not-a-kind"}],
            "errors": [{"t": now - 1000, "screen": "history", "message": "TypeError: x", "where": "index.html:12"}]})
        assert got == {"events": 4, "errors": 1}
        fp = T.fingerprint("client", "TypeError: x", "index.html:#")
        rep = T.problem(fp)[0]
        assert [s["kind"] for s in rep["trail"]] == ["screen", "screen", "rage", "search"]
        u = T.usage(1, "42")
        clip = [s for s in u["screens"] if s["screen"] == "clip"][0]
        assert clip["quick_exits"] == 1                       # back to where it came from within 3 s
        hist = [s for s in u["screens"] if s["screen"] == "history"][0]
        assert hist["quick_exits"] == 0 and hist["rage"] == 1   # moving on is not a back-out
        assert u["searches"] == {"total": 1, "empty": 1, "dialogue": 1, "titles": 0}


    def test_resize_observer_notice_not_recorded(self):
        # Chrome's harmless ResizeObserver notice stays out of /admin →
        # Problems; a real error still gets there.
        now = time.time() * 1000
        got = T.ingest("44", {"session": "s3", "now": now, "errors": [
            {"t": now, "screen": "clip", "message": "ResizeObserver loop completed with undelivered notifications."},
            {"t": now, "screen": "clip", "message": "ResizeObserver loop limit exceeded"},
            {"t": now, "screen": "clip", "message": "TypeError: y", "where": "clip.js:1"}]})
        assert got["errors"] == 1
        msgs = [r["message"] for r in T.problems()["rows"]]
        assert "TypeError: y" in msgs and not any(m.startswith("ResizeObserver") for m in msgs)


    def test_share_download_timing(self):
        now = time.time() * 1000
        T.ingest("43", {"session": "s2", "now": now, "events": [
            {"t": now - 5000, "screen": "done", "kind": "share_file", "target": "video", "value": 15.3,
             "props": {"first": 0.2, "bytes": 1572864}},
            {"t": now - 4000, "screen": "done", "kind": "share_file", "target": "gif", "value": 1.1,
             "props": {"first": 0.1, "bytes": 3879731}},
            {"t": now - 3000, "screen": "done", "kind": "share_file", "target": "video", "value": 2.0,
             "props": {"first": None, "failed": True}}]})
        sh = T.usage(1, "43")["share"]
        assert (sh["count"], sh["median_s"], sh["median_first_s"], sh["slow"]) == (3, 2.0, 0.2, 2)
        assert [x["s"] for x in sh["slowest"]] == [2.0, 15.3]      # newest first; a failure counts as slow
        assert sh["slowest"][1]["first_s"] == 0.2 and sh["slowest"][0]["failed"]


    def test_usage_off_records_no_events(self):
        S._vals = None
        S.update({"usage_days": 0})
        try:
            assert T.ingest("1", {"events": [{"kind": "tap", "target": "x"}]})["events"] == 0
        finally:
            S.update({"usage_days": S.USAGE_KEEP_DAYS})


    def test_export_detail_with_diag(self):
        item = SimpleNamespace(tag_title="Desert Crossing (1962)", src="/data/media/l.mkv", rating_key="5", size=(3840, 1744),
                               hdr=True, dovi=None)
        plan = SimpleNamespace(item=item, start=1974.0, end=1978.0, height=1080, encoder="h264_qsv", quality=20,
                               sub={"id": 1}, sub_desc="English (PGS)", sub_codec="pgs", image_sub=True,
                               a_desc="English AC3", attrib=None, dest="share")
        err = Exception("x")
        err.diag = {"exit_code": -9, "ffmpeg_log": "…"}
        d = T.export_detail(plan, err)
        assert d["source_size"] == "3840x1744" and d["image_subtitles"] is True and d["exit_code"] == -9
        assert T.export_detail(None)["plan_error"]


if __name__ == "__main__":
    unittest.main()
