"""Tests for Report wrong dialogue: reports.py and its API routes.
Run: python3 tools/run_tests.py test_reports"""
import os
import re
import tempfile
import unittest
from unittest import mock

import index_db as IX
import indexer as X
import reports as RP
from test_search_api import HAVE_HTTPX, setup_app

H = {"X-Media-Clips": "1"}


class Store(unittest.TestCase):
    def setUp(self):
        self.con = IX.open_index(":memory:")

    def test_add_list_and_dedupe(self):
        a = RP.add(self.con, "506", "wrong_film", "222", path="/m/506.mkv", stream_id="3", title="Low Tide")
        b = RP.add(self.con, "506", "out_of_sync", "222", path="/m/506.mkv", stream_id="3", note="5 s late")
        self.assertEqual(a, b)                       # same person, same track: one row, updated
        c = RP.add(self.con, "506", "wrong_film", "333", path="/m/506.mkv", stream_id="3")
        self.assertNotEqual(a, c)
        rows = RP.rows(self.con)
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["reason"] for r in rows}, {"out_of_sync", "wrong_film"})
        self.assertEqual(RP.count_open(self.con), 2)

    def test_bad_reason(self):
        with self.assertRaises(RP.ReportError):
            RP.add(self.con, "1", "spoilers", "222")

    def test_open_cap(self):
        for i in range(RP.MAX_OPEN_PER_ACCOUNT):
            RP.add(self.con, str(i), "other", "222")
        with self.assertRaises(RP.ReportError):
            RP.add(self.con, "999", "other", "222")
        RP.add(self.con, "999", "other", "333")      # someone else isn't capped

    def test_skip_resolves_every_report_on_the_track(self):
        a = RP.add(self.con, "506", "wrong_film", "222", path="/m/506.mkv", stream_id="3")
        RP.add(self.con, "506", "garbled", "333", path="/m/506.mkv", stream_id="3")
        other = RP.add(self.con, "506", "garbled", "333", path="/m/506.mkv", stream_id="4")
        RP.resolve(self.con, a, "skip")
        self.assertEqual([r["id"] for r in RP.rows(self.con)], [other])
        self.assertEqual([(m["kind"], m["stream_id"]) for m in RP.marks(self.con)], [("skip", "3")])
        self.assertTrue(all(r["skipped"] for r in RP.rows(self.con, "done")))
        self.assertEqual(RP.unskip(self.con, "/m/506.mkv", "3"), 1)

    def test_a_skip_and_a_mark_belong_to_the_file_as_it_was(self):
        # A new rip at the same path starts clean; each can be undone.
        d = tempfile.mkdtemp()
        path = os.path.join(d, "Film.mkv")
        open(path, "wb").close()
        a = RP.add(self.con, "900", "wrong_film", "222", path=path, stream_id="5")
        RP.resolve(self.con, a, "skip")
        b = RP.add(self.con, "900", "is_commentary", "222", path=path, stream_id="6")
        RP.resolve(self.con, b, "mark_commentary")
        self.assertEqual(X.skipped_ids(self.con, path), {"5"})
        self.assertEqual(X.role_marks(self.con, path), {"6": "commentary"})
        self.assertEqual({m["kind"] for m in RP.marks(self.con) if m["path"] == path}, {"skip", "role"})
        st = os.stat(path)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))     # replaced by a new rip
        self.assertEqual(X.skipped_ids(self.con, path), set())
        self.assertEqual(X.role_marks(self.con, path), {})
        done = {r["id"]: r for r in RP.rows(self.con, "done")}
        self.assertFalse(done[a]["skipped"])                 # the report row agrees
        self.assertIsNone(done[b]["marked"])
        self.assertEqual(RP.unskip(self.con, path, "5"), 1)
        self.assertEqual(RP.unmark(self.con, path, "6"), 1)
        self.assertEqual([m for m in RP.marks(self.con) if m["path"] == path], [])

    def test_skip_needs_a_track(self):
        a = RP.add(self.con, "506", "other", "222")
        with self.assertRaises(RP.ReportError):
            RP.resolve(self.con, a, "skip")
        RP.resolve(self.con, a, "dismiss")
        self.assertEqual(RP.rows(self.con, "done")[0]["state"], "dismissed")

    def test_subtitle_request_once_per_person(self):
        a = RP.add(self.con, "800", "missing_subs", "222", path="/m/800.mkv", title="Northbound")
        self.assertEqual(RP.add(self.con, "800", "missing_subs", "222", path="/m/800.mkv"), a)
        self.assertTrue(RP.requested(self.con, "800", "222"))
        self.assertFalse(RP.requested(self.con, "800", "333"))
        self.assertEqual(RP.rows(self.con)[0]["reason_label"], "Subtitles requested")
        RP.resolve(self.con, a, "reread")
        self.assertFalse(RP.requested(self.con, "800", "222"))

    def test_frames_request_is_its_own_row(self):
        a = RP.add(self.con, "800", "missing_subs", "222", path="/m/800.mkv")
        f = RP.add(self.con, "800", "missing_frames", "222", path="/m/800.mkv")
        self.assertNotEqual(a, f)
        self.assertEqual(RP.add(self.con, "800", "missing_frames", "222"), f)     # a second tap: the same row
        self.assertEqual(RP.add(self.con, "800", "missing_subs", "222"), a)
        self.assertTrue(RP.requested(self.con, "800", "222"))
        self.assertTrue(RP.requested(self.con, "800", "222", "missing_frames"))
        self.assertFalse(RP.requested(self.con, "800", "333", "missing_frames"))
        with self.assertRaises(RP.ReportError):
            RP.resolve(self.con, f, "reread")                                    # nothing of ours to re-read
        RP.resolve(self.con, f, "dismiss")
        self.assertFalse(RP.requested(self.con, "800", "222", "missing_frames"))
        self.assertTrue(RP.requested(self.con, "800", "222"))

    def test_mark_dialogue_and_commentary(self):
        a = RP.add(self.con, "700", "not_commentary", "222", path="/m/700.mkv", stream_id="616682")
        RP.resolve(self.con, a, "mark_dialogue")
        done = RP.rows(self.con, "done")[0]
        self.assertEqual((done["state"], done["marked"]), ("marked", "dialogue"))
        import indexer as X
        self.assertEqual(X.role_marks(self.con, "/m/700.mkv"), {"616682": "dialogue"})
        b = RP.add(self.con, "700", "is_commentary", "222", path="/m/700.mkv", stream_id="616683")
        RP.resolve(self.con, b, "mark_commentary")
        self.assertEqual(X.role_marks(self.con, "/m/700.mkv"), {"616682": "dialogue", "616683": "commentary"})
        self.assertEqual(RP.unmark(self.con, "/m/700.mkv", "616682"), 1)
        c = RP.add(self.con, "700", "not_commentary", "222")
        with self.assertRaises(RP.ReportError):
            RP.resolve(self.con, c, "mark_dialogue")     # no track named

    def test_marked_is_a_report_state(self):
        self.con.execute("INSERT INTO reports (rating_key, reason, account, created_at, state) VALUES ('1', 'x', 'a', 1, 'marked')")


@unittest.skipUnless(HAVE_HTTPX, "httpx not installed")
class API(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = setup_app(cls.tmp.name)
        cls.cl = TestClient(cls.app.app, base_url="https://testserver")

    @classmethod
    def tearDownClass(cls):
        cls.app.IW._worker.stop()
        cls.tmp.cleanup()

    def test_report_then_skip(self):
        r = self.cl.post("/api/index/report", json={"rating_key": "506", "stream_id": "3", "reason": "wrong_film",
                                                    "note": "This is the wrong film.", "at_ms": 875000}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        d = self.cl.get("/api/admin/index/reports").json()
        self.assertGreaterEqual(d["open"], 1)
        row = next(x for x in d["rows"] if x["id"] == r.json()["id"])
        self.assertEqual(row["title"], "Harbor Lights S03E06 · Low Tide")
        self.assertEqual(row["file"], "506.mkv")
        self.assertEqual(row["reporter"], "admin")
        with mock.patch.object(self.app.IW._worker, "queue_reread") as q:
            d = self.cl.post(f"/api/admin/index/reports/{row['id']}", json={"action": "skip"}, headers=H).json()
            q.assert_called_once_with("/m/506.mkv", "506")
        self.assertNotIn(row["id"], [x["id"] for x in d["rows"]])
        con = IX.open_index()
        try:
            import indexer as X
            self.assertEqual(X.skipped_ids(con, "/m/506.mkv"), {"3"})
        finally:
            con.close()
        # Listed on /admin, and undone from there.
        m = self.cl.get("/api/admin/index/track-marks").json()["rows"]
        mine = [x for x in m if x["path"] == "/m/506.mkv" and x["stream_id"] == "3"]
        self.assertEqual([(x["kind"], x["label"], x["file"]) for x in mine], [("skip", "Lines are from something else", "506.mkv")])
        with mock.patch.object(self.app.IW._worker, "queue_reread") as q:
            r = self.cl.post("/api/admin/index/track-marks/undo", json={"kind": "skip", "path": "/m/506.mkv", "stream_id": "3"},
                             headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertFalse([x for x in r.json()["rows"] if x["path"] == "/m/506.mkv" and x["stream_id"] == "3"])
        r = self.cl.post("/api/admin/index/track-marks/undo", json={"kind": "skip", "path": "/m/506.mkv", "stream_id": "3"},
                         headers=H)
        self.assertEqual(r.status_code, 404)

    def test_bad_input(self):
        r = self.cl.post("/api/index/report", json={"rating_key": "506", "reason": "nope"}, headers=H)
        self.assertEqual(r.status_code, 400)
        r = self.cl.post("/api/index/report", json={"rating_key": "../etc", "reason": "other"}, headers=H)
        self.assertEqual(r.status_code, 422)

    def test_page_reasons_match_the_server(self):
        # The page's Report form lists its reasons itself (lines.js); each must be one the server takes.
        js = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static", "js", "clip", "lines.js")).read()
        page = set(re.findall(r'\["([a-z_]+)", "[^"]+"\]', js[js.index("const REPORT_REASONS"):js.index("function reportForm")]))
        page |= {"is_commentary", "not_commentary"}
        self.assertTrue(page <= set(RP.REASONS), page - set(RP.REASONS))
        self.assertIn("wrong_film", page)


if __name__ == "__main__":
    unittest.main()
