"""Tests for libaccess.py (a friend only reaches the libraries shared with
them) and its use in search, library browse and clip-from-library.
Run: python3 tools/run_tests.py test_libaccess"""
import tempfile
import unittest
from unittest import mock

from test_search_api import HAVE_HTTPX, setup_app

import libaccess as LA
import watchstate as WS

FRIEND = "222"
MOVIES, SHOWS = frozenset({"1"}), frozenset({"2"})     # the fake server: 1 = movies, 2 = shows


class Sections(unittest.TestCase):
    def setUp(self):
        LA.forget()

    def test_admin_sees_everything(self):
        with mock.patch.object(LA.LM, "is_admin", return_value=True):
            self.assertIsNone(LA.sections("1"))
            self.assertTrue(LA.ok("1", {}))

    def test_from_the_friends_token(self):
        with mock.patch.object(WS, "token_for", return_value="tok"), \
                mock.patch.object(LA, "_fetch", return_value=frozenset({"2"})):
            self.assertEqual(LA.sections(FRIEND), frozenset({"2"}))
            self.assertTrue(LA.ok(FRIEND, {"librarySectionID": 2}))
            self.assertFalse(LA.ok(FRIEND, {"librarySectionID": 1}))
            self.assertFalse(LA.ok(FRIEND, {}))              # no section on the item: outside

    def test_fails_closed(self):
        with mock.patch.object(WS, "token_for", return_value=None):
            self.assertEqual(LA.sections(FRIEND), frozenset())     # not shared / a Home user
        LA.forget()
        with mock.patch.object(WS, "token_for", side_effect=OSError("plex.tv down")):
            self.assertEqual(LA.sections(FRIEND), frozenset())
            self.assertEqual(LA._cache[FRIEND][1], LA.FAIL_TTL)    # retried soon, not in 10 min

    def test_require_is_404(self):
        with mock.patch.object(LA, "sections", return_value=frozenset()):
            with self.assertRaises(LA.NotVisible) as e:
                LA.require(FRIEND, {"librarySectionID": 1})
        self.assertEqual(e.exception.status, 404)


@unittest.skipUnless(HAVE_HTTPX, "httpx not installed")
class InTheApp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = setup_app(cls.tmp.name)
        cls.app.app.dependency_overrides[cls.app.AC.account] = lambda: FRIEND
        cls.cl = TestClient(cls.app.app, base_url="https://testserver")

    @classmethod
    def tearDownClass(cls):
        cls.app.app.dependency_overrides.clear()
        cls.app.IW._worker.stop()
        cls.tmp.cleanup()

    def shared(self, secs):
        p = mock.patch.object(LA, "sections", return_value=secs)
        p.start()
        self.addCleanup(p.stop)

    def search(self, **params):
        params.setdefault("override", 2)            # spoilers aside: only library access here
        r = self.cl.get("/api/search", params=params)
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        items = []
        for e in (d["dialogue"] or {}).get("entries") or []:
            items += e["items"] if e["type"] == "show" else [e["item"]]
        return d, {i["rating_key"] for i in items}

    def test_dialogue_only_from_shared_libraries(self):
        self.shared(SHOWS)
        _, keys = self.search(q="lighthouse", titles=False)
        self.assertTrue(keys)
        self.assertFalse(keys & {"700", "800"})          # the movies
        self.shared(MOVIES)
        _, keys = self.search(q="lighthouse", titles=False)
        self.assertEqual(keys, {"700", "800"})

    def test_titles_only_from_shared(self):
        self.shared(SHOWS)
        d, _ = self.search(q="northbound", dialogue=False)
        self.assertEqual(d["titles"]["rows"], [])

    def test_title_in_query_only_from_shared(self):
        self.shared(SHOWS)
        d, _ = self.search(q="northbound lighthouse", titles=False)
        self.assertIsNone(d["dialogue"]["title"])          # no pill for a title not shared

    def test_nobody_sees_anything_without_libraries(self):
        self.shared(frozenset())
        d, keys = self.search(q="lighthouse")
        self.assertEqual(keys, set())
        self.assertEqual(d["titles"]["rows"], [])

    def test_opening_items_outside_is_404(self):
        self.shared(SHOWS)
        self.assertEqual(self.cl.get("/api/library/item/800").status_code, 404)
        self.assertEqual(self.cl.get("/api/search", params={"q": "lighthouse", "show": 500}).status_code, 200)
        self.shared(MOVIES)
        self.assertEqual(self.cl.get("/api/library/show/500").status_code, 404)
        self.assertEqual(self.cl.get("/api/search", params={"q": "lighthouse", "show": 500}).status_code, 404)

    def test_clip_from_library_outside_is_404(self):
        self.shared(SHOWS)
        r = self.cl.post("/api/clips", headers={"X-Media-Clips": "1"},
                         json={"library_key": 800, "start": 0, "end": 10, "height": 480, "vault": False, "confirmed": True})
        self.assertEqual(r.status_code, 404, r.text)


if __name__ == "__main__":
    unittest.main()
