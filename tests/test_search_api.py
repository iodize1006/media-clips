"""Tests for /api/search against a fake Plex and a
small index. Skipped without httpx (FastAPI's test client needs it).
Run: python3 tools/run_tests.py test_search_api"""
import json
import os
import tempfile
import unittest
import urllib.parse

try:
    import httpx  # noqa: F401
    HAVE_HTTPX = True
except ImportError:
    HAVE_HTTPX = False

# Harbor Lights (500): watched to S3E06, stopped there at 21:40 (1300 s).
# Static Valley (600): S1E3 watched. The Long Quiet (700) watched, Northbound (800) not.
SHOWS = {500: ("Harbor Lights", 2016), 600: ("Static Valley", 2019)}
EPISODES = {
    501: (500, 1, 1, "Pilot", {"viewCount": 1}),
    506: (500, 3, 6, "Low Tide", {"viewOffset": 1300 * 1000}),
    509: (500, 3, 9, "The Keeper", {}),
    603: (600, 1, 3, "Relay", {"viewCount": 1}),
}
MOVIES = {700: ("The Long Quiet", 2019, {"viewCount": 1}), 800: ("Northbound", 2022, {})}
LINES = {
    501: [(62, "Nobody's lived at the lighthouse since the storm."), (2510, "Meet me at the lighthouse at low tide.")],
    506: [(875, "Since the lighthouse came back on."), (2290, "The keeper's log stops on the night of the storm."),
          (2294, "Or someone tore the last pages out.")],
    509: [(124, "I knew someone was lighting the lighthouse.")],
    603: [(416, "The old lighthouse on the coast road.")],
    700: [(3405, "She used to say the lighthouse was the only honest thing in town.")],
    800: [(6010, "You can see the lighthouse from the pass.")],
}


def meta(rk):
    if rk in SHOWS:
        t, y = SHOWS[rk]
        return {"ratingKey": str(rk), "type": "show", "title": t, "year": y, "childCount": 4, "librarySectionID": 2}
    if rk in EPISODES:
        show, s, e, title, w = EPISODES[rk]
        return {"ratingKey": str(rk), "type": "episode", "title": title, "grandparentTitle": SHOWS[show][0],
                "grandparentRatingKey": str(show), "parentIndex": s, "index": e, "duration": 2700000,
                "parentRatingKey": str(show * 10 + s), "librarySectionID": 2, "Media": [{"Part": [{"id": rk * 10, "file": f"/m/{rk}.mkv"}]}], **w}
    t, y, w = MOVIES[rk]
    return {"ratingKey": str(rk), "type": "movie", "title": t, "year": y, "duration": 6600000, "librarySectionID": 1,
            "Media": [{"Part": [{"id": rk * 10, "file": f"/m/{rk}.mkv"}]}], **w}


def fake_plex(path, timeout=None):
    u = urllib.parse.urlparse(path)
    parts = u.path.strip("/").split("/")
    mc = lambda **kw: {"MediaContainer": kw}
    if u.path == "/identity":
        return mc(machineIdentifier="abc123")
    if u.path == "/library/sections":
        return mc(Directory=[{"key": "1", "type": "movie"}, {"key": "2", "type": "show"}])
    if u.path.startswith("/library/sections/"):
        if "Container-Size=0" in u.query:
            return mc(totalSize=2 if "type=1" in u.query else 40)
        if "type=2" in u.query:
            return mc(Metadata=[meta(k) for k in SHOWS])
        return mc(Metadata=[meta(k) for k in MOVIES] if "type=1" in u.query else [])
    if u.path == "/hubs/search":
        q = urllib.parse.parse_qs(u.query)["query"][0].lower()
        hubs = [{"type": "show", "Metadata": [meta(k) for k, (t, _) in SHOWS.items() if q in t.lower()]},
                {"type": "movie", "Metadata": [meta(k) for k, (t, _, _) in MOVIES.items() if q in t.lower()]}]
        return mc(Hub=hubs)
    if parts[:2] == ["library", "metadata"]:
        if len(parts) == 4 and parts[3] == "allLeaves":
            show = int(parts[2])
            return mc(Metadata=[meta(k) for k, v in EPISODES.items() if v[0] == show])
        if len(parts) == 4 and parts[3] == "children" and int(parts[2]) not in SHOWS:
            sh, n = divmod(int(parts[2]), 10)       # a season's key: show * 10 + season
            return mc(Metadata=[meta(k) for k, v in EPISODES.items() if v[0] == sh and v[1] == n])
        if len(parts) == 4 and parts[3] == "children":
            show = int(parts[2])
            return mc(Metadata=[{"ratingKey": str(show * 10 + s), "type": "season", "index": s, "leafCount": 10}
                                for s in (1, 2, 3, 4)])
        known = set(SHOWS) | set(EPISODES) | set(MOVIES)
        seasons = {sh * 10 + n: (sh, n) for sh in SHOWS for n in (1, 2, 3, 4)}
        return mc(Metadata=[meta(int(k)) if int(k) in known else
                            {"ratingKey": k, "type": "season", "index": seasons[int(k)][1], "librarySectionID": 2,
                             "parentRatingKey": str(seasons[int(k)][0]), "parentTitle": SHOWS[seasons[int(k)][0]][0]}
                            for k in parts[2].split(",") if int(k) in known or int(k) in seasons])
    raise AssertionError(f"unexpected Plex call {path}")


def build_index(path):
    import index_db as IX
    con = IX.open_index(path)
    for rk, lines in LINES.items():
        if rk in EPISODES:
            show, s, e, title, _ = EPISODES[rk]
            row = ("episode", str(show), s, e, title)
        else:
            row = ("movie", None, None, None, MOVIES[rk][0])
        mid = con.execute(
            "INSERT INTO media (rating_key, kind, show_key, season_index, episode_index, title, path, mtime_ns,"
            " stream_id, language, source, indexed_at, script, ingest_version) VALUES (?,?,?,?,?,?,?,1,'3','eng','text',0,'translation',1)",
            (str(rk), *row, f"/m/{rk}.mkv")).lastrowid
        IX.insert_lines(con, mid, [(t * 1000, t * 1000 + 2500, x) for t, x in lines])
        con.execute("INSERT INTO files (path, language, mtime_ns, rating_key, state, ingest_version, done_at)"
                    " VALUES (?, 'eng', 1, ?, 'indexed', 1, 0)", (f"/m/{rk}.mkv", str(rk)))
    con.close()


def setup_app(tmp):
    os.environ.update(SETTINGS_DB=os.path.join(tmp, "s.db"), OWNER_PLEX_ID="1")
    import app
    import as_owner
    as_owner.everyone_is_owner()                        # sign-in itself is test_auth's
    import clipper as c
    import settings as S
    S.DB_PATH = os.path.join(tmp, "s.db")       # settings may be imported already (another test module first)
    import index_db as IX
    IX.DB_PATH = os.path.join(tmp, "idx.db")
    build_index(IX.DB_PATH)
    c.OWNER_PLEX_ID = "1"
    import auth as AU, seen as SN, telemetry as TM
    AU.DB_PATH = S.DB_PATH                              # auth froze its path at first import
    for m in (AU, SN, TM):
        m._ready = False                                  # their tables were made in another test's DB
    app.PX._plex_json = fake_plex
    app.PX._md_cache.clear()
    app.PX._leaves.clear()
    app.PX._lib_titles[:] = [0, None]
    return app


@unittest.skipUnless(HAVE_HTTPX, "httpx not installed")
class SearchAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = setup_app(cls.tmp.name)
        cls.app.app.dependency_overrides[cls.app.AC.account] = lambda: "1"
        cls.cl = TestClient(cls.app.app, base_url="https://testserver")

    @classmethod
    def tearDownClass(cls):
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

    def test_hidden_by_default_and_counted(self):
        d = self.get(q="lighthouse", titles=False)
        rks = [i["rating_key"] for i in self.items(d)]
        self.assertNotIn("509", rks)          # not watched
        self.assertNotIn("800", rks)          # movie not watched
        self.assertIn("506", rks)             # line at 875 s is before the stop (1300 s)
        self.assertEqual(d["dialogue"]["hidden"], {"lines": 2, "items": 2})
        texts = [l.get("t") for i in self.items(d) for l in i["lines"]]
        self.assertNotIn("I knew someone was lighting the lighthouse.", texts)

    def test_stop_at_is_my_resume_point(self):
        # Low Tide (506) stopped at 1300 s of 2700: where the Clip screen will
        # put "Stopped at", so the opening leaves room for it. A
        # watched item has none.
        by = {i["rating_key"]: i for i in self.items(self.get(q="lighthouse", titles=False))}
        self.assertEqual(by["506"]["stop_at"], 1300)
        self.assertIsNone(by["501"]["stop_at"])

    def test_stop_at_rule(self):
        import app
        own = str(app.c.OWNER_PLEX_ID)
        self.assertEqual(app.PX._stop_at(own, {"viewOffset": 1300000, "duration": 2700000}), 1300)
        self.assertIsNone(app.PX._stop_at(own, {"viewOffset": 2500000, "duration": 2700000}))   # past 90%
        self.assertIsNone(app.PX._stop_at(own, {"duration": 2700000}))
        self.assertIsNone(app.PX._stop_at(own + "9", {"viewOffset": 1300000, "duration": 2700000}))   # not my resume point

    def test_past_the_stop_is_hidden_inside_a_watched_episode(self):
        d = self.get(q="keeper's log", titles=False)
        self.assertEqual(self.items(d), [])
        self.assertEqual(d["dialogue"]["hidden"]["lines"], 1)

    def test_show_unwatched_masks_then_unhide_shows(self):
        d = self.get(q="lighthouse", titles=False, override=1)
        by = {i["rating_key"]: i for i in self.items(d)}
        self.assertTrue(by["509"]["masked"])
        self.assertNotIn("t", by["509"]["lines"][0])
        self.assertIsNone(by["509"]["title"])
        self.assertIn("blur=1", by["509"]["poster"])
        self.assertNotIn("part_id", by["509"])
        self.assertEqual(by["800"]["show"], "Northbound")     # a masked movie keeps its title
        # One list in rank order: unwatched results are ranked in, not queued last.
        self.assertNotIn("first_unwatched", d["dialogue"])
        d = self.get(q="lighthouse", titles=False, override=1, reveal="509")
        self.assertEqual(self.items(d)[[i["rating_key"] for i in self.items(d)].index("509")]["lines"][0]["t"],
                         "I knew someone was lighting the lighthouse.")
        d = self.get(q="lighthouse", titles=False, override=2)
        by = {i["rating_key"]: i for i in self.items(d)}
        self.assertFalse(by["509"]["masked"])
        self.assertTrue(by["509"]["unwatched"])
        self.assertEqual(by["509"]["title"], "The Keeper")

    def test_spoilers_off(self):
        d = self.get(q="lighthouse", titles=False, hide="")
        self.assertEqual(len(self.items(d)), 6)
        self.assertEqual(d["dialogue"]["hidden"]["lines"], 0)

    def test_show_outline_library_wide(self):
        d = self.get(q="lighthouse", titles=False, hide="")
        shows = [e for e in d["dialogue"]["entries"] if e["type"] == "show"]
        self.assertEqual(len(shows), 1)
        self.assertEqual((shows[0]["show"], shows[0]["count"], shows[0]["more"]), ("Harbor Lights", 3, 0))

    def test_show_scope_best_first_and_titles(self):
        # Best lines first, like a title typed with the line, not in episode order.
        d = self.get(q="lighthouse", show=500, hide="")
        self.assertEqual([e["type"] for e in d["dialogue"]["entries"]], ["item"] * 3)
        self.assertEqual({e["item"]["rating_key"] for e in d["dialogue"]["entries"]}, {"501", "506", "509"})
        self.assertEqual(d["dialogue"]["entries"][0]["item"]["rating_key"], "506")   # "Since the lighthouse came back on."
        self.assertEqual(d["scope"]["show"]["seasons"], [1, 2, 3, 4])
        self.assertIsNone(d["dialogue"]["coverage"])          # nothing queued: no "results so far"
        t = self.get(q="keeper", show=500, dialogue=False)        # The Keeper is unwatched: no title match
        self.assertEqual(t["titles"]["rows"], [])
        t = self.get(q="tide", show=500, dialogue=False)
        self.assertEqual([r["rating_key"] for r in t["titles"]["rows"]], ["506"])

    def test_coverage_by_file_while_queued(self):
        # Only while the worker has files queued, counted by file.
        from unittest import mock
        view = lambda n: {"status": {"queue": n}}
        with mock.patch.object(self.app.IW._worker, "view", return_value=view(5)):
            d = self.get(q="lighthouse", show=500, hide="")
            self.assertEqual(d["dialogue"]["coverage"], {"read": 3, "total": 3, "unit": "files"})
            d = self.get(q="lighthouse", hide="")
            self.assertEqual(d["dialogue"]["coverage"], {"left": 5, "unit": "files"})
        # Two episodes in one file (the index keeps one rating key): one file, read.
        two = dict(self.app.PX._leaves)
        try:
            eps = [dict(m) for m in self.app.PX._show_leaves(500)]
            extra = dict(eps[0], ratingKey="502", index=2)       # S01E02 shares 501's file
            self.app.PX._leaves["500"] = (2e18, eps + [extra])
            with mock.patch.object(self.app.IW._worker, "view", return_value=view(1)):
                d = self.get(q="lighthouse", show=500, hide="")
            self.assertEqual(d["dialogue"]["coverage"], {"read": 3, "total": 3, "unit": "files"})
        finally:
            self.app.PX._leaves.clear(); self.app.PX._leaves.update(two)

    def test_item_details_stale_while_refreshing(self):
        # Dialogue search uses details up to MD_STALE old and refreshes them
        # in the background; other callers read fresh.
        import threading, time
        A = self.app
        calls, done = [], threading.Event()
        real = A.PX._plex_json

        def counting(path, timeout=None):
            calls.append(path)
            if "/library/metadata/" in path:
                done.set()
            return real(path, timeout)
        old = {k: dict(meta(int(k)), title="Old title") for k in ("700", "800")}
        try:
            A.PX._plex_json = counting
            with A.PX._md_lock:
                A.PX._md_cache.clear()
                for k, m in old.items():
                    A.PX._md_cache[k] = (time.time() - 300, m)
            got = A.PX._metas(["700", "800"], stale_ok=True)
            self.assertEqual(got["700"]["title"], "Old title")         # served as cached
            self.assertTrue(done.wait(5))                              # refreshed behind it
            for _ in range(50):
                if A.PX._md_cache["700"][1]["title"] == "The Long Quiet":
                    break
                time.sleep(.05)
            self.assertEqual(A.PX._md_cache["700"][1]["title"], "The Long Quiet")
            # Too old, or not stale_ok: read before answering.
            with A.PX._md_lock:
                A.PX._md_cache["800"] = (time.time() - A.PX.MD_STALE - 1, old["800"])
            self.assertEqual(A.PX._metas(["800"], stale_ok=True)["800"]["title"], "Northbound")
            with A.PX._md_lock:
                A.PX._md_cache["800"] = (time.time() - 300, old["800"])
            self.assertEqual(A.PX._metas(["800"])["800"]["title"], "Northbound")
        finally:
            A.PX._plex_json = real
            A.PX._md_cache.clear()

    def test_title_status(self):
        # Title rows' status. Harbor Lights: 3 episodes, 501 watched
        # (506 stopped part-way), all three read. The Long Quiet watched,
        # Northbound not; both read.
        r = self.cl.get("/api/search/title-status", params={"keys": "500,700,800"})
        self.assertEqual(r.status_code, 200, r.text)
        rows = r.json()["rows"]
        self.assertEqual(rows["500"], {"kind": "show", "episodes": 3, "watched_n": 1, "watched": False, "server_n": 1,
                                       "dialogue_n": 3, "dialogue_of": 3, "read_n": 3})
        self.assertEqual(rows["700"], {"kind": "movie", "watched": True, "seen": False, "dialogue": "full"})
        self.assertEqual(rows["800"]["watched"], False)
        # No text read for 800, then not read at all.
        import index_db as IX
        con = IX.open_index()
        try:
            con.execute("UPDATE files SET state = 'no_text' WHERE rating_key = '800'")
            con.commit()
            self.assertEqual(self.cl.get("/api/search/title-status", params={"keys": "800"}).json()["rows"]["800"]["dialogue"], "none")
            # A read that failed says nothing about its dialogue: not read, for a movie and a show.
            eps = con.execute("SELECT path, state FROM files").fetchall()
            con.executemany("UPDATE files SET state = 'error' WHERE path = ?", [(p,) for p, _ in eps])
            con.commit()
            rows = self.cl.get("/api/search/title-status", params={"keys": "500,800"}).json()["rows"]
            con.executemany("UPDATE files SET state = ? WHERE path = ?", [(s, p) for p, s in eps])
            con.commit()
            self.assertEqual(rows["800"]["dialogue"], "unread")
            self.assertEqual((rows["500"]["dialogue_n"], rows["500"]["read_n"]), (0, 0))
            con.execute("DELETE FROM files WHERE rating_key = '800'")
            con.commit()
            self.assertEqual(self.cl.get("/api/search/title-status", params={"keys": "800"}).json()["rows"]["800"]["dialogue"], "unread")
        finally:
            con.execute("INSERT OR REPLACE INTO files (path, language, mtime_ns, rating_key, state, ingest_version, done_at)"
                        " VALUES ('/m/800.mkv', 'eng', 1, '800', 'indexed', 1, 0)")
            con.commit()
            con.close()
        # A Seen mark on the show counts every episode.
        import seen as SN
        SN.set_mark("1", "500", "show")
        try:
            rows = self.cl.get("/api/search/title-status", params={"keys": "500"}).json()["rows"]
            self.assertEqual((rows["500"]["watched_n"], rows["500"]["watched"]), (3, False))
        finally:
            SN.set_mark("1", "500", "show", on=False)
        self.assertEqual(self.cl.get("/api/search/title-status", params={"keys": "500,abc"}).status_code, 422)
        # An episode sharing another's file (two-part): its dialogue was read under the other's key.
        two = dict(self.app.PX._leaves)
        try:
            eps = [dict(m) for m in self.app.PX._show_leaves(500)]
            extra = dict(eps[0], ratingKey="502", index=2)
            self.app.PX._leaves["500"] = (2e18, eps + [extra])
            with self.app.PX._md_lock:
                self.app.PX._md_cache["502"] = (2e18, extra)
            rows = self.cl.get("/api/search/title-status", params={"keys": "502"}).json()["rows"]
            self.assertEqual(rows["502"]["dialogue"], "full")
        finally:
            self.app.PX._leaves.clear(); self.app.PX._leaves.update(two)
            self.app.PX._md_cache.pop("502", None)

    def test_title_typed_with_the_dialogue(self):
        # "harbor lights" + a line: that show's pill lights and the rest is searched inside it.
        d = self.get(q="harbor lights meet me at the lighthouse", titles=False, hide="")
        T = d["dialogue"]["title"]
        self.assertEqual((T["label"], T["kind"], T["key"], T["rest"], T["count"]),
                         ("Harbor Lights", "show", "500", "meet me at the lighthouse", 1))
        self.assertEqual([i["rating_key"] for i in self.items(d)], ["501"])      # only inside the show
        self.assertIn("meet me at the lighthouse", d["dialogue"]["marks"])
        # Its X (notitle): the whole query, library-wide, as typed.
        d = self.get(q="harbor lights meet me at the lighthouse", titles=False, hide="", notitle=True)
        self.assertIsNone(d["dialogue"]["title"])
        # At the end, and a movie; a typo in the title.
        d = self.get(q="see the lighthouse from the pass northbond", titles=False, hide="")
        self.assertEqual((d["dialogue"]["title"]["key"], d["dialogue"]["title"]["kind"]), ("800", "movie"))
        # Just dialogue: no pill.
        d = self.get(q="meet me at the lighthouse", titles=False, hide="")
        self.assertIsNone(d["dialogue"]["title"])
        # Movies only: a show's title isn't taken off.
        d = self.get(q="harbor lights meet me at the lighthouse", titles=False, hide="", shows=False)
        self.assertIsNone(d["dialogue"]["title"])
        # Nothing inside the title: no pill.
        d = self.get(q="northbound keeper's log", titles=False, hide="")
        self.assertIsNone(d["dialogue"]["title"])

    def test_title_held_while_the_end_is_typed(self):
        # A half-typed word ("… a d") matches no phrase or every word inside
        # the title. Without keep, the pill would flicker off and the search
        # go library-wide until the word is finished.
        q = "harbor lights meet me at the lighthouse a d"
        self.assertIsNone(self.get(q=q, titles=False, hide="")["dialogue"]["title"])     # without keep
        d = self.get(q=q, titles=False, hide="", keep="harbor lights")
        self.assertEqual(d["dialogue"]["title"]["key"], "500")
        self.assertTrue(self.items(d))
        self.assertEqual({i["show_key"] for i in self.items(d)}, {"500"})                 # still only inside it
        # Nothing at all inside the title: the pill goes, held or not.
        self.assertIsNone(self.get(q="harbor lights zzqq yyxx", titles=False, hide="", keep="harbor lights")["dialogue"]["title"])
        # keep naming other words than the title typed: no effect.
        self.assertIsNone(self.get(q=q, titles=False, hide="", keep="northbound")["dialogue"]["title"])

    def test_title_words_inside_other_words_dont_block_the_pill(self):
        import index_db as IX
        con = IX.open_index()
        mid = con.execute("SELECT id FROM media WHERE rating_key = '800'").fetchone()[0]

        def with_line(text, q):
            IX.insert_lines(con, mid, [(9000000, 9002000, text)])
            try:
                return self.get(q=q, titles=False, hide="")["dialogue"]["title"]
            finally:
                con.execute("DELETE FROM lines WHERE start_ms = 9000000")
        q = "harbor lights meet me at the lighthouse"
        # Every word is in this line, but "harbor" only inside "Sharbor": the pill still lights.
        self.assertEqual(with_line("Sharbor? Floodlights. Meet me at the old lighthouse.", q)["key"], "500")
        # The whole query is a line somewhere: a line, not a title + line.
        self.assertIsNone(with_line("Harbor lights, meet me at the lighthouse.", q))
        con.close()

    def test_exact_title_wins_over_one_line_with_the_whole_query(self):
        # A show's name plus a line it says often: one SDH line
        # "[Name] <the line>" holds the whole query, and must not keep the
        # show's hundreds of lines with those words from showing. Here:
        # Northbound has one line with "harbor lights ... lighthouse";
        # Harbor Lights has three lighthouse lines.
        import index_db as IX
        con = IX.open_index()
        mid = con.execute("SELECT id FROM media WHERE rating_key = '800'").fetchone()[0]
        IX.insert_lines(con, mid, [(9000000, 9002000, "Harbor Lights: the lighthouse.")])
        try:
            d = self.get(q="harbor lights lighthouse", titles=False, hide="")
            self.assertEqual(d["dialogue"]["title"]["key"], "500")
            self.assertEqual({i["rating_key"] for i in self.items(d)}, {"501", "506", "509"})
            # A typo'd title doesn't take a whole-query line away.
            d = self.get(q="harbor lites lighthouse", titles=False, hide="")
            self.assertIsNone(d["dialogue"]["title"])
        finally:
            con.execute("DELETE FROM lines WHERE start_ms = 9000000")
            con.close()

    def test_title_search_space_blind(self):
        t = self.get(q="harborlights", dialogue=False)
        self.assertEqual([r["rating_key"] for r in t["titles"]["rows"]], ["500"])
        t = self.get(q="static val ley", dialogue=False)
        self.assertEqual([r["rating_key"] for r in t["titles"]["rows"]], ["600"])
        t = self.get(q="statik valey", dialogue=False)         # a typo and a space wrong
        self.assertEqual([r["rating_key"] for r in t["titles"]["rows"]], ["600"])

    def _with_lines(self, rk, rows, **params):
        import index_db as IX
        con = IX.open_index()
        mid = con.execute("SELECT id FROM media WHERE rating_key = ?", (rk,)).fetchone()[0]
        IX.insert_lines(con, mid, rows)
        try:
            return self.get(titles=False, **params)
        finally:
            con.execute("DELETE FROM lines WHERE start_ms BETWEEN 1290000 AND 1310000 OR start_ms >= 9000000")
            con.close()

    def test_misremembered_word_finds_the_close_line_not_a_typo_swap(self):
        from collections import Counter
        import vocab as VOC
        VOC.VOCAB.add(Counter({"saying": 50, "lying": 3}))      # "laying" isn't in the library; "saying" is common
        d = self._with_lines("800", [(9000000, 9002000, "Dude, you're lying on my cap.")], q="laying on my cap", hide="")
        line = self.items(d)[0]["lines"][0]
        self.assertEqual((line["t"], line.get("close"), line.get("m")), ("Dude, you're lying on my cap.", True, ["lying"]))
        self.assertEqual(d["dialogue"]["corrected"], [])

    def test_run_past_the_stop_point_is_not_clipped_whole(self):
        # Low Tide (506) stopped at 1300 s: the run's second line is past it.
        d = self._with_lines("506", [(1297000, 1299500, "We went down to the"), (1300500, 1302000, "old pier at night.")],
                             q="down to the old pier")
        lines = [l for it in self.items(d) for l in it["lines"]]
        self.assertEqual([(l.get("t"), l.get("run")) for l in lines], [("We went down to the", None)])

    def test_overlapping_runs_are_one_row(self):
        rows = [{"id": 1, "s": 1, "e": 2, "t": "Yes.", "run": [1, 4]}, {"id": 2, "s": 2.5, "e": 4, "t": "Yes.", "run": [1, 4]},
                {"id": 3, "s": 4.2, "e": 5, "t": "Yes.", "run": [2.5, 5]}, {"id": 4, "s": 9, "e": 10, "t": "Other"}]
        out = self.app.DL._merge_runs(rows)
        self.assertEqual([(r["id"], r["s"], r["e"], r["t"]) for r in out],
                         [(1, 1, 5, "Yes.\nYes.\nYes."), (4, 9, 10, "Other")])

    def test_typo_correction(self):
        from collections import Counter
        import search as SR
        import vocab as VOC
        for lines in LINES.values():
            VOC.VOCAB.add(Counter(w for _, t in lines for w in SR.plain(t).split() if len(w) >= 3))
        d = self.get(q="the lighthose keepr", titles=False, hide="")
        self.assertEqual(d["dialogue"]["corrected"], [{"from": "lighthose", "to": "lighthouse"}])
        self.assertIn("lighthouse", d["dialogue"]["marks"])
        self.assertTrue(self.items(d))
        d = self.get(q="lighthouse", titles=False, hide="")
        self.assertEqual(d["dialogue"]["corrected"], [])
        self.assertIn("find", d["timing"])
        self.assertIn("total", d["timing"])

    def _vocab(self):
        from collections import Counter
        import search as SR
        import vocab as VOC
        for lines in LINES.values():
            VOC.VOCAB.add(Counter(w for _, t in lines for w in SR.plain(t).split() if len(w) >= 3))

    def test_three_letter_typo_in_a_close_phrase(self):
        # Other typo fixes start at 4 letters. A 3-letter word the library
        # doesn't use ("amd" for "and") may be a letter off inside a close
        # phrase, the words around it decide.
        self._vocab()
        line = self.items(self.get(q="meet me at teh lighthouse", titles=False, hide=""))[0]["lines"][0]
        self.assertEqual((line["t"], line.get("close"), line.get("m")), ("Meet me at the lighthouse at low tide.", True, ["the"]))
        # Not the last word (maybe still being typed), and not a word the library uses.
        import search as SR, vocab as VOC
        self.assertIn("the", VOC.VOCAB.near("teh"))
        self.assertEqual(VOC.VOCAB.near("the"), [])
        # A few OCR'd "amd"s in the library don't make it a word; a real one keeps its neighbours out.
        from collections import Counter
        VOC.VOCAB.add(Counter({"amd": 3, "and": 5000, "cat": 500, "car": 2000}))
        self.assertIn("and", VOC.VOCAB.near("amd"))
        self.assertNotIn("car", VOC.VOCAB.near("cat"))
        con = self.app.IX.open_index()
        try:
            hits = SR.find(con, "at the lighthouse at teh", near=VOC.VOCAB.near)
        finally:
            con.close()
        # No word swapped for the half-typed last one (a line found with it left out is fine).
        self.assertFalse([h for h in hits if h.get("close") and not h.get("drop")])

    def test_typos_fixed_inside_a_title(self):
        # The rest after a title is corrected too, not searched only as typed.
        self._vocab()
        for q in ("harbor lights meet me at teh lighthouse", "harbor lights meet me at the lighthose"):
            d = self.get(q=q, titles=False, hide="")
            self.assertEqual(d["dialogue"]["title"]["key"], "500", q)
            self.assertEqual({i["show_key"] for i in self.items(d)}, {"500"}, q)
        # Three typos (more than a close phrase allows): swapped, with the note.
        from collections import Counter
        import vocab as VOC
        VOC.VOCAB.add(Counter({"meet": 5, "tide": 5}))       # used once in the fixture: below the word list's floor
        d = self.get(q="harbor lights mete me at the lighthose at low tdie", titles=False, hide="")
        self.assertEqual(d["dialogue"]["title"]["key"], "500")
        self.assertEqual({(x["from"], x["to"]) for x in d["dialogue"]["corrected"]},
                         {("mete", "meet"), ("lighthose", "lighthouse"), ("tdie", "tide")})

    def test_punctuation_and_runs(self):
        d = self.get(q="nobodys lived", titles=False, hide="")
        self.assertEqual([i["rating_key"] for i in self.items(d)], ["501"])
        # "the keeper's log ... / Or someone tore": over two lines 4 s apart; one run.
        d = self.get(q="night of the storm or someone", titles=False, hide="")
        lines = self.items(d)[0]["lines"]
        # One row for the run: both texts, the run's times.
        self.assertEqual((lines[0]["run"], lines[0]["s"], lines[0]["e"]), ([2290, 2296.5], 2290, 2296.5))
        self.assertEqual(lines[0]["t"], "The keeper's log stops on the night of the storm.\nOr someone tore the last pages out.")

    def test_library_titles_have_no_episodes(self):
        d = self.get(q="harbor", dialogue=False)
        self.assertEqual([r["type"] for r in d["titles"]["rows"]], ["show"])
        d = self.get(q="harbor", movies=False, shows=False, dialogue=False)
        self.assertEqual(d["titles"]["rows"], [])

    def test_movies_only(self):
        d = self.get(q="lighthouse", titles=False, shows=False, hide="")
        self.assertEqual({i["kind"] for i in self.items(d)}, {"movie"})

    def test_thumbnail_and_links(self):
        d = self.get(q="since the lighthouse", titles=False)
        it = self.items(d)[0]
        self.assertEqual((it["part_id"], it["thumb_t"]), (5060, 875))
        self.assertNotIn("open_url", it)
        self.assertEqual(it["code"], "S03E006")

    def test_lines_carry_their_neighbours(self):
        # The page opens the Clip screen on Dialogue mode's cut, padding capped
        # at half the silence either side: it needs where the dialogue before
        # ends (pe) and the next starts (ns). 2290-2292.5 sits between 875-877.5
        # and 2294.
        d = self.get(q="keeper's log", titles=False, override=2)
        line = self.items(d)[0]["lines"][0]
        self.assertEqual((line["s"], line["pe"], line["ns"]), (2290, 877.5, 2294))
        # The first line in its track: nothing before it (0); the last: no ns.
        d = self.get(q="since the lighthouse", titles=False)
        line = self.items(d)[0]["lines"][0]
        self.assertEqual(line["pe"], 0)
        d = self.get(q="only honest thing", titles=False, hide="")
        line = self.items(d)[0]["lines"][0]
        self.assertEqual(line["pe"], 0)
        self.assertEqual(line["ns"], -1)          # nothing after: to the item's end
        self.assertNotIn("pv", line)              # of the neighbours, only pe and ns are sent

    def test_neighbours_use_exact_times(self):
        # Times in odd milliseconds (2007 ms, 2.01 s when rounded): the line never counts
        # itself as the dialogue before or after it, a run row uses its whole
        # span, and the private exact times aren't sent.
        import index_db as IX
        path = os.path.join(self.tmp.name, "edge.db")
        con = IX.open_index(path)
        mid = con.execute("INSERT INTO media (rating_key, kind, title, path, mtime_ns, stream_id, language, source,"
                          " indexed_at, script, ingest_version) VALUES ('9', 'movie', 'x', '/m/9.mkv', 1, '3', 'eng',"
                          " 'text', 0, 'translation', 1)").lastrowid
        IX.insert_lines(con, mid, [(1000, 1500, "a"), (2007, 3005, "b"), (3009, 4007, "c"), (6000, 7000, "d")])
        ids = [r[0] for r in con.execute("SELECT id FROM lines WHERE media_id = ? ORDER BY start_ms", (mid,))]
        st = dict(con.execute("SELECT id, start_ms FROM lines WHERE media_id = ?", (mid,)).fetchall())
        en = dict(con.execute("SELECT id, end_ms FROM lines WHERE media_id = ?", (mid,)).fetchall())
        con.close()
        one = {"id": ids[1], "s": 2.007, "e": 3.005, "_ms": (st[ids[1]], en[ids[1]])}
        run = {"id": ids[1], "s": 2.007, "e": 4.007, "run": [2.007, 4.007], "_ms": (st[ids[1]], en[ids[2]])}
        old = IX.DB_PATH
        IX.DB_PATH = path
        try:
            self.app.DL._add_neighbours([{"type": "item", "item": {"lines": [one, run]}}])
        finally:
            IX.DB_PATH = old
        self.assertEqual((one["pe"], one["ns"]), (1.5, round(st[ids[2]] / 1000, 3)))
        self.assertEqual((run["pe"], run["ns"]), (1.5, 6.0))
        # The exact times stay on the line for the versions step after it
        # (dropping them here would keep every pill away);
        # the search drops them before sending.
        self.assertEqual(one["_ms"], (st[ids[1]], en[ids[1]]))
        body = json.dumps(self.get(q="lighthouse"))
        self.assertIn("lighthouse", body)
        self.assertNotIn('"_ms"', body)
        self.assertNotIn('"_mid"', body)



if __name__ == "__main__":
    unittest.main()




def _cap_after_rules(self):
    """The item cap counts what's left after the spoiler and access rules,
    so watched matches aren't crowded out by unwatched ones ranked above
    them. "lighthouse": of its best four, one is unwatched; four watched
    items match in all."""
    from unittest import mock
    import search as SR
    with mock.patch.object(SR, "MAX_ITEMS", 4), mock.patch.object(self.app.DL, "SEARCH_POOL", 50):
        got = {i["rating_key"] for i in self.items(self.get(q="lighthouse", titles=False, override=0))}
    self.assertEqual(got, {"501", "506", "603", "700"})
    # With a pool no larger than the cap (the cap before the rules), an unwatched item takes a place and shows nothing.
    with mock.patch.object(SR, "MAX_ITEMS", 4), mock.patch.object(self.app.DL, "SEARCH_POOL", 4):
        before = {i["rating_key"] for i in self.items(self.get(q="lighthouse", titles=False, override=0))}
    self.assertEqual(before, {"501", "506", "603"})
    # Show unwatched / Show all: the watched four stay, the unwatched one joins them.
    for override in (1, 2):
        with mock.patch.object(SR, "MAX_ITEMS", 4), mock.patch.object(self.app.DL, "SEARCH_POOL", 50):
            got = {i["rating_key"] for i in self.items(self.get(q="lighthouse", titles=False, override=override))}
        self.assertTrue({"501", "506", "603", "700"} <= got, (override, got))


SearchAPI.test_cap_after_rules = _cap_after_rules
