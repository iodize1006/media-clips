"""Tests for Seen marks (seen.py) and how they reach the spoiler rules.
Run: python3 tools/run_tests.py test_seen"""
import os
import tempfile
import unittest

from test_search_api import HAVE_HTTPX, setup_app

H = {"X-Media-Clips": "1"}


def ep(rk, show, season_key, s, e):
    return {"ratingKey": rk, "type": "episode", "grandparentRatingKey": show, "parentRatingKey": season_key,
            "parentIndex": s, "index": e}


class Marks(unittest.TestCase):
    def setUp(self):
        import seen as SN
        import settings as S
        self.SN, self.S = SN, S
        self.tmp = tempfile.TemporaryDirectory()
        self.old = S.DB_PATH
        S.DB_PATH = os.path.join(self.tmp.name, "m.db")
        SN._ready = False
        SN._cache.clear()

    def tearDown(self):
        self.S.DB_PATH = self.old
        self.SN._ready = False
        self.SN._cache.clear()
        self.tmp.cleanup()

    def test_levels(self):
        SN = self.SN
        a = ep("506", "500", "5003", 3, 6)
        self.assertIsNone(SN.marks("u").how(a))
        SN.set_mark("u", "506", "episode")
        self.assertEqual(SN.marks("u").how(a), "item")
        SN.set_mark("u", "506", "episode", on=False)
        SN.set_mark("u", "5003", "season")
        self.assertEqual(SN.marks("u").how(a), "season")
        self.assertIsNone(SN.marks("u").how(ep("511", "500", "5004", 4, 1)))
        SN.set_mark("u", "500", "show")
        self.assertEqual(SN.marks("u").how(ep("599", "500", "5009", 9, 1)), "show")   # added later too
        self.assertIsNone(SN.marks("other").how(a))                                     # per account

    def test_seen_through_here(self):
        SN = self.SN
        SN.set_mark("u", "500", "through", season=3, index=6)
        m = SN.marks("u")
        self.assertEqual(m.how(ep("501", "500", "5001", 1, 1)), "through")
        self.assertEqual(m.how(ep("506", "500", "5003", 3, 6)), "through")
        self.assertIsNone(m.how(ep("507", "500", "5003", 3, 7)))
        self.assertIsNone(m.how(ep("590", "500", "5000", 0, 1)))      # specials aren't "earlier"
        with self.assertRaises(SN.SeenError):
            SN.set_mark("u", "500", "through")

    def test_movie(self):
        self.SN.set_mark("u", "700", "movie")
        self.assertTrue(self.SN.covers("u", {"ratingKey": "700", "type": "movie"}))

    def test_bad_input(self):
        with self.assertRaises(self.SN.SeenError):
            self.SN.set_mark("u", "500", "decade")
        with self.assertRaises(self.SN.SeenError):
            self.SN.set_mark("u", "../x", "show")


@unittest.skipUnless(HAVE_HTTPX, "httpx not installed")
class API(unittest.TestCase):
    """Harbor Lights S3E09 (509) is unwatched: its dialogue is hidden until
    a Seen mark covers it."""

    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = setup_app(cls.tmp.name)
        import seen as SN
        import settings as S
        cls.SN, cls.S = SN, S
        cls.old = S.DB_PATH
        S.DB_PATH = os.path.join(cls.tmp.name, "seen.db")
        SN._ready = False
        SN._cache.clear()
        cls.app.app.dependency_overrides[cls.app.AC.account] = lambda: "1"
        cls.cl = TestClient(cls.app.app, base_url="https://testserver")

    @classmethod
    def tearDownClass(cls):
        cls.app.app.dependency_overrides.clear()
        cls.S.DB_PATH = cls.old
        cls.SN._ready = False
        cls.SN._cache.clear()
        cls.app.IW._worker.stop()
        cls.tmp.cleanup()

    def items(self, **params):
        params.setdefault("hide", "thumbs,titles,dialogue")
        d = self.cl.get("/api/search", params={"titles": False, **params}).json()
        out = []
        for e in d["dialogue"]["entries"]:
            out += e["items"] if e["type"] == "show" else [e["item"]]
        return {i["rating_key"]: i for i in out}

    def test_mark_reveals_and_unmark_hides(self):
        self.assertNotIn("509", self.items(q="lighthouse"))            # S3E09: unwatched, hidden
        r = self.cl.put("/api/seen", json={"rating_key": "509", "level": "episode", "show_key": "500"}, headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.app.PX._md_cache.clear()
        it = self.items(q="lighthouse")["509"]
        self.assertFalse(it["masked"])
        self.assertEqual(it["seen"], "item")
        self.assertEqual(it["lines"][0]["t"], "I knew someone was lighting the lighthouse.")
        self.cl.put("/api/seen", json={"rating_key": "509", "level": "episode", "on": False}, headers=H)
        self.app.PX._md_cache.clear()
        self.assertNotIn("509", self.items(q="lighthouse"))

    def test_seen_through_here_covers_earlier_episodes(self):
        self.cl.put("/api/seen", json={"rating_key": "500", "level": "through", "season": 3, "index": 9}, headers=H)
        self.app.PX._md_cache.clear()
        by = self.items(q="lighthouse")
        self.assertEqual(by["509"]["seen"], "through")
        r = self.cl.put("/api/seen", json={"rating_key": "500", "level": "through", "on": False,
                                           "show_key": "500"}, headers=H).json()
        self.assertEqual(r["seen"], {"show": False, "season": False, "through": None, "item": False})

    def test_watched_is_plex_not_marks(self):
        # 501 is watched in Plex; marking it doesn't change "watched", which drives the ⋯ menu.
        self.cl.put("/api/seen", json={"rating_key": "501", "level": "episode"}, headers=H)
        self.app.PX._md_cache.clear()
        it = self.items(q="lighthouse")["501"]
        self.assertTrue(it["watched"])
        self.assertEqual(it["season_key"], "5001")
        self.assertFalse(self.items(q="lighthouse", override=2)["509"]["watched"])
        self.cl.put("/api/seen", json={"rating_key": "501", "level": "episode", "on": False}, headers=H)

    def test_state_and_moving_point(self):
        q = {"show_key": "500", "season_key": "5003", "rating_key": "506"}
        self.assertEqual(self.cl.get("/api/seen/state", params=q).json(),
                         {"show": False, "season": False, "through": None, "item": False})
        self.cl.put("/api/seen", json={"rating_key": "500", "level": "through", "season": 2, "index": 4}, headers=H)
        r = self.cl.put("/api/seen", json={"rating_key": "500", "level": "through", "season": 3, "index": 6,
                                           "show_key": "500", "item_key": "506"}, headers=H).json()
        self.assertEqual(r["seen"]["through"], {"season": 3, "index": 6})        # moved, not added
        self.cl.put("/api/seen", json={"rating_key": "5003", "level": "season"}, headers=H)
        self.assertTrue(self.cl.get("/api/seen/state", params=q).json()["season"])
        self.assertEqual(self.cl.get("/api/seen/state", params={"show_key": "x"}).status_code, 422)
        marks = self.cl.get("/api/seen").json()["marks"]
        self.assertEqual({(m["level"], m["label"]) for m in marks},
                         {("through", "Seen up to S03E06"), ("season", "Season 3")})
        self.assertTrue(all(m["title"] == "Harbor Lights" for m in marks))
        for m in marks:
            self.cl.put("/api/seen", json={"rating_key": m["rating_key"], "level": m["level"], "on": False}, headers=H)
        self.assertEqual(self.cl.get("/api/seen").json()["marks"], [])

    def test_list_skips_other_libraries(self):
        import libaccess as LA
        from unittest import mock
        self.cl.put("/api/seen", json={"rating_key": "800", "level": "movie"}, headers=H)
        self.cl.put("/api/seen", json={"rating_key": "500", "level": "show"}, headers=H)
        with mock.patch.object(LA, "sections", return_value=frozenset({"2"})):     # shows only
            marks = self.cl.get("/api/seen").json()["marks"]
        self.assertEqual([(m["level"], m["title"]) for m in marks], [("show", "Harbor Lights")])
        self.cl.put("/api/seen", json={"rating_key": "800", "level": "movie", "on": False}, headers=H)
        self.cl.put("/api/seen", json={"rating_key": "500", "level": "show", "on": False}, headers=H)

    def test_bad_level(self):
        r = self.cl.put("/api/seen", json={"rating_key": "500", "level": "decade"}, headers=H)
        self.assertEqual(r.status_code, 400)


if __name__ == "__main__":
    unittest.main()
