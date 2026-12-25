"""Tests for /admin's Set up card: which rows are asked,
answering them, and rows an install has already dealt with.
Run: python3 tools/run_tests.py test_admin_setup"""
import sqlite3
import tempfile
import unittest
from unittest import mock

from test_search_api import HAVE_HTTPX, setup_app

H = {"X-Media-Clips": "1"}


@unittest.skipUnless(HAVE_HTTPX, "httpx not installed")
class AdminSetup(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        self.tmp = tempfile.TemporaryDirectory()
        self.app = setup_app(self.tmp.name)
        import settings as S
        self.S = S
        S._vals = None                       # a fresh settings database for each test
        self.cl = TestClient(self.app.app, base_url="https://testserver")
        w = self.app.IW._worker
        self.wake = mock.patch.object(w, "_wake")
        self.wake.start()
        w.set_scope("off")
        w.set_match(False)

    def tearDown(self):
        self.wake.stop()
        self.app.IW._worker.set_match(False)
        self.app.IW._worker.stop()
        self.tmp.cleanup()

    def setup_rows(self):
        return self.cl.get("/api/admin/index").json()["setup"]

    def meta(self, key):
        with sqlite3.connect(self.S.DB_PATH) as con:
            r = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r and r[0]

    def test_fresh_install_asks_all_three(self):
        self.assertEqual(self.setup_rows(), ["index", "match", "limits"])

    def test_turn_on_switches_the_index_on_and_the_row_goes(self):
        d = self.cl.put("/api/admin/setup", json={"row": "index", "answer": "on"}, headers=H).json()
        self.assertEqual(d["worker"]["scope"]["scope"], "all")
        self.assertEqual(d["setup"], ["match", "limits"])
        self.assertEqual(self.meta("setup_index"), "on")

    def test_leave_off_records_only(self):
        d = self.cl.put("/api/admin/setup", json={"row": "match", "answer": "off"}, headers=H).json()
        self.assertFalse(d["worker"]["match"].get("on"))
        self.assertEqual(d["setup"], ["index", "limits"])
        # Answered stays answered, even after the switch is used both ways.
        self.cl.put("/api/admin/index/match", json={"on": True}, headers=H)
        self.cl.put("/api/admin/index/match", json={"on": False}, headers=H)
        self.assertEqual(self.setup_rows(), ["index", "limits"])
        self.assertEqual(self.meta("setup_match"), "off")

    def test_match_on_switches_it_on(self):
        with mock.patch.object(self.app.IW._worker, "set_match") as sm:
            self.cl.put("/api/admin/setup", json={"row": "match", "answer": "on"}, headers=H)
        sm.assert_called_once_with(True)

    def test_limits_keep_and_change(self):
        self.cl.put("/api/admin/setup", json={"row": "limits", "answer": "change"}, headers=H)
        self.assertEqual(self.setup_rows(), ["index", "match"])
        self.assertEqual(self.meta("setup_limits"), "change")

    def test_wrong_answer_for_the_row_is_refused(self):
        r = self.cl.put("/api/admin/setup", json={"row": "limits", "answer": "on"}, headers=H)
        self.assertEqual(r.status_code, 400)
        r = self.cl.put("/api/admin/setup", json={"row": "vault", "answer": "on"}, headers=H)
        self.assertEqual(r.status_code, 422)
        self.assertEqual(self.setup_rows(), ["index", "match", "limits"])

    def test_already_dealt_with_counts_as_answered(self):
        # An install that switched the index on, turned matching on or changed
        # a default limit never gets asked about it.
        self.cl.put("/api/admin/index/scope", json={"scope": "all"}, headers=H)
        self.assertEqual(self.setup_rows(), ["match", "limits"])
        self.assertEqual(self.meta("setup_index"), "already")
        self.cl.post("/api/admin/index/stop", headers=H)
        self.assertEqual(self.setup_rows(), ["match", "limits"])     # switched off again: still answered
        self.S.update({"default_max_clip_seconds": 120})
        self.assertEqual(self.setup_rows(), ["match"])

    def test_a_show_read_doesnt_answer_the_index_row(self):
        self.app.IW._worker.set_scope("show", "40", "Gull's Rest")
        self.assertIn("index", self.setup_rows())

    def test_no_settings_database_means_no_card(self):
        with mock.patch.object(self.S, "meta_get", side_effect=sqlite3.OperationalError("unable to open database file")):
            self.assertIsNone(self.setup_rows())


if __name__ == "__main__":
    unittest.main()
