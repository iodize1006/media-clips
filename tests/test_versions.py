"""Versions of one moment in search: indexer.file_versions (what each
voices track's lines are) and web.dialogue._moments (one row
per moment, a pill per version). Run: python3 tools/run_tests.py test_versions"""
import json
import os
import tempfile
import unittest
from unittest import mock

import index_db as IX
import indexer as X
import ingest as I


def track(id, script, voices="", audio=None, same_as="", title="", role="full"):
    t = I.Track(id=str(id), title=title)
    t.role, t.script, t.voices, t.audio, t.same_as = role, script, voices, audio, same_as
    return t


# An anime series: Japanese voices, two English dubs, each with its script.
SERIES_AUDIO = [{"pos": 0, "lang": "jpn", "title": ""}, {"pos": 1, "lang": "eng", "title": "Tidewater"},
                 {"pos": 2, "lang": "eng", "title": "Netflix"}]
SERIES = [track(3, "translation", voices="jpn"), track(4, "dub", audio=1), track(5, "dub", audio=2)]


class FileVersions(unittest.TestCase):
    def test_two_dubs_each_with_its_script(self):
        v = X.file_versions(SERIES_AUDIO, SERIES, SERIES, SERIES[0])
        self.assertEqual([(a["tag"], a["text"], a["none"]) for a in v["audio"]],
                         [("JPN Voices", "3", False), ("ENG Voices 1", "4", False), ("ENG Voices 2", "5", False)])
        self.assertEqual(v["texts"], {"3": [0], "4": [1], "5": [2]})

    def test_no_text_known_from_listening(self):
        # An anime film: the Netflix dub has no English text (listening said none).
        tracks = [track(3, "translation", voices="jpn"), track(4, "dub", audio=1)]
        v = X.file_versions(SERIES_AUDIO, tracks, tracks, tracks[0], {"2": "none"})
        self.assertEqual([(a["text"], a["none"]) for a in v["audio"]], [("3", False), ("4", False), (None, True)])

    def test_unknown_without_text_is_not_none(self):
        tracks = [track(3, "translation", voices="jpn"), track(4, "dub", audio=1)]
        v = X.file_versions(SERIES_AUDIO, tracks, tracks, tracks[0])
        self.assertEqual(v["audio"][2], {"pos": 2, "tag": "ENG Voices 2", "text": None, "none": False})

    def test_one_voices_track_has_no_versions(self):
        audio = [{"pos": 0, "lang": "eng", "title": ""}, {"pos": 1, "lang": "eng", "title": "Director's commentary"}]
        self.assertIsNone(X.file_versions(audio, SERIES, SERIES))

    def test_commentary_numbered_apart(self):
        audio = [{"pos": 0, "lang": "eng", "title": ""}, {"pos": 1, "lang": "eng", "title": "Commentary"},
                 {"pos": 2, "lang": "eng", "title": "Dub"}]
        self.assertEqual(X.audio_tags(audio), {0: "ENG Voices 1", 1: "ENG Commentary", 2: "ENG Voices 2"})

    def test_sdh_copy_follows_its_track_and_plain_first(self):
        sdh = track(6, "", voices="jpn", same_as="3", title="SDH")
        tracks = [sdh, *SERIES]
        v = X.file_versions(SERIES_AUDIO, tracks, tracks)
        self.assertEqual(v["audio"][0]["text"], "3")
        self.assertEqual(v["texts"]["6"], [0])

    def test_loose_dub_script_goes_with_nothing(self):
        tracks = [track(3, "translation", voices="jpn"), track(4, "dub")]
        v = X.file_versions(SERIES_AUDIO, tracks, tracks)
        self.assertNotIn("4", v["texts"])


class Moments(unittest.TestCase):
    def setUp(self):
        import app
        self.app = app
        self.dir = tempfile.mkdtemp()
        self.db = os.path.join(self.dir, "index.db")
        con = IX.open_index(self.db)
        vers = X.file_versions(SERIES_AUDIO, SERIES, SERIES, SERIES[0])
        con.execute("INSERT INTO files (path, language, mtime_ns, rating_key, state, ingest_version, done_at, versions)"
                    " VALUES ('/m/v.mkv', 'eng', 1, '9', 'indexed', ?, 0, ?)", (I.INGEST_VERSION, json.dumps(vers)))
        self.mid = {}
        words = {"3": "I left no lanterns.", "4": "I left no lanterns.", "5": "I left no lanterns at all."}
        for sid, text in words.items():
            cur = con.execute("INSERT INTO media (rating_key, kind, path, mtime_ns, stream_id, language, source, indexed_at)"
                              " VALUES ('9', 'episode', '/m/v.mkv', 1, ?, 'eng', 'text', 0)", (sid,))
            self.mid[sid] = cur.lastrowid
            IX.insert_lines(con, cur.lastrowid, [(1100000, 1102000, text), (1200000, 1201000, "Nobody.")])
        con.close()

    def line(self, sid, text, a=1100000, b=1102000, **kw):
        return {"id": 1, "s": a / 1000, "e": b / 1000, "_ms": (a, b), "_mid": self.mid[sid], "t": text,
                "script": "dub", "script_name": "x", **kw}

    def run_moments(self, lines, seen_ms=None):
        # Through _dress_page, as the search runs it, not _moments alone:
        # _add_neighbours runs first, and if it dropped _ms a search's lines
        # would never reach _moments.
        page = [{"type": "item", "item": {"rating_key": "9", "lines": lines, "_seen_ms": seen_ms}}]
        real = IX.open_index
        with mock.patch.object(self.app.IX, "open_index", lambda *a, **k: real(self.db)):
            self.app.DL._dress_page(page)
        return page[0]["item"]["lines"]

    def test_two_hits_one_moment_with_pills(self):
        out = self.run_moments([self.line("4", "I left no lanterns."), self.line("3", "I left no lanterns.")])
        self.assertEqual(len(out), 1)
        l = out[0]
        self.assertEqual([(v["tag"], v.get("hit", False)) for v in l["versions"]],
                         [("JPN Voices", False), ("ENG Voices 1", True)])
        self.assertEqual(l["alts"], [{"t": "I left no lanterns at all.", "versions": [{"pos": 2, "tag": "ENG Voices 2"}]}])
        self.assertEqual(l["audio"], 1)
        self.assertIsNone(l["script"])

    def test_other_wording_hit(self):
        out = self.run_moments([self.line("5", "I left no lanterns at all.")])
        l = out[0]
        self.assertEqual([v["tag"] for v in l["versions"]], ["ENG Voices 2"])
        self.assertEqual(l["audio"], 2)
        self.assertEqual(l["alts"][0]["t"], "I left no lanterns.")
        self.assertEqual([v["tag"] for v in l["alts"][0]["versions"]], ["JPN Voices", "ENG Voices 1"])

    def test_a_hit_no_other_version_shares_keeps_its_pill(self):
        # The dub's line and the translation's can sit a second apart, sharing
        # under 30% (an anime episode). Each row still says its version and
        # opens in it, not in the default audio.
        out = self.run_moments([self.line("5", "Only in this version.", 1300000, 1301000)])
        l = out[0]
        self.assertEqual([(v["tag"], v.get("hit", False)) for v in l["versions"]], [("ENG Voices 2", True)])
        self.assertEqual((l["audio"], l["alts"]), (2, []))
        self.assertIsNone(l["script"])

    def test_other_wording_past_the_stop_is_left_out(self):
        out = self.run_moments([self.line("4", "I left no lanterns.")], seen_ms=1101000)
        self.assertNotIn("I left no lanterns at all.", [a["t"] for a in out[0].get("alts", [])])

    def test_folded_hits_come_back_without_pills(self):
        con = IX.open_index(self.db)
        v = json.loads(con.execute("SELECT versions FROM files").fetchone()[0])
        for a in v["audio"]:
            a["text"] = "3"                      # one text for every voices track: no pills
        con.execute("UPDATE files SET versions = ?", (json.dumps(v),))
        con.close()
        out = self.run_moments([self.line("4", "I left no lanterns."), self.line("3", "I left no lanterns.")])
        self.assertEqual(len(out), 2)
        self.assertNotIn("versions", out[0])

    def test_different_times_stay_apart(self):
        out = self.run_moments([self.line("4", "I left no lanterns."),
                                self.line("3", "Nobody.", 1200000, 1201000)])
        self.assertEqual(len(out), 2)

    def test_masked_lines_untouched(self):
        l = {"id": 1, "s": 1100, "e": 1102, "_ms": (1100000, 1102000), "_mid": self.mid["4"], "masked": True}
        out = self.run_moments([dict(l)])
        self.assertNotIn("versions", out[0])

    def test_file_without_versions_untouched(self):
        con = IX.open_index(self.db)
        con.execute("UPDATE files SET versions = NULL")
        con.close()
        out = self.run_moments([self.line("4", "I left no lanterns.")])
        self.assertNotIn("versions", out[0])
        self.assertEqual(out[0]["script"], "dub")


if __name__ == "__main__":
    unittest.main()
