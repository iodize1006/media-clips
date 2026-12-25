"""Tests for the cached show and movie list behind title search
(app._title_search, _title_cache). Skipped without httpx (importing app
needs FastAPI). Run: python3 tools/run_tests.py test_title_cache"""
import os
import tempfile
import time
import unittest
import urllib.parse

try:
    import httpx  # noqa: F401
    HAVE_HTTPX = True
except ImportError:
    HAVE_HTTPX = False

SHOWS = {10: "The Depot", 11: "Zuzu's Peculiar Voyage", 12: "Depotman Down", 13: "Breaking Tide",
         14: "Depot Street Stories"}
MOVIES = {20: "Depot Street", 21: "Undertow", 22: "Saltmarsh: Part Two"}
ORIGINAL = {11: "Zuzu no Ookina Fune"}


class FakePlex:
    def __init__(self):
        self.calls = []
        self.down = False

    def __call__(self, path, timeout=None):
        self.calls.append(path)
        if self.down:
            import clipper as c
            raise c.ClipError("Plex unreachable", status=502)
        u = urllib.parse.urlparse(path)
        mc = lambda **kw: {"MediaContainer": kw}
        if u.path == "/library/sections":
            return mc(Directory=[{"key": "1", "type": "movie"}, {"key": "2", "type": "show"},
                                 {"key": "3", "type": "artist"}])
        if u.path == "/library/sections/2/all":
            return mc(Metadata=[{"ratingKey": str(k), "title": t, "year": 2000, "childCount": 2,
                                 **({"originalTitle": ORIGINAL[k]} if k in ORIGINAL else {}),
                                 "Media": "dropped"} for k, t in SHOWS.items()])
        if u.path == "/library/sections/1/all":
            return mc(Metadata=[{"ratingKey": str(k), "title": t, "year": 2010} for k, t in MOVIES.items()])
        if u.path == "/hubs/search":
            q = urllib.parse.parse_qs(u.query)["query"][0].lower()
            return mc(Hub=[{"type": "movie", "Metadata": [
                {"ratingKey": str(k), "type": "movie", "title": t, "librarySectionID": 1}
                for k, t in MOVIES.items() if q in t.lower()]}])
        raise AssertionError(f"unexpected Plex call {path}")


@unittest.skipUnless(HAVE_HTTPX, "httpx not installed")
class TitleCache(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        os.environ.update(SETTINGS_DB=os.path.join(cls.tmp.name, "s.db"), OWNER_PLEX_ID="1")
        import app
        import as_owner
        as_owner.everyone_is_owner()
        cls.app = app

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.plex = FakePlex()
        self.app.PX._plex_json = self.plex
        self.app.PX._lib_titles[:] = [0, None]
        self.app.TT._titles_busy[0] = False

    def titles(self, q, kind=None, **kw):
        found = self.app.TT._title_search(q, **kw)
        return [e["title"] for e in (found[kind] if kind else found["show"] + found["movie"])]

    def test_ranking(self):
        # Whole title, then title start, then words anywhere; shorter first within a level.
        self.assertEqual(self.titles("depot", "show"), ["The Depot", "Depot Street Stories", "Depotman Down"])
        self.assertEqual(self.titles("depot", "movie"), ["Depot Street"])

    def test_leading_the_punctuation_partial_word(self):
        self.assertEqual(self.titles("the depot", "show")[0], "The Depot")
        self.assertEqual(self.titles("zuzus"), ["Zuzu's Peculiar Voyage"])
        self.assertEqual(self.titles("zuzu pec"), ["Zuzu's Peculiar Voyage"])
        self.assertEqual(self.titles("saltmarsh part"), ["Saltmarsh: Part Two"])
        self.assertEqual(self.titles("undert"), ["Undertow"])

    def test_original_title(self):
        self.assertEqual(self.titles("ookina"), ["Zuzu's Peculiar Voyage"])

    def test_typos_only_when_nothing_matches(self):
        self.assertEqual(self.titles("breakng tide"), ["Breaking Tide"])
        self.assertEqual(self.titles("where were you"), [])

    def test_every_word_must_match(self):
        self.assertEqual(self.titles("depot lighthouse"), [])

    def test_limit(self):
        self.assertEqual(len(self.titles("depot", "show", limit=2)), 2)

    def test_library_access(self):
        import libaccess as LA
        orig = LA.sections
        LA.sections = lambda acct: {"1"} if acct == "friend" else None
        try:
            self.assertEqual(self.titles("depot", acct="friend"), ["Depot Street"])
            self.assertEqual(len(self.titles("depot", acct="me")), 4)
        finally:
            LA.sections = orig

    def test_entries_trimmed(self):
        self.app.TT._title_search("x")
        e = next(e for e in self.app.PX._lib_titles[1] if e["ratingKey"] == "11")
        self.assertNotIn("Media", e)
        self.assertEqual((e["type"], e["librarySectionID"]), ("show", "2"))
        self.assertEqual(self.app.TT._library_titles()[0][1:], ("movie", "Depot Street", "1"))

    def test_one_fetch_then_no_plex_calls(self):
        self.app.TT._title_search("depot")
        n = len(self.plex.calls)
        for q in ("saltmarsh", "zuzu", "breakng", "the depot"):
            self.app.TT._title_search(q)
        self.assertEqual(len(self.plex.calls), n)

    def test_stale_list_served_while_refreshing(self):
        self.app.TT._title_search("depot")
        self.app.PX._lib_titles[0] = time.time() - 601
        SHOWS[15] = "Depot Hours"
        try:
            n = len(self.plex.calls)
            first = self.titles("depot hours")       # the stale list, at once
            self.assertEqual(first, [])
            for _ in range(100):                       # the background refresh lands
                if not self.app.TT._titles_busy[0]:
                    break
                time.sleep(0.01)
            self.assertGreater(len(self.plex.calls), n)
            self.assertEqual(self.titles("depot hours"), ["Depot Hours"])
        finally:
            del SHOWS[15]

    def test_failed_refresh_keeps_the_old_list(self):
        self.app.TT._title_search("depot")
        self.app.PX._lib_titles[0] = time.time() - 601
        self.plex.down = True
        self.app.TT._title_search("depot")
        for _ in range(100):
            if not self.app.TT._titles_busy[0]:
                break
            time.sleep(0.01)
        self.assertEqual(self.titles("undertow"), ["Undertow"])

    def test_plex_down_with_no_list(self):
        self.plex.down = True
        import clipper as c
        with self.assertRaises(c.ClipError):       # Plex's search can't answer either
            self.app.TT._title_search("undertow")


if __name__ == "__main__":
    unittest.main()
