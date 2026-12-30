"""History from Plex alone (no Tautulli), and plays whose file was replaced
(web/replaced.py): what each account sees, page by page, and what a row opens.
Run: python3 tools/run_tests.py test_plex_history"""
import io
import json
import tempfile
import unittest
import urllib.error
import urllib.parse
from unittest import mock

from test_search_api import HAVE_HTTPX, setup_app

import libaccess as LA
import servers as MS
import watchstate as WS
from servers import config as CFG

OWNER, FRIEND = "1", "222"


def movie(rk, at=None, title=None, guid=None, sec="1", **kw):
    return {"ratingKey": str(rk), "type": "movie", "title": title or f"Movie {rk}", "year": 2019, "duration": 6000000,
            "guid": guid or f"plex://movie/{rk}", "sec": sec, **({"lastViewedAt": at} if at else {}), **kw}


def episode(rk, at=None, show=40, s=1, e=1, guid=None, sec="2", **kw):
    return {"ratingKey": str(rk), "type": "episode", "title": f"Ep {rk}", "duration": 1200000, "index": e, "parentIndex": s,
            "parentRatingKey": str(show * 10 + s), "grandparentRatingKey": str(show), "grandparentTitle": f"Show {show}",
            "guid": guid or f"plex://episode/{rk}", "sec": sec, **({"lastViewedAt": at} if at else {}), **kw}


class Plex:
    """A Plex that lists by kind, sort, title, guid and page, as the token's account sees it."""
    def __init__(self, views, sections, shows=()):
        self.views, self.sections, self.shows, self.asked, self.down = views, sections, shows, [], False

    def __call__(self, req, timeout=None):
        u = urllib.parse.urlparse(req.full_url)
        tok, q = req.get_header("X-plex-token"), {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        self.asked.append((tok, u.path, q))
        if self.down:
            raise urllib.error.URLError("refused")
        mc = self.answer(tok, u.path.strip("/").split("/"), q)
        if mc is None:
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, io.BytesIO(b""))
        body = json.dumps({"MediaContainer": mc}).encode()

        class Resp:
            headers = {}
            def read(self): return body
            def __enter__(self): return self
            def __exit__(self, *a): return False
        return Resp()

    def answer(self, tok, parts, q):
        if parts == ["identity"]:            # answers without a token
            return {"machineIdentifier": "m", "version": "1"}
        items = self.views[tok]
        if parts == ["library", "sections"]:
            return {"Directory": [{"key": k, "type": t} for k, t in self.sections[tok].items()]}
        strip = lambda m: {k: v for k, v in m.items() if k != "sec"}
        if parts[:2] == ["library", "sections"]:
            kind = {"1": "movie", "2": "show", "4": "episode"}[q["type"]]
            rows = [m for m in (self.shows if kind == "show" else items) if m["type"] == kind and m["sec"] == parts[2]]
            if "guid" in q:
                rows = [m for m in rows if m["guid"] == q["guid"]]
            if "title" in q:
                rows = [m for m in rows if q["title"].lower() in m["title"].lower()]
            if "show.title" in q:
                rows = [m for m in rows if q["show.title"].lower() in m["grandparentTitle"].lower()]
            if q.get("sort") == "lastViewedAt:desc":
                rows.sort(key=lambda m: -m.get("lastViewedAt", 0))
            a, n = int(q.get("X-Plex-Container-Start", 0)), int(q.get("X-Plex-Container-Size", 10**6))
            return {"Metadata": [strip(m) for m in rows[a:a + n]], "totalSize": len(rows)}
        if parts[-1] == "allLeaves":
            return {"Metadata": [strip(m) for m in items if m.get("grandparentRatingKey") == parts[2]]}
        got = [{**strip(m), "librarySectionID": int(m["sec"])} for m in [*items, *self.shows] if m["ratingKey"] in parts[2].split(",")]
        return {"Metadata": got} if got else None


@unittest.skipUnless(HAVE_HTTPX, "httpx not installed")
class Base(unittest.TestCase):
    tautulli = False

    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = setup_app(cls.tmp.name)
        cls.cl = TestClient(cls.app.app, base_url="https://testserver")

    @classmethod
    def tearDownClass(cls):
        cls.app.app.dependency_overrides.clear()
        cls.app.IW._worker.stop()
        cls.tmp.cleanup()

    def serve(self, views, sections=None, shows=()):
        plex = Plex(views, sections or {t: {"1": "movie", "2": "show"} for t in views}, shows)
        key = "k" if self.tautulli else ""
        self.acct = OWNER
        self.app.app.dependency_overrides[self.app.AC.account] = lambda: self.acct
        for p in (mock.patch.multiple(CFG, PLEX_URL="http://plex", PLEX_TOKEN="own", TAUTULLI_URL="http://taut" if key else "", TAUTULLI_API_KEY=key),
                  mock.patch("urllib.request.urlopen", plex),
                  mock.patch.object(self.app.PX, "_plex_json", MS.query),
                  mock.patch.object(WS, "token_for", lambda a: {FRIEND: "friend"}.get(str(a)))):
            p.start()
            self.addCleanup(p.stop)
        from web import replaced as RL
        MS.plex._kinds = (0, None)
        RL._off_until[0] = 0.0
        self.app.LB._tw_cache.clear()
        self.app.PX._shows.clear()
        for cache in (self.app.PX._md_cache, self.app.PX._items, RL._found, RL._no_copy, WS._meta, self.app.AC._grants):
            cache.clear()
        LA.forget()
        self.app.PX._removed_off_until[0] = 0.0
        return plex

    def history(self, **q):
        r = self.cl.get("/api/history", params=q)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def pages(self, **q):
        out, after = [], ""
        for _ in range(50):
            d = self.history(**q, after=after)
            out.append(d["rows"])
            after = d["next"]
            if not after:
                return out
        self.fail("no last page")


class PlexOnly(Base):
    def test_a_row_per_title_newest_first_and_only_watched_ones(self):
        self.serve({"own": [movie(10, 500), movie(11), movie(12, 900, viewOffset=1500000), episode(50, 700, e=4)]})
        d = self.history()
        self.assertEqual([r["rating_key"] for r in d["rows"]], ["12", "50", "10"])
        self.assertIsNone(d["next"])
        top, ep, _ = d["rows"]
        self.assertEqual((top["row_id"], top["percent"], top["removed"]), (None, 25, False))
        self.assertEqual((ep["title"], ep["label"], ep["poster"], ep["percent"]), ("Show 40", "S01E004 · Ep 50", "/api/poster/40", 100))

    def test_pages_miss_and_repeat_nothing_across_libraries(self):
        items = [movie(1000 + i, 90000 - 7 * i, sec="1" if i % 3 else "3") for i in range(60)] + \
                [episode(2000 + i, 89000 - 11 * i) for i in range(45)] + [movie(5000 + i) for i in range(30)]
        # Ties, too: a season marked watched at once has one time for every episode.
        items += [episode(3000 + i, 80000) for i in range(30)]
        self.serve({"own": items}, {"own": {"1": "movie", "2": "show", "3": "movie"}})
        pages = self.pages()
        got = [r["rating_key"] for p in pages for r in p]
        self.assertEqual(sorted(got), sorted(m["ratingKey"] for m in items if m.get("lastViewedAt")))
        ats = [r["at"] for p in pages for r in p]
        self.assertEqual(ats, sorted(ats, reverse=True))
        self.assertTrue(all(len(p) == 25 for p in pages[:-1]))
        self.assertEqual({r["media_type"] for p in self.pages(kind="movie") for r in p}, {"movie"})

    def test_search_is_by_title_and_show(self):
        self.serve({"own": [movie(10, 5, "Low Tide"), movie(11, 6, "Harbor"), episode(50, 7, show=41)]})
        self.assertEqual([r["rating_key"] for r in self.history(search="tide")["rows"]], ["10"])
        self.assertEqual([r["rating_key"] for r in self.history(search="show 41")["rows"]], ["50"])

    def test_another_account_sees_its_own_and_never_the_owners(self):
        plex = self.serve({"own": [movie(10, 500), movie(11, 600)], "friend": [movie(10, 50), movie(11)]})
        self.acct = FRIEND
        self.assertEqual([(r["rating_key"], r["at"]) for r in self.history()["rows"]], [("10", 50)])
        self.assertTrue(self.app.AC.may_see(FRIEND, "poster", 10))
        self.assertFalse(self.app.AC.may_see(FRIEND, "poster", 11))
        self.assertEqual({t for t, p, _q in plex.asked if p.endswith("/all")}, {"friend"})

    def test_an_account_with_no_access_of_its_own_gets_an_error_not_the_owners_history(self):
        plex = self.serve({"own": [movie(10, 500)]})
        self.acct = "333"
        r = self.cl.get("/api/history")
        self.assertGreaterEqual(r.status_code, 500)
        self.assertEqual([a for a in plex.asked if a[1].endswith("/all")], [])

    def test_plex_down_is_an_error(self):
        self.serve({"own": [movie(10, 500)]}).down = True
        self.assertGreaterEqual(self.cl.get("/api/history").status_code, 500)

    def test_bad_cursors(self):
        self.serve({"own": []})
        for bad in ("x", "1:2,3", "1:-4", "../1:2"):
            self.assertEqual(self.cl.get("/api/history", params={"after": bad}).status_code, 400, bad)

    def test_stop_point_and_tracks_are_the_accounts_own(self):
        media = lambda sel: [{"Part": [{"Stream": [{"id": 7, "streamType": 2, "selected": sel == 7}, {"id": 8, "streamType": 2, "selected": sel == 8}]}]}]
        self.serve({"own": [movie(10, 5, viewOffset=60000, Media=media(7))], "friend": [movie(10, 5, viewOffset=90000, Media=media(8))]})
        PX, item = self.app.PX, mock.Mock(rating_key="10")
        self.assertEqual((PX._resume(item, OWNER), PX._resume(item, FRIEND)), (60, 90))
        self.assertEqual((PX._own_tracks(OWNER, "10"), PX._own_tracks(FRIEND, "10")), (None, {"8"}))
        m = {"ratingKey": "10", "viewOffset": 60000, "duration": 6000000}
        self.assertEqual((PX._stop_at(OWNER, m), PX._stop_at(FRIEND, m)), (60, 90))
        self.assertIsNone(PX._own_tracks("333", "10"))

    def test_a_title_in_two_libraries_is_one_title(self):
        self.serve({"own": [movie(10, 5, guid="plex://movie/a"), movie(11, 5, guid="plex://movie/a", sec="3")]},
                   {"own": {"1": "movie", "3": "movie"}})
        self.assertEqual({r["title_key"] for r in self.history()["rows"]}, {"plex://movie/a"})      # the page folds them

    def test_a_link_from_when_tautulli_was_there_opens_the_title(self):
        self.serve({"own": [movie(10, 5), movie(12, sec="3")], "friend": [movie(10)]}, {"own": {"1": "movie"}, "friend": {"1": "movie"}})
        self.acct = FRIEND
        with mock.patch.object(self.app.c, "inspect_library", return_value="opened"):
            self.assertEqual(self.app.PX._get_item(FRIEND, row_id=1, rating_key=10), "opened")
            with self.assertRaises(LA.NotVisible):
                self.app.PX._get_item(FRIEND, row_id=2, rating_key=12)

    def test_another_accounts_seasons_come_from_its_own_plex_state(self):
        season = lambda n, seen: {"ratingKey": str(400 + n), "type": "season", "title": f"Season {n}", "index": n, "leafCount": 10,
                                  "viewedLeafCount": seen, "sec": "2"}
        self.serve({"own": [season(1, 0), season(2, 0)], "friend": [season(1, 10), season(2, 5)]})
        from web import api_library as AL
        got = AL._account_seasons(FRIEND, 40, [season(1, 0), season(2, 0)])
        self.assertEqual([s["viewedLeafCount"] for s in got], [10, 5])
        self.assertEqual(AL._default_season(got), 2)

    def test_half_set_up_tautulli_is_said(self):
        self.serve({"own": [movie(10, 500)]})
        with mock.patch.object(CFG, "TAUTULLI_URL", "http://taut"):
            r = self.cl.get("/api/history")
        self.assertEqual(r.status_code, 503)
        self.assertIn("TAUTULLI_API_KEY", r.json()["error"])


class Replaced(Base):
    """With Tautulli: plays of an item number that's gone."""
    tautulli = True

    def play(self, *rows):
        self.rows = [{"date": 1000 - i, "percent_complete": 100, **r} for i, r in enumerate(rows)]

        def call(cmd, **kw):
            self.assertEqual(cmd, "get_history")
            got = [r for r in self.rows if kw.get("media_type") in (None, r["media_type"])
                   and str(kw.get("rating_key") or r["rating_key"]) == str(r["rating_key"])]
            return {"data": got, "recordsFiltered": len(got)}
        p = mock.patch.object(MS.tautulli, "call", side_effect=call)
        p.start()
        self.addCleanup(p.stop)

    MOVIE = {"row_id": 1, "rating_key": 9, "media_type": "movie", "title": "Movie 9", "year": 2019, "guid": "plex://movie/abc"}
    EP = {"row_id": 2, "rating_key": 49, "media_type": "episode", "title": "Old name", "grandparent_title": "Show 40",
          "grandparent_rating_key": 39, "parent_media_index": 1, "media_index": 4, "guid": "plex://episode/abc"}

    SHOW = {"ratingKey": "40", "type": "show", "title": "Show 40", "guid": "plex://show/s", "sec": "2", "Guid": [{"id": "tvdb://1"}]}

    def row(self):
        rows = self.history()["rows"]
        self.assertEqual(len(rows), 1)
        return rows[0]

    def test_a_replaced_movie_points_at_the_copy_there_now(self):
        self.serve({"own": [movie(10, title="Movie 9", guid="plex://movie/abc"), movie(11)]})
        self.play(self.MOVIE)
        r = self.row()
        self.assertEqual((r["removed"], r["poster"], r["title_key"]), (False, "/api/poster/10", "plex://movie/abc"))
        self.assertEqual((r["row_id"], r["rating_key"]), (1, 9))        # the play itself stays as it was
        with mock.patch.object(self.app.c, "inspect", return_value="opened") as op:
            self.assertEqual(self.app.PX._get_item(OWNER, row_id=1, rating_key=9), "opened")
        op.assert_called_once_with(1, "10")

    def test_a_replaced_episode_and_one_with_an_old_agents_id(self):
        eps = [episode(60, e=4, guid="plex://episode/abc"), episode(61, e=5)]
        self.serve({"own": eps}, shows=[self.SHOW])
        self.play(self.EP)
        self.assertEqual((self.row()["removed"], self.row()["poster"]), (False, "/api/poster/40"))
        self.play({**self.EP, "rating_key": 48, "guid": "com.plexapp.agents.thetvdb://1/1/4?lang=en"})
        self.assertEqual((self.row()["removed"], self.row()["title_key"]), (False, "plex://episode/abc"))

    def test_names_that_dont_settle_it_stay_removed(self):
        old = {"guid": "com.plexapp.agents.imdb://tt1?lang=en"}
        two = [movie(10, title="Movie 9"), movie(11, title="Movie 9")]             # two films, one name and year
        self.serve({"own": two})
        self.play({**self.MOVIE, **old})
        self.assertTrue(self.row()["removed"])
        self.serve({"own": [movie(10, title="Movie 90"), movie(12, title="Movie 9", year=1980)]})
        self.assertTrue(self.row()["removed"])
        # The remake of a show: same name, season and episode, another show.
        self.serve({"own": [episode(60, e=4)]}, shows=[self.SHOW])
        self.play({**self.EP, "guid": "com.plexapp.agents.thetvdb://2/1/4?lang=en"})
        self.assertTrue(self.row()["removed"])

    def test_another_id_of_the_same_kind_is_another_title(self):
        """The original deleted, a remake of the same name there."""
        self.serve({"own": [episode(60, e=4), movie(10, title="Movie 9")]}, shows=[self.SHOW])
        self.play(self.EP)
        self.assertTrue(self.row()["removed"])
        self.assertEqual(self.app.PX._now_at(OWNER, 2, 49), 49)
        self.play(self.MOVIE)
        self.assertTrue(self.row()["removed"])

    def test_no_number_in_the_old_id_needs_the_air_date(self):
        self.serve({"own": [episode(60, e=4, originallyAvailableAt="2021-02-03")]}, shows=[self.SHOW])
        for n, (aired, gone) in enumerate((("2021-02-03", False), ("2001-02-03", True), ("", True))):
            self.play({**self.EP, "rating_key": 100 + n, "guid": "com.plexapp.agents.hama://anidb-9/1/4", "originally_available_at": aired})
            self.assertEqual(self.row()["removed"], gone, aired)

    def test_old_ids_are_compared_whole(self):
        g = "com.plexapp.agents.thetvdb://121"
        self.assertTrue(MS.plex._says(g + "/1/4?lang=en", {"guid": g + "?lang=en"}))
        self.assertFalse(MS.plex._says(g + "/1/4?lang=en", {"guid": g + "39?lang=en"}))

    def test_a_film_the_old_id_names(self):
        g = lambda n: [{"id": f"imdb://tt{n}"}]
        self.serve({"own": [movie(10, title="Movie 9", Guid=g(1)), movie(11, title="Movie 9", Guid=g(2))]})
        self.play({**self.MOVIE, "guid": "com.plexapp.agents.imdb://tt2?lang=en"})
        self.assertEqual(self.row()["poster"], "/api/poster/11")
        self.play({**self.MOVIE, "rating_key": 8, "guid": "com.plexapp.agents.imdb://tt3?lang=en"})
        self.assertTrue(self.row()["removed"])

    def test_a_copy_hidden_from_the_account_stays_removed(self):
        self.serve({"own": [movie(10, guid="plex://movie/abc")], "friend": []})
        self.play(self.MOVIE)
        self.acct = FRIEND
        self.assertTrue(self.row()["removed"])
        self.assertFalse(self.app.AC.may_see(FRIEND, "poster", 10))

    def test_a_404_from_something_in_front_of_plex_greys_nothing(self):
        plex = self.serve({"own": []})
        self.play(self.MOVIE)
        plex.answer = lambda *a: None
        self.assertFalse(self.row()["removed"])

    def test_a_page_of_gone_plays_asks_little(self):
        plex = self.serve({"own": [episode(500 + i, e=i) for i in range(1, 26)]}, shows=[self.SHOW])
        self.play(*({**self.EP, "row_id": i, "rating_key": 100 + i, "media_index": i, "guid": f"com.plexapp.agents.thetvdb://1/1/{i}?lang=en"}
                    for i in range(1, 26)))
        self.assertEqual([r["removed"] for r in self.history()["rows"]], [False] * 25)
        self.assertLessEqual(len(plex.asked), 32)          # one each by ID, the show and its episodes once
        n = len(plex.asked)
        self.history()
        self.assertLessEqual(len(plex.asked) - n, 3)

    def test_a_failing_plex_isnt_asked_again_for_a_minute(self):
        from web import replaced as RL
        self.serve({"own": []})
        with mock.patch.object(MS, "copies", side_effect=OSError("slow")) as ask:
            RL.current(OWNER, [{**self.MOVIE, "rating_key": i} for i in range(100, 125)])
            n = ask.call_count
            self.assertLessEqual(n, 6)
            RL.current(OWNER, [self.MOVIE])
            self.assertEqual(ask.call_count, n)
            RL.current(OWNER, [self.MOVIE], now=True)            # but one being opened is
            self.assertEqual(ask.call_count, n + 1)

    def test_a_copy_in_a_library_not_shared_stays_removed(self):
        v = [movie(10, guid="plex://movie/abc", sec="3")]
        self.serve({"own": v, "friend": v}, {"own": {"1": "movie", "3": "movie"}, "friend": {"1": "movie"}})
        self.play(self.MOVIE)
        self.assertFalse(self.row()["removed"])
        self.acct = FRIEND
        self.assertTrue(self.row()["removed"])
        self.assertFalse(self.app.AC.may_see(FRIEND, "poster", 10))
        self.assertEqual(self.app.PX._now_at(FRIEND, 1, 9), 9)

    def test_plex_failing_is_not_remembered_as_none(self):
        from web import replaced as RL
        plex = self.serve({"own": [movie(10, guid="plex://movie/abc")]})
        plex.down = True
        self.assertEqual(RL.current(OWNER, [self.MOVIE]), {})
        plex.down = False
        self.assertEqual(RL.current(OWNER, [self.MOVIE], now=True)["9"]["ratingKey"], "10")

    def test_plays_whose_item_is_there_ask_nothing_more(self):
        plex = self.serve({"own": [movie(9, guid="plex://movie/abc")]})
        self.play(self.MOVIE)
        self.assertEqual((self.row()["title_key"], self.row()["removed"]), ("plex://movie/abc", False))
        self.assertEqual([p for _t, p, _q in plex.asked if p.endswith("/all")], [])


class Marks(Base):
    """Seen marks and open reports once the file behind them is replaced."""
    SHOW = {"ratingKey": "40", "type": "show", "title": "Show 40", "guid": "plex://show/s", "sec": "2"}

    def setUp(self):
        import itemids
        import reports
        import seen
        self.ID, self.RP, self.SN = itemids, reports, seen
        con = seen._connect()
        for t in ("seen_marks", "item_ids", "item_moves"):
            itemids.connect().close()
            con.execute(f"DELETE FROM {t}")
        con.commit()
        con.close()
        seen.forget_cached()
        con = self.app.IX.open_index()
        con.execute("DELETE FROM reports")
        con.close()

    def mark(self, rk, level, on=True, **kw):
        r = self.cl.put("/api/seen", json={"rating_key": str(rk), "level": level, "on": on, **kw}, headers={"X-Media-Clips": "1"})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def swap(self, plex, items):
        """The library after an upgrade; nothing remembered from before."""
        plex.views["own"] = items
        self.app.PX._md_cache.clear()

    def test_a_mark_covers_the_new_copy_at_once_and_moves(self):
        from web import replaced as RL
        new = movie(10, guid="plex://movie/a")
        plex = self.serve({"own": [movie(9, guid="plex://movie/a"), movie(8)]})
        self.mark(9, "movie")
        self.swap(plex, [new, movie(8)])
        self.assertEqual(self.SN.marks(OWNER).how(new), "item")
        self.assertIsNone(self.SN.marks(OWNER).how(movie(8)))
        self.assertTrue(self.cl.get("/api/seen/state", params={"rating_key": "10"}).json()["item"])
        self.assertEqual([m["rating_key"] for m in self.cl.get("/api/seen").json()["marks"]], ["10"])
        self.assertEqual(self.SN.keys(), {"10"})
        self.assertEqual(RL.follow(), 0)

    def test_unmarking_the_new_copy_before_it_moved(self):
        new = movie(10, guid="plex://movie/a")
        plex = self.serve({"own": [movie(9, guid="plex://movie/a")]})
        self.mark(9, "movie")
        self.swap(plex, [new])
        self.assertFalse(self.mark(10, "movie", on=False, item_key="10")["seen"]["item"])
        self.assertIsNone(self.SN.marks(OWNER).how(new))
        self.assertEqual(self.SN.keys(), set())

    def test_a_whole_show_added_again(self):
        old = {**self.SHOW, "ratingKey": "39"}
        plex = self.serve({"own": [old]})
        self.mark(39, "through", season=1, index=3)
        self.swap(plex, [self.SHOW])
        ep = lambda n: {**episode(60 + n, e=n), "grandparentGuid": "plex://show/s"}
        self.assertEqual([self.SN.marks(OWNER).how(ep(n)) for n in (3, 4)], ["through", None])
        plex.shows = [self.SHOW]
        self.assertEqual([(m["rating_key"], m["level"]) for m in self.cl.get("/api/seen").json()["marks"]], [("40", "through")])

    def test_a_newer_choice_on_the_new_copy_is_kept(self):
        from web import replaced as RL
        plex = self.serve({"own": [{**self.SHOW, "ratingKey": "39"}]})
        self.mark(39, "through", season=3, index=6)
        self.swap(plex, [self.SHOW])
        plex.shows = [self.SHOW]
        self.mark(40, "through", season=1, index=2)
        RL.follow()
        ep = {**episode(60, s=2, e=5), "grandparentGuid": "plex://show/s"}
        self.assertIsNone(self.SN.marks(OWNER).how(ep))               # not brought back by the old mark
        self.assertEqual(self.SN.keys(), {"40"})
        # The same with the move alone, both rows there.
        self.SN.set_mark(FRIEND, "39", "through", season=3, index=6)
        self.SN.set_mark(FRIEND, "40", "through", season=1, index=2)
        self.SN.rekey("39", "40")
        self.assertIsNone(self.SN.marks(FRIEND).how(ep))

    def test_unmarking_a_title_marked_in_two_libraries(self):
        two = [movie(10, guid="plex://movie/a"), movie(11, guid="plex://movie/a", sec="3")]
        self.serve({"own": two}, {"own": {"1": "movie", "3": "movie"}})
        self.SN.set_mark(OWNER, "10", "movie")                         # as 1.0 kept them: one each
        self.SN.set_mark(OWNER, "11", "movie")
        self.ID.remember([{**m, "librarySectionID": m["sec"]} for m in two])
        self.mark(10, "movie", on=False)
        self.assertEqual([self.SN.marks(OWNER).how(m) for m in two], [None, None])

    def test_a_file_missing_for_now_stays_in_its_library(self):
        from web import replaced as RL
        hd, uhd = movie(10, guid="plex://movie/a"), movie(11, guid="plex://movie/a", sec="3")
        plex = self.serve({"own": [hd, uhd]}, {"own": {"1": "movie", "3": "movie"}})
        self.mark(10, "movie")
        with mock.patch.object(self.app.PX, "_file_gone", lambda m: str(m["ratingKey"]) == "10"):
            self.assertEqual(RL.follow(), 0)
            RL._no_copy.clear()
            self.swap(plex, [hd, uhd, movie(12, guid="plex://movie/a")])
            self.assertEqual(RL.follow(), 1)                           # the upgrade, in its own library
        self.assertEqual(self.SN.keys(), {"12"})

    def test_titles_gone_for_good_arent_looked_for_every_time(self):
        from web import replaced as RL
        plex = self.serve({"own": [movie(9, guid="plex://movie/a")]})
        self.mark(9, "movie")
        self.swap(plex, [])
        RL.follow()
        n = len(plex.asked)
        RL.follow()
        self.assertEqual([p for _t, p, _q in plex.asked[n:] if p.endswith("/all")], [])

    def test_marks_from_before_get_their_id_while_the_item_is_there(self):
        from web import replaced as RL
        plex = self.serve({"own": [movie(9, guid="plex://movie/a")]})
        self.SN.set_mark(FRIEND, "9", "movie")            # as an older version stored it
        self.assertEqual(RL.follow(), 0)
        self.swap(plex, [movie(10, guid="plex://movie/a")])
        self.assertEqual(self.SN.marks(FRIEND).how(movie(10, guid="plex://movie/a")), "item")
        self.assertEqual(RL.follow(), 1)

    def test_ids_that_arent_the_titles_cover_nothing(self):
        plex = self.serve({"own": [movie(9, guid="local://9")]})
        self.mark(9, "movie")
        self.swap(plex, [movie(10, guid="local://9")])
        self.assertIsNone(self.SN.marks(OWNER).how(movie(10, guid="local://9")))
        self.assertIsNone(self.SN.marks(OWNER).how({"ratingKey": "11", "type": "movie"}))

    def test_an_outage_moves_nothing(self):
        from web import replaced as RL
        plex = self.serve({"own": [movie(9, guid="plex://movie/a")]})
        self.mark(9, "movie")
        plex.down = True
        self.app.PX._md_cache.clear()
        self.assertEqual(RL.follow_quietly(), 0)
        with self.assertRaises(Exception):
            RL.follow()
        plex.down, plex.answer = False, lambda *a: None           # a proxy's 404 for everything
        self.assertEqual(RL.follow_quietly(), 0)
        self.assertEqual(self.SN.keys(), {"9"})

    def test_a_report_moves_and_drops_the_old_files_track(self):
        file = lambda p: [{"Part": [{"file": p}]}]
        plex = self.serve({"own": [movie(9, guid="plex://movie/a", Media=file("/m/old.mkv"))]})
        r = self.cl.post("/api/index/report", json={"rating_key": "9", "stream_id": "3", "reason": "wrong_film", "at_ms": 5000},
                         headers={"X-Media-Clips": "1"})
        self.assertEqual(r.status_code, 200, r.text)
        rows = lambda: self.cl.get("/api/admin/index/reports").json()["rows"]
        self.assertEqual([(x["rating_key"], x["stream_id"], x["replaced"]) for x in rows()], [("9", "3", False)])
        self.swap(plex, [movie(10, guid="plex://movie/a", Media=file("/m/new.mkv"))])
        (x,) = rows()
        self.assertEqual((x["rating_key"], x["file"], x["stream_id"], x["replaced"], x["at_ms"]), ("10", "new.mkv", None, True, 5000))
        (x,) = rows()
        self.assertTrue(x["replaced"])


if __name__ == "__main__":
    unittest.main()
