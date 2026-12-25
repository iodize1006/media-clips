"""Tests for the /api/admin/index routes (the background worker's controls)
against the fake Plex and small index of test_search_api. The worker
thread isn't started (no lifespan), so nothing is read.
Run: python3 tools/run_tests.py test_admin_index_api"""
import tempfile
import time
import unittest
from unittest import mock

from test_search_api import HAVE_HTTPX, setup_app

H = {"X-Media-Clips": "1"}


@unittest.skipUnless(HAVE_HTTPX, "httpx not installed")
class AdminIndexAPI(unittest.TestCase):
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

    def test_status_counts_and_library(self):
        d = self.cl.get("/api/admin/index").json()
        self.assertEqual(d["worker"]["scope"]["scope"], "off")
        self.assertEqual((d["counts"]["indexed"], d["counts"]["error"]), (6, 0))
        self.assertEqual(d["counts"]["stale"], 6)            # the fixture rows are rules v1
        self.assertEqual(d["library"], {"movies": 2, "episodes": 40})

    def test_everything_starts_without_an_estimate(self):
        # No estimate gate: a scope starts without one; estimates stay a Test run.
        with mock.patch.object(self.app.IW._worker, "_wake"):
            r = self.cl.put("/api/admin/index/scope", json={"scope": "all"}, headers=H)
            self.assertEqual(r.json()["worker"]["scope"]["label"], "Everything")
            r = self.cl.post("/api/admin/index/stop", headers=H)
        self.assertEqual(r.json()["worker"]["scope"]["scope"], "off")
        self.cl.post("/api/admin/index/estimate", json={"scope": "all"}, headers=H)
        for _ in range(100):
            est = self.cl.get("/api/admin/index").json()["worker"]["estimate"]
            if est["state"] != "running":
                break
            time.sleep(0.05)
        self.assertEqual(est["state"], "done", est)

    def test_index_next_queues_movie_or_show(self):
        # A title read first; an episode queues its show.
        md = {"500": {"ratingKey": "500", "type": "movie", "title": "The Quiet Harbour", "year": 1987},
              "41": {"ratingKey": "41", "type": "episode", "grandparentRatingKey": "40", "grandparentTitle": "Gull's Rest"},
              "9": {"ratingKey": "9", "type": "artist", "title": "A band"}}
        w = self.app.IW._worker
        with mock.patch.object(self.app.PX, "_md_list", lambda path: [md[path.rsplit("/", 1)[1]]]), \
                mock.patch.object(w, "_wake"):
            d = self.cl.post("/api/admin/index/next", json={"rating_key": "500"}, headers=H).json()
            self.cl.post("/api/admin/index/next", json={"rating_key": "41"}, headers=H)
            nxt = self.cl.get("/api/admin/index").json()["worker"]["next"]
            self.assertEqual(d["worker"]["next"][0], {"key": "500", "kind": "movie", "title": "The Quiet Harbour (1987)"})
            self.assertEqual([(x["key"], x["kind"], x["title"]) for x in nxt][1], ("40", "show", "Gull's Rest"))
            self.assertEqual(self.cl.post("/api/admin/index/next", json={"rating_key": "9"}, headers=H).status_code, 404)
            for k in ("500", "40"):
                self.cl.delete(f"/api/admin/index/next/{k}", headers=H)
            self.assertEqual(self.cl.get("/api/admin/index").json()["worker"]["next"], [])

    def test_index_next_check_offers_only_with_something_to_read(self):
        # Index next on a title with nothing left to read would say "first in
        # line" forever. The check says whether it would read.
        md = {"500": {"ratingKey": "500", "type": "movie", "title": "The Quiet Harbour", "year": 1987}}
        w = self.app.IW._worker
        todo = [{"path": "/x.mkv"}]
        with mock.patch.object(self.app.PX, "_md_list", lambda path: [md[path.rsplit("/", 1)[1]]]), \
                mock.patch.object(w, "_wake"), mock.patch.object(w.source, "entries", return_value=todo), \
                mock.patch("worker.plan", return_value=([], {})) as plan:
            self.assertEqual(self.cl.get("/api/admin/index/next/check?rating_key=500").json(),
                             {"offered": False, "queued": False})
            self.assertEqual(plan.call_args[0][0], todo)
            self.app.AIX._next_checks.clear()                  # the answer is kept 2 min per title
            plan.return_value = (todo, {})
            self.assertEqual(self.cl.get("/api/admin/index/next/check?rating_key=500").json(),
                             {"offered": True, "queued": False})
            self.cl.post("/api/admin/index/next", json={"rating_key": "500"}, headers=H)
            self.assertEqual(self.cl.get("/api/admin/index/next/check?rating_key=500").json(),
                             {"offered": True, "queued": True})
            self.cl.delete("/api/admin/index/next/500", headers=H)
        self.assertEqual(self.cl.get("/api/admin/index/next/check?rating_key=abc").status_code, 422)

    def test_bad_scopes_are_refused(self):
        for body in ({"scope": "show"}, {"scope": "folder", "key": "/etc"}, {"scope": "nope"}):
            self.assertEqual(self.cl.put("/api/admin/index/scope", json=body, headers=H).status_code, 400, body)

    def test_state_changes_need_the_header(self):
        # The cross-site header check.
        self.assertEqual(self.cl.post("/api/admin/index/stop").status_code, 403)
        self.assertEqual(self.cl.post("/api/admin/index/stop", headers={"X-Media-Clips": "1"}).status_code, 200)

    def test_gaps_are_titled_and_retried(self):
        import index_db as IX
        import ingest as I
        con = IX.open_index()
        con.execute("INSERT INTO files (path, language, mtime_ns, rating_key, state, ingest_version, note, done_at)"
                    " VALUES ('/m/509-old.mkv', 'eng', 1, '509', 'error', ?, 'couldn''t read', ?)", (I.INGEST_VERSION, time.time()))
        con.execute("INSERT INTO files (path, language, mtime_ns, rating_key, state, ingest_version, note, done_at)"
                    " VALUES ('/m/800-pgs.mkv', 'eng', 1, '800', 'no_text', ?, 'track 3: pgs', ?)", (I.INGEST_VERSION, time.time() - 5))
        con.close()
        # Rows from before schema 9 are named from the media server on the call (a few at a time).
        d = self.cl.get("/api/admin/index/gaps").json()
        self.assertEqual((d["total"], d["files"], d["labelling"]), (2, 2, 0))
        self.assertEqual([(r["type"], r["title"]) for r in d["rows"]],
                         [("show", "Harbor Lights"), ("item", "Northbound (2022)")])
        self.assertEqual((d["rows"][0]["reasons"], d["rows"][1]["reason"]), ({"error": 1}, "other"))
        eps = self.cl.get(f"/api/admin/index/gaps?show={d['rows'][0]['show_key']}").json()["rows"]
        self.assertEqual([(r["title"], r["state"]) for r in eps], [("S03E09 · The Keeper", "error")])
        self.assertEqual(self.cl.get("/api/admin/index/gaps?reason=error").json()["files"], 1)
        self.assertEqual(self.cl.get("/api/admin/index/gaps?q=northb").json()["rows"][0]["file"], "800-pgs.mkv")
        self.assertEqual(self.cl.get("/api/admin/index/gaps?reason=nope").status_code, 400)
        r = self.cl.post("/api/admin/index/retry", headers=H).json()
        self.assertEqual(r["counts"]["error"], 0)
        self.assertEqual(self.cl.get("/api/admin/index/gaps").json()["total"], 1)

    def test_show_picker(self):
        rows = self.cl.get("/api/admin/index/shows?q=harbor").json()["rows"]
        self.assertEqual([(r["rating_key"], r["title"]) for r in rows], [("500", "Harbor Lights")])


if __name__ == "__main__":
    unittest.main()
