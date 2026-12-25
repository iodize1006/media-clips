"""Matching scripts to audio tracks by listening (listen.py): what a run
writes, how matches merge with labels and the rules, layouts and
re-listens, and the worker's matching pass (Whisper faked).
Run: python3 tools/run_tests.py test_listen"""
import os
import time
import errno
import shutil
import tempfile
import subprocess
import threading
import unittest
from unittest import mock

import index_db as IX
import indexer as X
import clipper as c
import listen as L
import worker as W
from test_dub_scripts import item, streams
from test_ingest import ass, dialogue


def db():
    return IX.open_index(":memory:")


def media(con, path, rk, show, sid, script, lines=(), mid=None, season=1, ep=1, mtime=1):
    cur = con.execute(
        "INSERT INTO media (rating_key, kind, show_key, season_index, episode_index, title, path, mtime_ns,"
        " stream_id, language, source, indexed_at, script) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'eng', 'text', 0, ?)",
        (rk, "episode" if show else "movie", show, season, ep, "t", path, mtime, sid, script))
    IX.insert_lines(con, cur.lastrowid, list(lines))
    return cur.lastrowid


class ScriptRows(unittest.TestCase):
    def test_pair_and_translation_when_every_track_decided(self):
        dec = {0: ("pair", 10), 1: ("none", None)}
        m = {0: {10: 0.9, 11: 0.1}, 1: {10: 0.2, 11: 0.1}}
        self.assertEqual(L.script_rows(dec, m, [10, 11]), {10: ("dub", [0]), 11: ("translation", [])})

    def test_unclear_track_leaves_unpaired_scripts_alone(self):
        dec = {0: ("pair", 10), 1: ("unclear", None)}
        m = {0: {10: 0.9, 11: 0.1}, 1: {10: 0.2, 11: 0.5}}
        self.assertEqual(L.script_rows(dec, m, [10, 11]), {10: ("dub", [0])})

    def test_same_dub_two_tracks_best_first(self):
        dec = {0: ("pair", 10), 1: ("pair", 10)}
        m = {0: {10: 0.88}, 1: {10: 0.91}}
        self.assertEqual(L.script_rows(dec, m, [10]), {10: ("dub", [1, 0])})

    def test_all_translations(self):
        self.assertEqual(L.script_rows({0: ("none", None)}, {0: {10: 0.1}}, [10]), {10: ("translation", [])})


class Outcome(unittest.TestCase):
    def res(self, dec, m, ids=(10, 11)):
        return {"scripts": [{"id": i} for i in ids], "decided": dec, "matrix": m}

    def test_paired(self):
        v, rows = L.outcome(self.res({0: ("pair", 10)}, {0: {10: 0.9, 11: 0.1}}), {10: "s10", 11: "s11"})
        self.assertEqual(v, "paired")
        self.assertEqual(rows, {"s10": ("dub", [0], 0.9), "s11": ("translation", [], 0.1)})

    def test_translation_and_unclear(self):
        self.assertEqual(L.outcome(self.res({0: ("none", None)}, {0: {10: 0.1, 11: 0.2}}), {10: "a", 11: "b"})[0],
                         "translation")
        v, rows = L.outcome(self.res({0: ("unclear", None)}, {0: {10: 0.55, 11: 0.1}}), {10: "a", 11: "b"})
        self.assertEqual((v, rows), ("unclear", {}))

    def test_unreadable_track_means_no_translation(self):
        # Two English dubs, one ffmpeg can't decode: the other script may be its words.
        res = self.res({0: ("pair", 10)}, {0: {10: 0.9, 11: 0.1}})
        res["unreadable"] = [1]
        self.assertEqual(L.outcome(res, {10: "a", 11: "b"}), ("paired", {"a": ("dub", [0], 0.9)}))
        res = self.res({0: ("none", None)}, {0: {10: 0.1, 11: 0.1}})
        res["unreadable"] = [1]
        self.assertEqual(L.outcome(res, {10: "a", 11: "b"}), ("unclear", {}))

    def test_script_without_a_sig_is_left_out(self):
        v, rows = L.outcome(self.res({0: ("pair", 10)}, {0: {10: 0.9, 11: 0.1}}), {10: "s10"})
        self.assertEqual(list(rows), ["s10"])


class Layouts(unittest.TestCase):
    def test_audio_key_both_listings(self):
        plex = [{"streamType": 1}, {"streamType": 2, "languageCode": "jpn", "channels": 2},
                {"streamType": 2, "languageCode": "eng", "channels": 6}]
        taut = [{"type": "1"}, {"type": "2", "audio_language_code": "jpn", "audio_channels": "2"},
                {"type": "2", "audio_language_code": "eng", "audio_channels": "6"}]
        self.assertEqual(L.audio_key(plex), "jpn:2;eng:6")
        self.assertEqual(L.audio_key(taut), "jpn:2;eng:6")

    def test_layout_from_streams(self):
        s = [{"streamType": 1}, {"streamType": 2, "languageCode": "jpn", "channels": 2, "codec": "aac"},
             {"streamType": 2, "languageCode": "eng", "channels": 6, "codec": "eac3", "title": "English  Dub"},
             {"streamType": 3, "languageCode": "eng", "codec": "ass", "title": "Full"},
             {"streamType": 3, "languageCode": "eng", "codec": "srt", "key": "/x"}]
        self.assertEqual(L.layout_of(s), "v2 A[jpn:2;eng:6] S[0:in:eng:ass:Full:0;1:ext:eng:srt::0]")

    def test_layout_ignores_what_doesnt_change_a_listen(self):
        # Audio titles and codecs, other languages' subtitles (bar their
        # place): counting them split one library into 1,260 layouts.
        a = [{"streamType": 2, "languageCode": "eng", "channels": 6, "codec": "eac3", "title": "Main"},
             {"streamType": 3, "languageCode": "spa", "codec": "srt", "title": "Latino"},
             {"streamType": 3, "languageCode": "eng", "codec": "ass", "title": "Full"}]
        b = [{"streamType": 2, "languageCode": "eng", "channels": 6, "codec": "truehd", "title": "Atmos"},
             {"streamType": 3, "languageCode": "fre", "codec": "pgs", "title": ""},
             {"streamType": 3, "languageCode": "eng", "codec": "ass", "title": "Full"}]
        self.assertEqual(L.layout_of(a), L.layout_of(b))
        self.assertNotEqual(L.layout_of(a), L.layout_of(a[:1] + a[2:]))     # the English track moved

    def test_no_english_audio_isnt_queued(self):
        con = db()
        self.addCleanup(con.close)
        media(con, "/m/jp.mkv", "1", None, "3", "translation")
        media(con, "/m/dub.mkv", "2", None, "3", "translation")
        L.fill_layouts(con, lambda keys: {"1": [{"streamType": 2, "languageCode": "jpn", "channels": 2}],
                                          "2": [{"streamType": 2, "languageCode": "jpn", "channels": 2},
                                                {"streamType": 2, "languageCode": "eng", "channels": 2}]})
        self.assertEqual([sc for sc, _, _ in L.pending(con)], ["2"])
        v = L.view(con)
        self.assertEqual((v["total"], v["layouts_pending"]), (1, 0))

    def test_view_counts_shows_movies_and_files(self):
        # The card speaks in shows and movies (a show is done once
        # every layout in it is), and each verdict counts its files.
        con = db()
        self.addCleanup(con.close)
        for n, rk in enumerate(("101", "102", "103"), 1):
            media(con, f"/m/e{n}.mkv", rk, "500", str(n), "translation", ep=n)
        media(con, "/m/movie.mkv", "900", None, "9", "dub")
        same = [{"streamType": 2, "languageCode": "jpn"}, {"streamType": 2, "languageCode": "eng"}]
        lay = {"101": same, "102": same, "103": same + [{"streamType": 3, "codec": "pgs"}], "900": same}
        seen = []
        L.fill_layouts(con, lambda keys: {k: lay[k] for k in keys}, on_todo=seen.append)
        self.assertEqual(seen, [4])
        L.fill_layouts(con, lambda keys: {k: lay[k] for k in keys}, on_todo=seen.append)
        self.assertEqual(seen, [4])                                 # nothing to look up: not called
        v = L.view(con)
        self.assertEqual((v["titles"], v["titles_done"], v["total"]), (2, 0, 3))
        p = L.pending(con)
        L.record(con, "500", p[0][1], "paired", {}, "m")
        v = L.view(con)
        self.assertEqual((v["titles_done"], v["files"]["paired"]), (0, 2))   # the show's other layout is open
        L.record(con, "500", p[1][1], "translation", {}, "m")
        L.record(con, "900", p[2][1], "skipped", {}, "m")
        v = L.view(con)
        self.assertEqual((v["titles_done"], v["files"]["translation"], v["files"]["skipped"]), (2, 1, 1))
        self.assertEqual(v["counts"]["paired"], 1)                  # layouts still counted for the time left

    def test_problems_and_one_retry_for_errors(self):
        # Unclear and Can't read listed with a reason; a failed listen is
        # listened to once more, a second failure stands.
        con = db()
        self.addCleanup(con.close)
        media(con, "/m/a.mkv", "1", None, "1", "dub")
        media(con, "/m/b.mkv", "2", None, "2", "dub")
        media(con, "/m/c.mkv", "3", None, "3", "dub")
        eng = [{"streamType": 2, "languageCode": "eng", "channels": 2}]
        L.fill_layouts(con, lambda keys: {k: eng for k in keys})
        (s1, l1, _), (s2, l2, _), (s3, l3, _) = L.pending(con)
        L.record(con, s1, l1, "unclear", {}, "m", "/m/a.mkv", "audio 1: 0.55, 0.52")
        L.record(con, s2, l2, "unreadable", {}, "m", None, "audio can't be read")
        L.record(con, s3, l3, "unclear", {}, "m", None, L.error_note(con, s3, l3, "RuntimeError: boom"))
        self.assertEqual([s for s, _, _ in L.pending(con)], [s3])            # failed once: again
        got = {p["file"]: (p["verdict"], p["reason"], p["rating_key"]) for p in L.view(con)["problems"]}
        self.assertEqual(got["a.mkv"], ("unclear", "Close call: no script clearly matched the audio", "1"))
        self.assertEqual(got["b.mkv"], ("unreadable", "Audio can't be read", "2"))
        self.assertEqual(got["c.mkv"][1], "Listening failed, tried once more: RuntimeError: boom")
        L.record(con, s3, l3, "unclear", {}, "m", None, L.error_note(con, s3, l3, "RuntimeError: boom"))
        self.assertEqual(L.pending(con), [])                                   # failed twice: stands
        got = {p["file"]: p["reason"] for p in L.view(con)["problems"]}
        self.assertEqual(got["c.mkv"], "Listening failed twice: RuntimeError: boom")

    def test_old_layouts_looked_up_again(self):
        con = db()
        self.addCleanup(con.close)
        media(con, "/m/a.mkv", "1", None, "3", "dub")
        con.execute("INSERT INTO match_layouts VALUES ('/m/a.mkv', 1, '1', 'A[old] S[]', '')")
        self.assertEqual(L.view(con)["layouts_pending"], 1)
        self.assertEqual(L.fill_layouts(con, lambda keys: {"1": [{"streamType": 2, "languageCode": "eng"}]}), 1)
        self.assertEqual(len(L.pending(con)), 1)

    def test_gone_item_and_failed_call(self):
        con = db()
        self.addCleanup(con.close)
        media(con, "/m/a.mkv", "1", None, "3", "dub")
        media(con, "/m/b.mkv", "2", None, "3", "dub")
        self.assertEqual(L.fill_layouts(con, lambda keys: {}), 0)          # the call failed: tried again later
        eng = [{"streamType": 2, "languageCode": "eng", "channels": 2}]
        self.assertEqual(L.fill_layouts(con, lambda keys: {"1": eng}), 2)  # 2 is gone from the server
        self.assertEqual([s for s, _, _ in L.pending(con)], ["1"])
        self.assertEqual(L.view(con)["layouts_pending"], 0)

    def test_episodes_group_new_rip_listens_again(self):
        con = db()
        self.addCleanup(con.close)
        for n, rk in enumerate(("101", "102", "103"), 1):
            media(con, f"/m/e{n}.mkv", rk, "500", str(n), "translation", ep=n)
        media(con, "/m/movie.mkv", "900", None, "9", "dub")
        same = [{"streamType": 2, "languageCode": "jpn"}, {"streamType": 2, "languageCode": "eng"}]
        lay = {"101": same, "102": same, "103": same + [{"streamType": 3, "codec": "pgs"}], "900": same}
        calls = []
        fn = lambda keys: calls.append(list(keys)) or {k: lay[k] for k in keys}
        self.assertEqual(L.fill_layouts(con, fn), 4)
        self.assertEqual(L.fill_layouts(con, fn), 0)               # nothing new: no calls
        self.assertEqual(len(calls), 1)
        p = L.pending(con)
        self.assertEqual([(s, [f for f, _ in fs]) for s, _, fs in p],
                         [("500", ["/m/e1.mkv", "/m/e2.mkv"]), ("500", ["/m/e3.mkv"]), ("900", ["/m/movie.mkv"])])
        L.record(con, "500", p[0][1], "paired", {}, "small.en@x")
        self.assertEqual(len(L.pending(con)), 2)
        # The rules or model change: everything is listened to again.
        with mock.patch.object(L, "RULES_VERSION", L.RULES_VERSION + 1):
            self.assertEqual(len(L.pending(con)), 3)
        # A file replaced (new mtime): its layout is looked up again.
        con.execute("UPDATE media SET mtime_ns = 2 WHERE path = '/m/e1.mkv'")
        self.assertEqual(L.fill_layouts(con, fn), 1)


class Record(unittest.TestCase):
    def test_rows_replace_and_report_change(self):
        con = db()
        self.addCleanup(con.close)
        self.assertTrue(L.record(con, "500", "A", "paired", {"s1": ("dub", [2, 1], 0.9), "s2": ("translation", [], 0.1)}, "m"))
        self.assertEqual(L.matches(con, "500", "A"), {
            "s1": {"script": "dub", "audio": 2, "also": [1], "score": 0.9},
            "s2": {"script": "translation", "audio": None, "also": [], "score": 0.1}})
        self.assertFalse(L.record(con, "500", "A", "paired", {"s1": ("dub", [2, 1], 0.92)}, "m"))   # same pairing
        self.assertTrue(L.record(con, "500", "B", "paired", {"s1": ("dub", [0], 0.8)}, "m"))
        self.assertEqual(L.view(con)["counts"]["paired"], 0)        # no candidate files: nothing to count

    def test_layouts_kept_apart(self):
        # (jpn, eng) pairs the script with audio 1, a rip
        # with (eng, jpn) with audio 0; neither overwrites the other.
        con = db()
        self.addCleanup(con.close)
        L.record(con, "500", "A", "paired", {"s1": ("dub", [1], 0.9)}, "m")
        L.record(con, "500", "B", "paired", {"s1": ("dub", [0], 0.9)}, "m")
        self.assertEqual(L.matches(con, "500", "A")["s1"]["audio"], 1)
        self.assertEqual(L.matches(con, "500", "B")["s1"]["audio"], 0)
        self.assertEqual(L.matches(con, "500", None), {})

    def test_relisten_unclear_clears_the_old_match(self):
        con = db()
        self.addCleanup(con.close)
        L.record(con, "500", "A", "paired", {"s1": ("dub", [1], 0.9), "s2": ("translation", [], 0.1)}, "m")
        L.record(con, "500", "B", "paired", {"s1": ("dub", [1], 0.9)}, "m")
        self.assertTrue(L.record(con, "500", "A", "unclear", {}, "m", clear=["s1", "s2", "s9"]))
        self.assertEqual(L.matches(con, "500", "A"), {})
        self.assertEqual(list(L.matches(con, "500", "B")), ["s1"])       # another layout's: kept

    def test_disagreements_listed(self):
        con = db()
        self.addCleanup(con.close)
        L.record(con, "500", "A", "paired", {"0|ass|eng|Full": ("dub", [1], 0.9)}, "m")
        con.execute("INSERT INTO track_labels VALUES ('500', 'B', '0|ass|eng|Full', 'translation', NULL, NULL, 1.0)")
        self.assertEqual(L.disagreements(con), [])              # another layout's label
        con.execute("UPDATE track_labels SET layout = 'A'")
        d = L.disagreements(con)
        self.assertEqual([(x["track"], x["label"], x["match"]) for x in d],
                         [("track 1 · ENG · ASS · Full", "translation", "dub script, audio 2")])
        con.execute("UPDATE track_labels SET script = 'dub', audio_pos = 1")
        self.assertEqual(L.disagreements(con), [])

    def test_switch_saved(self):
        con = db()
        self.addCleanup(con.close)
        self.assertFalse(L.is_on(con))
        L.set_on(con, True)
        self.assertTrue(L.is_on(con))


class RulesVersion(unittest.TestCase):
    """Under the bar is a translation; runs under older rules are listened
    to again; per-audio results (No matching dialogue)."""

    def setUp(self):
        self.con = db()
        self.addCleanup(self.con.close)
        for n, (rk, sc) in enumerate((("1", "10"), ("2", "20"), ("3", "30")), 1):
            media(self.con, f"/m/{n}.mkv", rk, None, "3", "translation")
        eng = [{"streamType": 2, "languageCode": "jpn", "channels": 2}, {"streamType": 2, "languageCode": "eng", "channels": 2}]
        L.fill_layouts(self.con, lambda keys: {k: eng for k in keys})
        self.lay = {s: l for s, l, _ in L.pending(self.con)}

    def old_run(self, scope, verdict, note=None):
        self.con.execute("INSERT INTO match_runs VALUES (?, ?, ?, ?, 'm', ?, ?, 1)",
                         (scope, self.lay[scope], verdict, L.run_key_version(1), f"/m/{scope}.mkv", note))

    def test_runs_under_older_rules_listen_again(self):
        self.old_run("1", "paired", "audio 2: 0.81")
        self.old_run("3", "translation", "audio 2: 0.20")
        self.assertEqual(sorted(s for s, _, _ in L.pending(self.con)), ["1", "2", "3"])
        self.assertEqual(L.view(self.con)["checked"], 0)

    def test_run_writes_per_audio_results(self):
        res = {"decided": {1: ("none", None), 2: ("pair", 7), 3: ("unclear", None)},
               "matrix": {1: {7: 0.2}, 2: {7: 0.9}, 3: {7: 0.66}}}
        audio = L.audio_outcome(res)
        self.assertEqual(audio, {1: ("none", 0.2), 2: ("pair", 0.9)})
        self.assertTrue(L.record(self.con, "1", self.lay["1"], "paired", {}, "m", audio=audio))
        self.assertEqual(L.audio_verdicts(self.con, "1", self.lay["1"]), {1: "none", 2: "pair"})
        L.record(self.con, "1", self.lay["1"], "skipped", {}, "m", audio={})      # English original: cleared
        self.assertEqual(L.audio_verdicts(self.con, "1", self.lay["1"]), {})


class Precedence(unittest.TestCase):
    """A hand label > a match > the rules, through the real ingest."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        X.RAW_DIR = os.path.join(self.dir, "raw")
        X._mem_raw.clear()
        self.src = os.path.join(self.dir, "Show S01E01.mkv")
        open(self.src, "wb").close()
        key, mtime = X.file_key(self.src)
        X.save_raw(key, {"src": self.src, "mtime_ns": mtime, "tracks": {"3": ass(dialogue(300, 60, 1300))},
                         "titles": {"audio": [], "subs": []}})
        self.con = db()
        self.it = item(self.src, streams([("jpn", ""), ("eng", "English 5.1"), ("eng", "English (Netflix Dub)")]),
                       kind="episode", rk="501")
        self.sig = X.sig_map(self.it)["3"]
        self.layout = "v2 A[jpn:2;eng:6;eng:6] S[0:in:eng:ass::0]"
        self.con.execute("INSERT INTO match_layouts VALUES (?, ?, '500', ?, '')", (self.src, mtime, self.layout))

    def tearDown(self):
        self.con.close()
        shutil.rmtree(self.dir)

    def view(self):
        res = X.ingest_item(self.it, "eng", read=False, tlabels=X.track_labels(self.con, self.it))
        return res.view()["tracks"]["3"]

    def test_rules_alone(self):
        v = self.view()
        self.assertFalse(v["matched"])
        self.assertNotEqual(v["script"], "dub")

    def test_match_pairs_and_names_from_the_audio(self):
        L.record(self.con, "500", self.layout, "paired", {self.sig: ("dub", [2, 1], 0.9)}, "m")
        v = self.view()
        self.assertEqual((v["script"], v["audio"], v["audio_also"], v["matched"], v["labelled"], v["label"]),
                         ("dub", 2, [1], True, False, None))
        self.assertEqual(v["name"], "Netflix dub")
        # Another episode laid out the same way gets it too (its own IDs).
        st = streams([("jpn", ""), ("eng", "English 5.1"), ("eng", "English (Netflix Dub)")])
        for s in st:
            s["id"] = s["id"] + 100 if s["type"] == "3" else s["id"]
        ep2 = item(self.src, st, kind="episode", rk="502")
        self.assertEqual(X.track_labels(self.con, ep2)["103"]["matched"], True)

    def test_match_translation(self):
        L.record(self.con, "500", self.layout, "translation", {self.sig: ("translation", [], 0.1)}, "m")
        v = self.view()
        self.assertEqual((v["script"], v["audio"], v["matched"]), ("translation", None, True))

    def test_matched_translation_voices_by_elimination(self):
        # An anime series with the untitled English dub first: the rules'
        # guess takes English for the original; listening says the
        # translation isn't the English audio's words: Japanese voices.
        it = item(self.src, streams([("eng", ""), ("jpn", "")]), kind="episode", rk="501")
        L.record(self.con, "500", self.layout, "translation", {self.sig: ("translation", [], 0.1)}, "m")
        v = X.ingest_item(it, "eng", read=False, tlabels=X.track_labels(self.con, it)).view()["tracks"]["3"]
        self.assertEqual((v["script"], v["voices"]), ("translation", "jpn"))
        # Two other languages: can't tell which.
        it = item(self.src, streams([("eng", ""), ("jpn", ""), ("fre", "")]), kind="episode", rk="501")
        L.record(self.con, "500", self.layout, "translation", {self.sig: ("translation", [], 0.1)}, "m")
        v = X.ingest_item(it, "eng", read=False, tlabels=X.track_labels(self.con, it)).view()["tracks"]["3"]
        self.assertEqual((v["script"], v["voices"]), ("translation", None))

    def test_unreadable_audio_takes_the_only_script(self):
        # A film whose TrueHD track can't be decoded, the script paired with
        # the other English track: the same words for both.
        L.record(self.con, "500", self.layout, "paired", {self.sig: ("dub", [2], 0.9)}, "m",
                 audio={2: ("pair", 0.9), 1: ("unreadable", None)})
        v = self.view()
        self.assertEqual((v["script"], v["audio"], v["audio_also"]), ("dub", 2, [1]))
        # Heard and not its words ("none"), or never heard for another reason: left alone.
        L.record(self.con, "500", self.layout, "paired", {self.sig: ("dub", [2], 0.9)}, "m",
                 audio={2: ("pair", 0.9), 1: ("none", 0.2)})
        self.assertIsNone(self.view()["audio_also"])
        L.record(self.con, "500", self.layout, "paired", {self.sig: ("dub", [2], 0.9)}, "m", audio={2: ("pair", 0.9)})
        self.assertIsNone(self.view()["audio_also"])

    def test_unreadable_audio_in_the_outcome(self):
        res = {"decided": {2: ("pair", 7)}, "matrix": {2: {7: 0.9}}, "unreadable": [1]}
        self.assertEqual(L.audio_outcome(res), {2: ("pair", 0.9), 1: ("unreadable", None)})

    def test_foreign_image_tracks_are_left_out(self):
        # Image tracks in the file's other audio languages are read with the
        # English reader in case they're mistagged English: a Russian one
        # comes out gibberish, a French one French. Neither reaches the rules
        # or the Clip screen; a track tagged Japanese that reads as English
        # stays.
        gib = ["Kak npocTo 3To bblno", "A Mbl ugem gomou", "OHa 6bina y ropoga KaHaJla", "TaM HeT HukoTo"]
        fre = ["Je ne sais pas ce que vous voulez dire", "Il est dans la maison avec les autres", "Nous sommes ici pour vous"]
        st = streams([("eng", ""), ("rus", ""), ("fre", ""), ("jpn", "")])
        st += [{"type": "3", "id": n, "subtitle_language_code": lang, "subtitle_codec": "pgs", "title": "",
                "subtitle_forced": "0", "selected": "0"} for n, lang in ((5, "rus"), (6, "fre"), (7, "jpn"))]
        it = item(self.src, st, kind="episode", rk="501")
        key, mtime = X.file_key(self.src)
        rec = X.load_raw(key)
        rec["tracks"].update({"4": "", "5": ass(dialogue(300, 60, 1300, lines=gib)),
                              "6": ass(dialogue(300, 60, 1300, lines=fre)), "7": ass(dialogue(300, 60, 1300))})
        rec["ocr"] = {k: X.ocr_version("pgs") for k in ("4", "5", "6", "7")}
        X.save_raw(key, rec)
        seen = X.ingest_item(it, "eng", read=False, ocr=False).view()["tracks"]
        self.assertEqual(sorted(seen), ["3", "4", "7"])
        self.assertEqual(seen["7"]["lang"], "eng")

    def test_audio_results_reach_the_clip_screen(self):
        L.record(self.con, "500", self.layout, "translation", {}, "m", audio={1: ("none", 0.2), 2: ("pair", 0.9)})
        res = X.ingest_item(self.it, "eng", read=False, tlabels=X.track_labels(self.con, self.it))
        self.assertEqual(res.view()["audio_text"], {"1": "none", "2": "pair"})
        # A hand label giving audio 1 a dub script: it has text after all.
        X.set_track_label(self.con, self.it, "3", "dub", None, 1)
        res = X.ingest_item(self.it, "eng", read=False, tlabels=X.track_labels(self.con, self.it))
        self.assertEqual(res.view()["audio_text"], {"2": "pair"})

    def test_hand_label_wins(self):
        L.record(self.con, "500", self.layout, "paired", {self.sig: ("dub", [2], 0.9)}, "m")
        X.set_track_label(self.con, self.it, "3", "translation", "Old subs")
        v = self.view()
        self.assertEqual((v["script"], v["name"], v["matched"], v["labelled"]), ("translation", "Old subs", False, True))
        X.set_track_label(self.con, self.it, "3", None)               # label taken off: the match again
        self.assertEqual(self.view()["script"], "dub")

    def test_hand_label_keyed_by_layout(self):
        X.set_track_label(self.con, self.it, "3", "translation", "Old subs")
        self.assertEqual(self.con.execute("SELECT layout FROM track_labels").fetchall(), [(self.layout,)])
        # Another rip of the show (its layout known, and different): not its label.
        other = os.path.join(self.dir, "Show S01E02.mkv")
        open(other, "wb").close()
        self.con.execute("INSERT INTO match_layouts VALUES (?, ?, '500', 'v2 A[eng:6] S[0:in:eng:ass::0]', '')",
                         (other, os.stat(other).st_mtime_ns))
        it2 = item(other, streams([("jpn", ""), ("eng", "English 5.1"), ("eng", "English (Netflix Dub)")]),
                   kind="episode", rk="502")
        self.assertEqual(X.track_labels(self.con, it2), {})
        # A label with no layout covers both; this layout's own beats it.
        self.con.execute("INSERT INTO track_labels VALUES ('500', '', ?, 'dub', 'Any', 2, 1.0)", (self.sig,))
        self.assertEqual(X.track_labels(self.con, it2)["3"]["name"], "Any")
        self.assertEqual(X.track_labels(self.con, self.it)["3"]["name"], "Old subs")
        X.set_track_label(self.con, self.it, "3", None)         # off: both go for this file
        self.assertEqual(X.track_labels(self.con, self.it), {})

    def test_layout_looked_up_for_a_label(self):
        self.con.execute("DELETE FROM match_layouts")
        st = [{"streamType": 2, "languageCode": "eng", "channels": 6},
              {"streamType": 3, "languageCode": "eng", "codec": "ass", "title": "Full"}]
        lay = L.layout_now(self.con, self.src, "501", "500", lambda keys: {"501": st})
        self.assertEqual(lay, L.layout_of(st))
        self.assertEqual(L.file_layout(self.con, self.src), lay)
        self.assertEqual(L.layout_now(self.con, self.src, "501", "500", lambda keys: 1 / 0), lay)   # known: no call
        self.con.execute("DELETE FROM match_layouts")
        self.assertIsNone(L.layout_now(self.con, self.src, "501", "500", lambda keys: {}))

    def test_another_layout_doesnt_get_it(self):
        L.record(self.con, "500", "v2 A[eng:6;jpn:2] S[0:in:eng:ass::0]", "paired", {self.sig: ("dub", [2], 0.9)}, "m")
        self.assertFalse(self.view()["matched"])

    def test_a_file_whose_layout_isnt_known_gets_none(self):
        # Not looked up yet, or replaced since: no other rip's answers.
        L.record(self.con, "500", self.layout, "paired", {self.sig: ("dub", [2], 0.9)}, "m")
        self.assertTrue(self.view()["matched"])
        self.con.execute("UPDATE match_layouts SET mtime_ns = mtime_ns + 1")
        self.assertFalse(self.view()["matched"])
        self.con.execute("DELETE FROM match_layouts")
        self.assertFalse(self.view()["matched"])

    def test_never_over_the_films_own_text(self):
        it = item(self.src, streams([("eng", "")]), kind="episode", rk="501")
        L.record(self.con, "500", self.layout, "translation", {self.sig: ("translation", [], 0.1)}, "m")
        res = X.ingest_item(it, "eng", read=False, tlabels=X.track_labels(self.con, it))
        v = res.view()["tracks"]["3"]
        self.assertEqual((v["script"], v["matched"]), ("original", False))


class FourRips(unittest.TestCase):
    """One show, four subtitle orders (an anime series). The sigs carry no
    titles (Tautulli's listing has none), so by sig alone each rip's track 1
    is the same row and the last listen would win it. Each file reads only
    its own layout's results."""

    S01 = "v2 A[jpn:6;eng:6] S[2:in:eng:srt::0;3:in:eng:srt::0;4:in:eng:srt:SDH:0]"
    S01E03 = "v2 A[jpn:6;eng:6] S[2:in:eng:srt:Forced:1;3:in:eng:srt::0;4:in:eng:srt::0;5:in:eng:srt:SDH:0]"
    S02 = "v2 A[jpn:6;eng:6] S[0:in:eng:srt::0;1:in:eng:srt:Dubtitle:0;2:in:eng:srt:SDH:0]"
    S02E05 = "v2 A[jpn:6;eng:6] S[0:in:eng:srt:Forced:1;1:in:eng:srt::0;2:in:eng:srt:Dubtitle:0;3:in:eng:srt:SDH:0]"

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.con = db()
        self.addCleanup(self.con.close)
        self.files = {}
        for name, lay in (("S01E01", self.S01), ("S01E03", self.S01E03), ("S02E01", self.S02),
                          ("S02E02", self.S02), ("S02E05", self.S02E05)):
            p = os.path.join(self.dir, name + ".mkv")
            open(p, "wb").close()
            self.con.execute("INSERT INTO match_layouts VALUES (?, ?, '42000', ?, 'jpn:6;eng:6')",
                             (p, os.stat(p).st_mtime_ns, lay))
            self.files[name] = p

    def read(self, name):
        return {sig: (m["script"], m["audio"]) for sig, m in
                L.matches(self.con, "42000", L.file_layout(self.con, self.files[name])).items()}

    def test_each_rip_reads_its_own_answers(self):
        # In the order the worker listens (S02E01, S02E05, S01E01, S01E03),
        # each run's real outcome; without the layout, S02E02 would read
        # S02E05's "translation" on its Dubtitle track and S01E01's "dub" on
        # its SDH.
        L.record(self.con, "42000", self.S02, "paired",
                 {"0|srt|eng|": ("translation", [], 0.33), "1|srt|eng|": ("dub", [1], 0.74)}, "m")
        L.record(self.con, "42000", self.S02E05, "paired",
                 {"1|srt|eng|": ("translation", [], 0.25), "2|srt|eng|": ("dub", [1], 0.72)}, "m")
        L.record(self.con, "42000", self.S01, "paired",
                 {"2|srt|eng|": ("dub", [1], 0.84), "3|srt|eng|": ("translation", [], 0.51)}, "m")
        L.record(self.con, "42000", self.S01E03, "paired",
                 {"3|srt|eng|": ("dub", [1], 0.68), "4|srt|eng|": ("translation", [], 0.29)}, "m")
        self.assertEqual(self.read("S02E02"), {"0|srt|eng|": ("translation", None), "1|srt|eng|": ("dub", 1)})
        self.assertEqual(self.read("S02E01"), self.read("S02E02"))
        self.assertEqual(self.read("S02E05"), {"1|srt|eng|": ("translation", None), "2|srt|eng|": ("dub", 1)})
        self.assertEqual(self.read("S01E01"), {"2|srt|eng|": ("dub", 1), "3|srt|eng|": ("translation", None)})
        self.assertEqual(self.read("S01E03"), {"3|srt|eng|": ("dub", 1), "4|srt|eng|": ("translation", None)})

    def test_per_audio_results_kept_apart(self):
        L.record(self.con, "42000", self.S02, "paired", {}, "m", audio={1: ("pair", 0.74)})
        L.record(self.con, "42000", self.S02E05, "translation", {}, "m", audio={1: ("none", 0.3)})
        lay = lambda n: L.file_layout(self.con, self.files[n])
        self.assertEqual(L.audio_verdicts(self.con, "42000", lay("S02E02")), {1: "pair"})
        self.assertEqual(L.audio_verdicts(self.con, "42000", lay("S02E05")), {1: "none"})
        self.assertEqual(L.audio_verdicts(self.con, "42000", lay("S01E01")), {})


class ListenTimeLeft(unittest.TestCase):
    """The listening card's time left, from the whole pass's average."""

    def test_first_ever_pass_waits_for_five(self):
        self.assertIsNone(W.listen_seconds_per(40.0, 4, None))
        self.assertEqual(W.listen_seconds_per(50.0, 5, None), 10.0)

    def test_quick_and_slow_layouts_both_count(self):
        # Three quick skips (1 s) and two full listens (90 s): 36.6 s each,
        # not 90 (counting only full listens would overshoot).
        self.assertAlmostEqual(W.listen_seconds_per(3 * 1.0 + 2 * 90.0, 5, None), 36.6)

    def test_last_passs_figure_fades(self):
        self.assertEqual(W.listen_seconds_per(0.0, 0, 30.0), 30.0)           # at the start: the stored figure
        self.assertAlmostEqual(W.listen_seconds_per(10.0 * 990, 990, 30.0), 10.2)   # later: this pass's own


class FakeEar:
    model = "small.en@fake"


class FakeSource:
    def __init__(self, items):
        self.items, self.n = items, 0

    def streams(self, keys):
        return {k: [{"streamType": 2, "languageCode": "eng"}] for k in keys}

    def item(self, rk):
        return self.items[rk]

    def sessions(self):
        return self.n


class WorkerMatching(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "index.db")
        con = IX.open_index(self.path)
        for n, rk in enumerate(("101", "102", "103", "104"), 1):
            media(con, f"/m/e{n}.mkv", rk, "500", "3", "translation", ep=n)
        con.close()
        from types import SimpleNamespace
        it = SimpleNamespace(src="/elsewhere.mkv", part={"streams": []})
        self.src = FakeSource({rk: it for rk in ("101", "102", "103", "104")})
        self.w = W.Worker(self.src, open_index=lambda: IX.open_index(self.path))
        self.w._match_on = True
        self.w._ear = FakeEar()
        self.sigs = mock.patch.object(X, "sig_map", return_value={"3": "0|ass|eng|Full"})
        self.sigs.start()

    def tearDown(self):
        self.sigs.stop()
        shutil.rmtree(self.dir)

    def con(self):
        c = IX.open_index(self.path)
        self.addCleanup(c.close)
        return c

    def result(self, dec, score):
        mid = self.con().execute("SELECT id FROM media WHERE path = '/m/e1.mkv'").fetchone()[0]
        return {"scripts": [{"id": mid, "stream": "3"}], "decided": dec, "matrix": {0: {mid: score}},
                "heard_any": True, "unreadable": []}

    def test_pairs_records_and_cleans_again(self):
        mid = self.con().execute("SELECT id FROM media WHERE path = '/m/e1.mkv'").fetchone()[0]
        res = {"scripts": [{"id": mid, "stream": "3"}], "decided": {0: ("pair", mid)}, "matrix": {0: {mid: 0.9}},
               "heard_any": True, "unreadable": []}
        with mock.patch.object(L, "check_file", return_value=res) as cf:
            self.w._do_match(self.w._gen, None)
        self.assertEqual(cf.call_count, 1)                     # one file for the show and layout
        c = self.con()
        (lay,), = c.execute("SELECT layout FROM match_runs").fetchall()
        self.assertEqual(L.matches(c, "500", lay)["0|ass|eng|Full"]["script"], "dub")
        self.assertEqual(c.execute("SELECT verdict, model FROM match_runs").fetchall(), [("paired", "small.en@fake")])
        self.assertEqual(L.pending(c), [])
        self.assertIsNone(self.w._ear)                         # nothing left: the model is let go
        self.assertEqual(self.w.view()["match"]["state"], "idle")
        # Applied: each of the show's files cleaned again (the fake item is elsewhere: skipped, no error).
        with mock.patch.object(L, "check_file") as cf:
            self.w._ear = FakeEar()
            self.w._do_match(self.w._gen, None)
        cf.assert_not_called()                                  # listened once

    def test_listening_process_dying_records_nothing(self):
        # Recording a verdict after a child is killed for memory would make
        # every later show "unclear" for good. Nothing is recorded, the Ear
        # is let go and matching waits to try again.
        closed = []
        self.w._ear.close = lambda: closed.append(1)
        with mock.patch.object(L, "check_file", side_effect=L.EarGone("listening process ended (exit -9)")) as cf:
            self.w._do_match(self.w._gen, None)
        self.assertEqual(cf.call_count, 1)
        self.assertEqual(self.con().execute("SELECT COUNT(*) FROM match_runs").fetchone()[0], 0)
        self.assertIsNone(self.w._ear)
        self.assertEqual(closed, [1])
        self.assertGreater(self.w._match.get("retry_at", 0), time.time())
        self.assertNotEqual(L.pending(self.con()), [])

    def test_tries_three_files_for_a_verdict(self):
        quiet = {"scripts": [], "decided": {}, "matrix": {}, "heard_any": False, "unreadable": []}
        with mock.patch.object(L, "check_file", return_value=quiet) as cf:
            self.w._do_match(self.w._gen, None)
        self.assertEqual(cf.call_count, L.TRIES)
        self.assertEqual(self.con().execute("SELECT verdict, note FROM match_runs").fetchall(),
                         [("unclear", "too little dialogue heard")])

    def test_tautulli_outage_records_nothing(self):
        # Recorded unclear, the show would never be listened to again.
        down = c.TautulliError("Can't reach Tautulli at http://t (refused).", "unreachable")
        with mock.patch.object(self.src, "item", side_effect=down), mock.patch.object(L, "check_file") as cf:
            self.w._do_match(self.w._gen, None)
        cf.assert_not_called()
        self.assertEqual(self.con().execute("SELECT COUNT(*) FROM match_runs").fetchone()[0], 0)
        self.assertEqual(len(L.pending(self.con())), 1)                   # still owed
        self.assertGreater(self.w.view()["match"].get("retry_at", 0), time.time())

    def test_unmounted_library_folder_records_nothing(self):
        # Recorded unclear, it would never be listened to once the folder is back.
        gone = c.ClipError("Library folder not mounted: /m", status=404)
        secs = [{"key": "1", "type": "show", "title": "Shows", "locations": ["/m"]}]
        with mock.patch.object(self.src, "item", side_effect=gone) as it, mock.patch.object(L, "check_file") as cf:
            self.src.sections = lambda: secs
            self.w._do_match(self.w._gen, None)                    # known from the start: not tried
            it.assert_not_called()
            self.w._ear = FakeEar()
            with mock.patch.object(W, "unmounted_roots", side_effect=[[], ["/m"]]):
                self.w._do_match(self.w._gen, None)                # gone while it listens
            it.assert_called_once()
        cf.assert_not_called()
        self.assertEqual(self.con().execute("SELECT COUNT(*) FROM match_runs").fetchone()[0], 0)
        self.assertEqual(len(L.pending(self.con())), 1)

    def test_disk_away_records_nothing(self):
        # "ffprobe failed: [Errno 5]" must not stick as unclear.
        away = {"skip": "ffprobe failed: [Errno 5] Input/output error", "final": False, "transient": True}
        with mock.patch.object(L, "check_file", return_value=away):
            self.w._do_match(self.w._gen, None)
        self.assertEqual(self.con().execute("SELECT COUNT(*) FROM match_runs").fetchone()[0], 0)
        self.assertEqual(len(L.pending(self.con())), 1)

    def test_io_error_reads_as_transient(self):
        # ffprobe's own failure is CalledProcessError (no errno), so the file
        # itself is checked with stat. A real ffprobe on a missing path:
        real = os.stat

        def stat(p, *a, **k):
            if p.startswith("/nope-mount"):
                raise OSError(errno.EIO, "Input/output error")
            return real(p, *a, **k)
        with mock.patch.object(L.os, "stat", side_effect=stat):
            r = L.check_file(None, None, "/nope-mount/show/x.mkv")
        self.assertTrue(r["transient"], r)
        self.assertIn("Input/output error", r["skip"])
        r = L.check_file(None, None, "/nope-gone/show/x.mkv")         # simply missing: no
        self.assertFalse(r["transient"], r)
        with mock.patch.object(L, "probe", side_effect=OSError(errno.EIO, "Input/output error")):
            self.assertTrue(L.check_file(None, None, "/m/x.mkv")["transient"])

    def test_not_found_on_a_disk_thats_away_is_an_outage(self):
        import worker as W
        nf = c.ClipError("Not found.", status=404)
        src = mock.Mock(item=mock.Mock(side_effect=nf), server_up=lambda: True)
        with mock.patch.object(L.os, "stat", side_effect=OSError(errno.ESTALE, "Stale file handle")):
            with self.assertRaises(W.Outage):
                W.source_item(src, "1", "/data/media/x.mkv")
        with self.assertRaises(c.ClipError):                          # really gone: the file's own error
            W.source_item(src, "1", "/nope-gone/x.mkv")

    def test_english_original_skips_the_layout(self):
        with mock.patch.object(L, "check_file", return_value={"skip": "English original", "final": True}) as cf:
            self.w._do_match(self.w._gen, None)
        self.assertEqual(cf.call_count, 1)
        self.assertEqual(self.con().execute("SELECT verdict FROM match_runs").fetchall(), [("skipped",)])

    def test_unreadable_audio(self):
        bad = {"skip": "audio can't be read", "final": False, "unreadable": [1]}
        with mock.patch.object(L, "check_file", return_value=bad):
            self.w._do_match(self.w._gen, None)
        self.assertEqual(self.con().execute("SELECT verdict FROM match_runs").fetchall(), [("unreadable",)])

    def test_stops_for_index_work_and_records_nothing(self):
        def listen(ear, con, path, ok=None, readable=None):
            self.w._reread.append(("/x", "1"))                 # Read again queued mid-listen
            if not ok():
                raise L.Stop()
        with mock.patch.object(L, "check_file", side_effect=listen):
            self.w._do_match(self.w._gen, None)
        c = self.con()
        self.assertEqual(c.execute("SELECT COUNT(*) FROM match_runs").fetchone()[0], 0)
        self.assertEqual(len(L.pending(c)), 1)
        self.assertTrue(self.w._owed())

    def test_waits_while_streams_play(self):
        self.src.n = 1
        seen = []

        def listen(ear, con, path, ok=None, readable=None):
            seen.append(ok())
            return {"skip": "English original", "final": True}
        t = threading.Timer(0.3, lambda: (setattr(self.src, "n", 0), self.w._wake.set()))
        with mock.patch.object(W, "MATCH_POLL", 0.05), mock.patch.object(L, "check_file", side_effect=listen):
            self.w._sessions_at = (0.0, None)
            t.start()
            self.w._do_match(self.w._gen, None)
        t.join()
        self.assertEqual(seen, [True])
        self.assertEqual(self.con().execute("SELECT verdict FROM match_runs").fetchall(), [("skipped",)])

    def test_a_failing_show_doesnt_stall_the_backlog(self):
        con = self.con()
        media(con, "/m/movie.mkv", "900", None, "3", "dub")
        self.src.items["900"] = self.src.items["101"]
        calls = []

        def listen(ear, con, path, ok=None, readable=None):
            calls.append(path)
            if path == "/m/e1.mkv":
                raise RuntimeError("ctranslate2 fell over")
            return {"skip": "English original", "final": True}
        with mock.patch.object(L, "check_file", side_effect=listen):
            self.w._do_match(self.w._gen, None)
        self.assertEqual(calls, ["/m/e1.mkv", "/m/movie.mkv"])
        rows = dict(self.con().execute("SELECT scope, verdict || ' ' || COALESCE(note, '') FROM match_runs").fetchall())
        self.assertEqual(rows["500"], "unclear error: RuntimeError: ctranslate2 fell over")
        self.assertTrue(rows["900"].startswith("skipped"))
        # The next pass listens to it once more; a second failure stands.
        with mock.patch.object(L, "check_file", side_effect=listen):
            for _ in range(2):
                self.w._ear = FakeEar()               # let go after each pass
                self.w._do_match(self.w._gen, None)
        self.assertEqual(calls, ["/m/e1.mkv", "/m/movie.mkv", "/m/e1.mkv"])
        rows = dict(self.con().execute("SELECT scope, verdict || ' ' || COALESCE(note, '') FROM match_runs").fetchall())
        self.assertEqual(rows["500"], "unclear error again: RuntimeError: ctranslate2 fell over")

    def test_scope_change_while_paused_rearms_the_wake(self):
        self.src.n = 1

        t = threading.Timer(0.2, lambda: self.w.set_scope("off"))   # changed while matching waits for the stream
        with mock.patch.object(W, "MATCH_POLL", 0.05), mock.patch.object(L, "check_file") as cf:
            self.w._sessions_at = (0.0, None)
            t.start()
            self.w._do_match(self.w._gen, None)
        t.join()
        cf.assert_not_called()
        self.assertTrue(self.w._wake.is_set())                 # _tick won't sleep through the change

    def test_new_episode_of_a_listened_layout_is_cleaned_with_its_results(self):
        # A new episode's layout is unknown when it's indexed,
        # and its layout has a run, so it's never listened to: it's cleaned
        # again as soon as its layout is looked up.
        c = self.con()
        L.fill_layouts(c, self.src.streams)
        (scope, lay, _), = L.pending(c)
        L.record(c, scope, lay, "skipped", {}, "m")
        media(c, "/m/e5.mkv", "105", "500", "3", "translation", ep=5)
        self.src.items["105"] = self.src.items["101"]
        with mock.patch.object(L, "check_file") as cf, mock.patch.object(W.Worker, "_apply_file", return_value=True) as af:
            self.w._do_match(self.w._gen, None)
        cf.assert_not_called()
        self.assertEqual([a.args[1:] for a in af.call_args_list], [("/m/e5.mkv", "105")])

    def test_layouts_timed_and_the_figure_kept_for_the_next_pass(self):
        mid = self.con().execute("SELECT id FROM media WHERE path = '/m/e1.mkv'").fetchone()[0]
        res = {"scripts": [{"id": mid, "stream": "3"}], "decided": {0: ("pair", mid)}, "matrix": {0: {mid: 0.9}},
               "heard_any": True, "unreadable": []}
        clock = iter(range(0, 10000, 6))                       # every time.time() call 6 s on
        with mock.patch.object(L, "check_file", return_value=res), \
                mock.patch.object(W.time, "time", side_effect=lambda: float(next(clock))), \
                mock.patch.object(W, "LISTEN_MIN", 1):
            self.w._do_match(self.w._gen, None)
        per = W.stored_ocr_rate(self.con(), W.LISTEN_KEY)
        self.assertIsNotNone(per)
        self.assertGreater(per, 0)
        self.assertIsNone(self.w.view()["match"].get("seconds_per"))   # pass done: nothing left to time

    def test_off_does_nothing(self):
        self.w._match_on = False
        with mock.patch.object(L, "check_file") as cf:
            self.w._do_match(self.w._gen, None)
        cf.assert_not_called()

    def test_model_unavailable_backs_off(self):
        self.w._ear = None
        with mock.patch.object(L, "Ear", side_effect=OSError("no network")), mock.patch.object(L, "check_file") as cf:
            self.w._do_match(self.w._gen, None)
            m = self.w.view()["match"]
            self.assertEqual((m["state"], m["error"]), ("error", "OSError: no network"))
            self.w._do_match(self.w._gen, None)                  # inside the back-off: not tried again
        cf.assert_not_called()

    def test_switch_saved_and_read_back(self):
        self.w.set_match(False)
        w2 = W.Worker(self.src, open_index=lambda: IX.open_index(self.path))
        with mock.patch.object(threading.Thread, "start"):
            w2.start()
        self.assertFalse(w2._match_on)
        self.w.set_match(True)
        w3 = W.Worker(self.src, open_index=lambda: IX.open_index(self.path))
        with mock.patch.object(threading.Thread, "start"):
            w3.start()
        self.assertEqual((w3._match_on, w3.view()["match"]["on"]), (True, True))


class ModelPin(unittest.TestCase):
    """The pinned model's checksum: a mismatch is never loaded."""
    def setUp(self):
        import tempfile
        self.d = tempfile.mkdtemp()
        with open(os.path.join(self.d, "model.bin"), "wb") as f:
            f.write(b"weights")
        import hashlib
        self.good = {"model.bin": hashlib.sha256(b"weights").hexdigest()}

    def test_match_passes(self):
        self.assertEqual(L.verify_model(self.d, self.good), self.d)

    def test_mismatch_refused(self):
        with self.assertRaises(L.ModelMismatch) as c:
            L.verify_model(self.d, {"model.bin": "0" * 64})
        self.assertIn("checksum mismatch", str(c.exception))

    def test_missing_refused(self):
        with self.assertRaises(L.ModelMismatch):
            L.verify_model(self.d, {"config.json": "0" * 64})

    def test_pin_is_a_full_commit_and_sha(self):
        self.assertRegex(L.MODEL_REVISION, r"^[0-9a-f]{40}$")
        self.assertTrue(all(len(v) == 64 for v in L.MODEL_SHA256.values()))


class AudioSliceGuard(unittest.TestCase):
    """listen.audio_slice against a fake ffmpeg. On a film's TrueHD track an
    unguarded read can run out of memory (read to the end of the film) or
    hang with nothing coming out. No other test covers either guard."""

    def fake(self, body):
        d = tempfile.mkdtemp(prefix="fakeff-")
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "ffmpeg")
        with open(path, "w") as f:
            f.write("#!/bin/sh\n" + body + "\n")
        os.chmod(path, 0o755)
        p = mock.patch.dict(os.environ, {"PATH": d + os.pathsep + os.environ.get("PATH", "")})
        p.start()
        self.addCleanup(p.stop)

    T = {"layout": "stereo", "channels": 2, "pos": 0}

    def test_endless_output_is_cut_at_secs(self):
        self.fake("exec cat /dev/zero")
        t0 = time.time()
        a = L.audio_slice("/x.mkv", self.T, 0, 2, timeout=20)
        self.assertEqual(len(a), 2 * 16000)
        self.assertLess(time.time() - t0, 10)

    def test_silent_ffmpeg_times_out(self):
        # Nothing on stdout.
        self.fake("exec sleep 60")      # exec: the kill reaches it (no sleep left behind)
        t0 = time.time()
        with self.assertRaises(subprocess.TimeoutExpired):
            L.audio_slice("/x.mkv", self.T, 0, 2, timeout=1.5)
        self.assertLess(time.time() - t0, 10)

    def test_stderr_flood_doesnt_stall_it(self):
        # 20 MB of errors before any audio: with no drain the pipe fills and
        # ffmpeg (here, head) blocks before writing a sample.
        self.fake("head -c 20000000 /dev/zero >&2; exec cat /dev/zero")
        a = L.audio_slice("/x.mkv", self.T, 0, 2, timeout=15)
        self.assertEqual(len(a), 2 * 16000)


if __name__ == "__main__":
    unittest.main()
