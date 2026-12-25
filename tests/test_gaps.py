"""/admin's gaps grouped by show: reasons, grouping, search, back-fill."""
import unittest

import index_db as IX
import indexer as X
import worker as W


def add(con, path, state="no_text", note="no subtitles", rk=None, lab=None, lang="eng"):
    lab = lab or {"kind": None, "show_key": None, "show_title": None, "title": None}
    con.execute("INSERT INTO files (path, language, mtime_ns, rating_key, state, ingest_version, note, done_at,"
                " kind, show_key, show_title, title) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (path, lang, 1, rk, state, 1, note, 0, lab["kind"], lab["show_key"], lab["show_title"], lab["title"]))


def ep(show_key, show, s, e, title=""):
    return X.labels_plex({"type": "episode", "grandparentRatingKey": show_key, "grandparentTitle": show,
                          "parentIndex": s, "index": e, "title": title})


def movie(title, year=None):
    return X.labels_plex({"type": "movie", "title": title, "year": year})


class ReasonTest(unittest.TestCase):
    def test_reasons(self):
        r = W.gap_reason
        self.assertEqual(r("error", "anything"), "error")
        self.assertEqual(r("no_text", "no subtitles"), "none")
        self.assertEqual(r("no_text", "no subtitles; OCR: no image subtitle track it can read"), "none")
        self.assertEqual(r("no_text", "image subtitles only (pgs)"), "pgs")
        self.assertEqual(r("no_text", "image subtitles only (vobsub); OCR: no image subtitle track it can read"), "vobsub")
        self.assertEqual(r("no_text", "image subtitles only (dvd_subtitle)"), "vobsub")
        self.assertEqual(r("no_text", "text subtitles only in fre, spa"), "language")
        self.assertEqual(r("no_text", "track 3 (English): commentary (title); track 4 (?): commentary (title)"),
                         "commentary")
        self.assertEqual(r("no_text", "track 3 (Signs): only 9 dialogue lines (0.4/min): signs, songs or forced"),
                         "forced")
        self.assertEqual(r("no_text", "track 3 (?): empty subtitle track"), "empty")
        self.assertEqual(r("no_text", "track 5 (English): pgs; OCR: no dialogue in the image subtitles"), "ocr")
        self.assertEqual(r("no_text", "image subtitles only (vobsub); OCR: no PGS or VobSub track it can read"), "vobsub")
        self.assertEqual(r("no_text", "no readable subtitles"), "other")
        self.assertEqual(r("no_text", None), "other")


class LabelsTest(unittest.TestCase):
    def test_from_both_sources(self):
        self.assertEqual(ep("7", "Vashti", 1, 3, "Low Tide"),
                         {"kind": "episode", "show_key": "7", "show_title": "Vashti", "title": "S01E03 · Low Tide"})
        self.assertEqual(movie("Saltmarsh", 2021)["title"], "Saltmarsh (2021)")
        self.assertEqual(X.labels_tautulli({"media_type": "episode", "grandparent_rating_key": 7,
                                            "grandparent_title": "Vashti", "parent_media_index": "2",
                                            "media_index": "10", "title": "Shore Road"})["title"], "S02E10 · Shore Road")
        self.assertEqual(X.labels_tautulli({"media_type": "movie", "title": "Harrow"})["title"], "Harrow")
        self.assertIsNone(X.labels_plex({"type": "clip"})["kind"])


class GapsTest(unittest.TestCase):
    def setUp(self):
        self.con = IX.open_index(":memory:")
        c = self.con
        add(c, "/s/a1.mkv", rk="11", lab=ep("1", "The Ember Line", 5, 10, "Echo Point"))
        add(c, "/s/a2.mkv", note="image subtitles only (pgs)", rk="12", lab=ep("1", "The Ember Line", 5, 2))
        add(c, "/s/b1.mkv", note="image subtitles only (vobsub)", rk="21", lab=ep("2", "Coral Bay", 1, 3))
        add(c, "/m/harrow.mkv", state="error", note="ffmpeg died", rk="31", lab=movie("Harrow", 1995))
        add(c, "/m/old.mkv", rk="41")                                       # not named yet
        add(c, "/m/gone.mkv", rk="51", lab=X.GONE)
        add(c, "/s/ok.mkv", state="indexed", note=None, rk="61", lab=ep("1", "The Ember Line", 5, 1))
        add(c, "/s/fr.mkv", rk="71", lab=ep("1", "The Ember Line", 5, 3), lang="fre")   # other language: not listed

    def test_grouped_by_show_sorted_by_title(self):
        d = W.gaps(self.con)
        self.assertEqual((d["files"], d["total"]), (6, 5))
        types = [(e["type"], e.get("title") or e.get("file")) for e in d["rows"]]
        self.assertEqual(types, [("show", "Coral Bay"), ("show", "The Ember Line"), ("item", "gone.mkv"),
                                 ("item", "Harrow (1995)"), ("item", "old.mkv")])
        exp = d["rows"][1]
        self.assertEqual((exp["count"], exp["reasons"]), (2, {"none": 1, "pgs": 1}))
        self.assertEqual(d["reasons"], {"none": 3, "pgs": 1, "vobsub": 1, "error": 1})
        self.assertEqual(d["labelling"], 1)

    def test_show_rows_in_episode_order(self):
        d = W.gaps(self.con, show="1")
        self.assertEqual([r["title"] for r in d["rows"]], ["S05E02", "S05E10 · Echo Point"])

    def test_search_matches_show_episode_and_file(self):
        self.assertEqual([e["title"] for e in W.gaps(self.con, q="ember")["rows"]], ["The Ember Line"])
        d = W.gaps(self.con, q="echo")
        self.assertEqual((d["rows"][0]["count"], d["files"]), (1, 1))
        self.assertEqual([e["file"] for e in W.gaps(self.con, q="OLD.mkv")["rows"]], ["old.mkv"])
        self.assertEqual(W.gaps(self.con, q="zzz")["rows"], [])

    def test_reason_narrows_but_chips_keep_their_counts(self):
        d = W.gaps(self.con, reason="vobsub")
        self.assertEqual([e["title"] for e in d["rows"]], ["Coral Bay"])
        self.assertEqual(d["reasons"]["none"], 3)
        d = W.gaps(self.con, q="ember", reason="pgs")
        self.assertEqual((d["rows"][0]["count"], d["reasons"]), (1, {"none": 1, "pgs": 1}))

    def test_type_narrows_and_counts_follow(self):
        # Movies · Shows: shows count as one entry each.
        d = W.gaps(self.con)
        self.assertEqual(d["types"], {"all": 5, "movie": 1, "show": 2})
        d = W.gaps(self.con, type="movie")
        self.assertEqual([e["title"] for e in d["rows"]], ["Harrow (1995)"])
        self.assertEqual((d["reasons"], d["types"]["show"]), ({"error": 1}, 2))   # reasons follow the type
        d = W.gaps(self.con, type="show")
        self.assertEqual(([e["title"] for e in d["rows"]], d["files"]), (["Coral Bay", "The Ember Line"], 3))
        self.assertEqual(d["reasons"], {"none": 1, "pgs": 1, "vobsub": 1})
        d = W.gaps(self.con, reason="none")                                       # types follow the reason
        self.assertEqual(d["types"], {"all": 3, "movie": 0, "show": 1})
        self.assertEqual(W.gaps(self.con, show="1", type="show")["total"], 2)

    def test_paged(self):
        d = W.gaps(self.con, offset=4, limit=2)
        self.assertEqual((d["total"], len(d["rows"])), (5, 1))


class BackfillTest(unittest.TestCase):
    def setUp(self):
        self.con = IX.open_index(":memory:")
        add(self.con, "/a.mkv", rk="1")
        add(self.con, "/b.mkv", rk="2")
        add(self.con, "/c.mkv", rk="3", state="indexed", note=None)
        add(self.con, "/d.mkv", rk=None)
        self.calls = []

    def fetch(self, keys):
        self.calls.append(keys)
        md = {"1": {"ratingKey": "1", "type": "episode", "grandparentRatingKey": "9", "grandparentTitle": "Vashti",
                    "parentIndex": 1, "index": 1, "title": "Shore"},
              "3": {"ratingKey": "3", "type": "movie", "title": "Harrow", "year": 1995}}
        return [md[k] for k in keys if k in md]

    def kinds(self):
        return dict(self.con.execute("SELECT path, coalesce(kind, '-') FROM files").fetchall())

    def test_names_gaps_first_then_indexed_and_marks_gone(self):
        self.assertEqual(W.backfill_labels(self.con, self.fetch, want="eng"), 3)
        self.assertEqual(self.kinds(), {"/a.mkv": "episode", "/b.mkv": "gone", "/c.mkv": "movie", "/d.mkv": "-"})
        self.assertEqual(self.calls, [["1", "2"], ["3"]])
        self.assertEqual(W.backfill_labels(self.con, self.fetch, want="eng"), 0)   # once

    def test_failed_call_leaves_rows_for_next_try(self):
        def boom(keys):
            raise RuntimeError("server down")
        with self.assertRaises(RuntimeError):
            W.backfill_labels(self.con, boom, want="eng")
        self.assertEqual(set(self.kinds().values()), {"-"})


class MigrationTest(unittest.TestCase):
    def test_schema_9_columns(self):
        con = IX.open_index(":memory:")
        cols = {r[1] for r in con.execute("PRAGMA table_info(files)")}
        self.assertTrue({"kind", "show_key", "show_title", "title"} <= cols)
        self.assertEqual(IX.version(con), IX.LATEST)


if __name__ == "__main__":
    unittest.main()
