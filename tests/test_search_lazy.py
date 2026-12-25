"""Search while typing. The media server's details are fetched only as far
as the page being drawn needs; the rest come from the cache or are fetched
in the background (counts then "partial"). A search overtaken by a newer
one from the same page stops.
Run: python3 tools/run_tests.py test_search_lazy"""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from test_search_api import HAVE_HTTPX, setup_app  # noqa: E402


def item(i):
    return {"rating_key": str(9000 + i), "kind": "movie", "title": f"Film {i}", "show_key": None,
            "tier": 0, "variants": None,
            "hits": [{"id": i, "start_ms": 1000, "end_ms": 2000, "text": "the line", "script": "translation",
                      "media_id": i, "tier": 0}]}


def meta(rk):
    return {"ratingKey": rk, "type": "movie", "title": f"Film {rk}", "year": 2000, "librarySectionID": "1"}


@unittest.skipUnless(HAVE_HTTPX, "httpx not installed")
class Lazy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = setup_app(cls.tmp.name)
        from web import dialogue as DL
        from web import plex as PX
        import spoilers as SP
        cls.DL, cls.PX, cls.SP = DL, PX, SP

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.PX._md_cache.clear()
        self.fetched = []

        def fetch(keys):
            if keys:
                self.fetched.append(list(keys))
            return {k: meta(k) for k in keys}
        p = mock.patch.object(self.PX, "_md_fetch", fetch)
        p.start()
        self.addCleanup(p.stop)
        self.later = []
        p = mock.patch.object(self.PX, "_md_refresh_later", lambda keys: self.later.extend(keys))
        p.start()
        self.addCleanup(p.stop)
        for name in ("_stop_at",):
            p = mock.patch.object(self.PX, name, lambda *a, **k: None)
            p.start()
            self.addCleanup(p.stop)

    def run_(self, n, offset=0, gone=None):
        prefs = self.SP.Prefs.from_query("", None)
        return self.DL._dialogue_results("1", [item(i) for i in range(n)], [], prefs, 0, set(), offset,
                                         True, {}, gone=gone)

    def test_only_the_first_page_is_fetched_cold(self):
        d = self.run_(250)
        fetched = sum(len(k) for k in self.fetched)
        self.assertEqual(fetched, 50)                       # one call: 31 entries needed (30 + one after)
        self.assertEqual(len(d["entries"]), 30)
        self.assertTrue(d["partial"])
        self.assertIsNotNone(d["next_offset"])
        self.assertEqual(len(self.later), 200)               # the rest fetched in the background

    def test_cached_details_all_counted(self):
        for i in range(250):
            k = str(9000 + i)
            self.PX._md_cache[k] = (__import__("time").time(), meta(k))
        d = self.run_(250)
        self.assertEqual(self.fetched, [])
        self.assertFalse(d["partial"])
        self.assertEqual(d["total"]["movies"], 250)

    def test_small_result_not_partial(self):
        d = self.run_(20)
        self.assertFalse(d["partial"])
        self.assertEqual(d["total"]["movies"], 20)
        self.assertIsNone(d["next_offset"])

    def test_second_page_fetches_on(self):
        d = self.run_(250, offset=30)
        self.assertEqual(len(d["entries"]), 30)
        self.assertEqual(sum(len(k) for k in self.fetched), 100)   # 61 needed: two calls

    def test_gone_items_dont_keep_it_partial(self):
        # Items deleted from the server since they were indexed.
        for i in range(100, 250):
            self.PX._md_gone[str(9000 + i)] = __import__("time").time()
        self.addCleanup(self.PX._md_gone.clear)
        for i in range(31, 100):
            k = str(9000 + i)
            self.PX._md_cache[k] = (__import__("time").time(), meta(k))
        d = self.run_(250)
        self.assertFalse(d["partial"])
        self.assertEqual(self.later, [])
        self.assertEqual(d["total"]["movies"], 100)

    def test_overtaken_search_stops(self):
        with self.assertRaises(self.DL.Abandoned):
            self.run_(250, gone=lambda: True)
        self.assertEqual(self.fetched, [])

    def test_newest_per_page(self):
        from web import api_search as AS
        g1 = AS._mark_newest("1", "pageA", 1)
        self.assertFalse(g1())
        g2 = AS._mark_newest("1", "pageA", 2)
        self.assertTrue(g1())
        self.assertFalse(g2())
        self.assertFalse(AS._mark_newest("1", "pageB", 1)())     # another page (or device) isn't affected
        self.assertFalse(AS._mark_newest("1", None, 0)())


if __name__ == "__main__":
    unittest.main()
