"""Edge cases in search and the app's caches: masked results, long queries,
season and episode 0, cache ceilings, failed frame lookups. Uses
test_search_api's fake Plex and small index. Skipped without httpx.
Run: python3 tools/run_tests.py test_search_edges"""
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

from test_search_api import HAVE_HTTPX, setup_app
from servers import config as CFG  # noqa: E402


class PreparedTitles(unittest.TestCase):
    def test_each_call_gets_its_own_list(self):
        """Two searches at once never get each other's title list."""
        import search as SR
        a = [(str(i), "movie", f"Alpha Title {i}") for i in range(30)]
        b = [(str(i), "show", f"Bravo Title {i}") for i in range(30)]
        wrong = [0, 0]
        old = sys.getswitchinterval()
        sys.setswitchinterval(1e-6)
        try:
            def run(n, titles, want):
                for _ in range(1500):
                    if SR._prepared(list(titles))[0][2] != want:
                        wrong[n] += 1
            ts = [threading.Thread(target=run, args=(0, a, a[0][2])),
                  threading.Thread(target=run, args=(1, b, b[0][2]))]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
        finally:
            sys.setswitchinterval(old)
        self.assertEqual(wrong, [0, 0])

    def test_rows(self):
        import search as SR
        rows = SR._prepared([("1", "movie", "The Grey Lantern"), ("2", "movie", "!!")])
        self.assertEqual(rows, [("1", "movie", "The Grey Lantern", "grey lantern", ["grey", "lantern"])])


@unittest.skipUnless(HAVE_HTTPX, "httpx not installed")
class SearchEdgeCases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = setup_app(cls.tmp.name)
        cls.app.app.dependency_overrides[cls.app.AC.account] = lambda: "1"
        cls.cl = TestClient(cls.app.app, base_url="https://testserver")

    @classmethod
    def tearDownClass(cls):
        cls.app.app.dependency_overrides.clear()
        cls.tmp.cleanup()

    def get(self, **params):
        params.setdefault("hide", "thumbs,titles,dialogue")
        r = self.cl.get("/api/search", params=params)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def items(self, d):
        out = []
        for e in d["dialogue"]["entries"]:
            out += e["items"] if e["type"] == "show" else [e["item"]]
        return out

    def test_masked_episode_thumbnail_is_always_blurred(self):
        """A masked result's thumbnail is blurred even when asked
        for without blur=1; revealed, it's plain again."""
        A = self.app
        A.LB._hidden_art.clear()
        by = {i["rating_key"]: i for i in self.items(self.get(q="lighthouse", titles=False, override=1))}
        self.assertTrue(by["509"]["masked"])
        self.assertIn("509", A.LB._hidden_art.get("1", ()))
        self.assertNotIn("501", A.LB._hidden_art.get("1", ()))      # watched: plain

        class Resp:
            headers = {"Content-Type": "image/jpeg"}
            def read(self): return b"REAL"
            def __enter__(self): return self
            def __exit__(self, *a): return False
        with mock.patch.object(CFG, "PLEX_URL", "http://plex"), \
                mock.patch.object(A.CM.urllib.request, "urlopen", lambda *a, **k: Resp()), \
                mock.patch.object(A.ALB, "_blurred", lambda body: b"BLURRED"):
            r = self.cl.get("/api/poster/509", params={"w": 192, "wide": 1})
            self.assertEqual(r.content, b"BLURRED")
            self.assertEqual(r.headers["cache-control"], "no-store")
            self.get(q="lighthouse", titles=False, override=1, reveal="509")
            self.assertNotIn("509", A.LB._hidden_art.get("1", ()))
            self.assertEqual(self.cl.get("/api/poster/509", params={"w": 192, "wide": 1}).content, b"REAL")
        A.LB._hidden_art.clear()

    def test_an_item_with_no_picture_gets_an_empty_one(self):
        """A removed title's row in History: a plain box, not the browser's
        broken-image icon. Plex being away is still an error."""
        import io
        import urllib.error
        from PIL import Image
        A = self.app

        def plex(code):
            def urlopen(req, timeout=None):
                raise urllib.error.HTTPError(req.full_url, code, "", {}, io.BytesIO(b""))
            return mock.patch.object(A.CM.urllib.request, "urlopen", urlopen)
        with mock.patch.object(CFG, "PLEX_URL", "http://plex"), mock.patch.object(A.ALB.AC, "may_see", return_value=True):
            with plex(404):
                r = self.cl.get("/api/poster/509")
            self.assertEqual((r.status_code, r.headers["content-type"]), (200, "image/gif"))
            im = Image.open(io.BytesIO(r.content)).convert("RGBA")
            self.assertEqual((im.size, im.getpixel((0, 0))[3]), ((1, 1), 0))
            with plex(503):
                self.assertEqual(self.cl.get("/api/poster/509").status_code, 502)

    def test_masked_close_match_sends_no_words(self):
        """A masked close-phrase line keeps its tag but not its own words."""
        q = "i knew someone was lighting the lighthoose"
        by = {i["rating_key"]: i for i in self.items(self.get(q=q, titles=False, override=1))}
        line = by["509"]["lines"][0]
        self.assertTrue(line["masked"])
        self.assertTrue(line["close"])
        self.assertNotIn("m", line)
        self.assertNotIn("t", line)
        # Revealed: the text and its words to highlight.
        by = {i["rating_key"]: i for i in self.items(self.get(q=q, titles=False, override=1, reveal="509"))}
        line = by["509"]["lines"][0]
        self.assertEqual(line["t"], "I knew someone was lighting the lighthouse.")
        self.assertIn("m", line)

    def test_long_pasted_line_is_searched_by_its_start(self):
        """Over 200 characters, the first 200 are searched (not a 422)."""
        q = "Since the lighthouse came back on. " + "x" * 230
        d = self.get(q=q, titles=False, hide="")
        self.assertEqual(len(d["q"]), 200)
        self.assertIn("506", {i["rating_key"] for i in self.items(d)})

    def test_specials_season_and_episode_zero(self):
        """Season 0 (Specials) and episode 0 are numbers like any other."""
        A = self.app
        seasons = [{"ratingKey": "5001", "type": "season", "index": 1, "leafCount": 10},
                   {"ratingKey": "5000", "type": "season", "index": 0, "leafCount": 2}]
        special = {"ratingKey": "590", "type": "episode", "title": "Making Of", "index": 0, "parentIndex": 0,
                   "grandparentTitle": "Harbor Lights", "grandparentRatingKey": "500", "librarySectionID": 2,
                   "duration": 600000}
        shows = {"show": [{"ratingKey": "500", "title": "Harbor Lights"}], "movie": [], "episode": []}
        with mock.patch.object(A.LB, "_seasons", lambda k: seasons), \
                mock.patch.object(A.TT, "_title_search", lambda *a, **k: shows), \
                mock.patch.object(A.PX, "_md_list", lambda p: [special] if p == "/library/metadata/5000/children" else []):
            row = A.LB._season_jump("harbor lights s0", "1")
            self.assertEqual(row["label"], "Specials · 2 episodes")
            self.assertEqual(A.LB._season_jump("harbor lights season 0", "1")["season"], 0)
            hit = A.LB._episode_jump("harbor lights s0e0", "1", A.LB.SP.Prefs.from_query("", None))
            self.assertEqual(hit["rating_key"], "590")
        self.assertEqual([A.LB._plex_index(v) for v in (0, "0", 3, None, "", "x")], [0, 0, 3, -1, -1, -1])

    def test_caches_have_a_ceiling(self):
        """Opened items and show episode lists are capped; expired
        entries go first, then the oldest."""
        A = self.app
        now = time.time()
        cache = {f"old{i}": (now - 4000, i) for i in range(5)}
        cache.update({f"new{i}": (now - 100 + i, i) for i in range(5)})
        A.PX._trim(cache, 8, 1800)
        self.assertEqual(sorted(cache), [f"new{i}" for i in range(5)])      # all expired gone
        A.PX._trim(cache, 3, 1800)
        self.assertEqual(sorted(cache), ["new3", "new4"])                  # oldest fresh ones, room for one
        A.PX._trim(cache, 10, 1800)
        self.assertEqual(len(cache), 2)                                    # under the cap: untouched
        saved = dict(A.PX._items)
        try:
            A.PX._items.clear()
            item = types.SimpleNamespace(rating_key="1")
            with mock.patch.object(A.PX, "ITEMS_CAP", 5), mock.patch.object(A.c, "inspect_library", lambda k, selected=None: item), \
                    mock.patch.object(A.PX, "_metas", lambda keys: {str(k): {"librarySectionID": 1} for k in keys}), \
                    mock.patch.object(A.PX.LA, "require", lambda acct, m: None):
                for k in range(12):
                    A.PX._get_item("1", library_key=str(k))
            self.assertLessEqual(len(A.PX._items), 5)
            self.assertIn(("1", "lib", "11"), A.PX._items)
        finally:
            A.PX._items.clear(); A.PX._items.update(saved)
        A.PX._leaves.clear()
        with mock.patch.object(A.PX, "SHOWS_CAP", 4), mock.patch.object(A.PX, "_md_list", lambda p: []):
            for k in range(10):
                A.PX._show_leaves(9000 + k)
        self.assertLessEqual(len(A.PX._leaves), 4)
        A.PX._leaves.clear()

    def test_frame_lookup_failure_is_retried_soon(self):
        """A failed lookup for the big card's frame is kept briefly,
        not for the item's 30 minutes; a file with no part ID still is."""
        A = self.app
        A.APL._frame_parts.clear()
        calls = []
        item = types.SimpleNamespace(rating_key="60", part={"id": 600})

        def get_item(acct, session_key=None):
            calls.append(session_key)
            if len(calls) == 1:
                raise A.c.ClipError("Tautulli unreachable", status=502)
            return item
        with mock.patch.object(A.PX, "_get_item", get_item), \
                mock.patch.object(A.APL, "_thumb_bytes", lambda pid, sec: A.Response(f"{pid}@{sec}")):
            self.assertEqual(A.APL.now_frame("9", 10, "60", "1").status_code, 404)
            self.assertEqual(A.APL.now_frame("9", 11, "60", "1").status_code, 404)     # within the retry window
            self.assertEqual(len(calls), 1)
            key = ("1", "9", "60")
            when, *rest = A.APL._frame_parts[key]
            A.APL._frame_parts[key] = (when - A.APL.FRAME_RETRY_SECONDS - 1, *rest)
            r = A.APL.now_frame("9", 12, "60", "1")
            self.assertEqual((r.status_code, r.body), (200, b"600@12"))
            self.assertEqual(len(calls), 2)
            # Found, or found to have no part: kept the full time.
            item.part = {}
            with mock.patch.object(A.PX, "_part_id", lambda it: None):
                A.APL._frame_parts.clear()
                A.APL.now_frame("9", 1, "60", "1")
                when, *rest = A.APL._frame_parts[key]
                A.APL._frame_parts[key] = (when - A.APL.FRAME_RETRY_SECONDS - 1, *rest)
                self.assertEqual(A.APL.now_frame("9", 2, "60", "1").status_code, 404)
                self.assertEqual(len(calls), 3)
        A.APL._frame_parts.clear()


if __name__ == "__main__":
    unittest.main()
