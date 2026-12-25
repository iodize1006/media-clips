"""Dub scripts: likely dub image tracks read by OCR in a dub file, the
pending note the worker queues on, names and audio pairing stored, and
labels set by hand per show.
Run: python3 tools/run_tests.py test_dub_scripts"""
import os
import shutil
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import index_db as IX
import indexer as X
import worker as W
from test_ingest import OTHER_SCRIPT, ass, dialogue


def item(src, streams, kind="movie", rk="900", show="500"):
    md = {"title": "Lighthouse", "section_id": 1}
    if kind == "episode":
        md.update(grandparent_rating_key=show, parent_media_index=1, media_index=1)
    return SimpleNamespace(src=src, sd={"audio_language_code": "jpn"}, kind=kind, rating_key=rk, duration=1440,
                           md=md, part={"streams": streams})


def streams(audio, sdh_title="English (SDH)"):
    out = [{"type": "1", "id": 1}]
    out += [{"type": "2", "id": 10 + i, "audio_language_code": lang, "title": title} for i, (lang, title) in enumerate(audio)]
    out += [{"type": "3", "id": 3, "subtitle_language_code": "eng", "subtitle_codec": "ass", "title": "Full Subtitles",
             "subtitle_forced": "0", "selected": "1"},
            {"type": "3", "id": 4, "subtitle_language_code": "eng", "subtitle_codec": "pgs", "title": sdh_title,
             "subtitle_forced": "0", "selected": "0"}]
    return out


class DubScripts(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        X.RAW_DIR = os.path.join(self.dir, "raw")
        X._mem_raw.clear()
        self.src = os.path.join(self.dir, "Lighthouse (2001).mkv")
        open(self.src, "wb").close()
        key, mtime = X.file_key(self.src)
        X.save_raw(key, {"src": self.src, "mtime_ns": mtime, "tracks": {"3": ass(dialogue(300, 60, 1300))}})
        self.dub_ass = ass(dialogue(300, 60, 1300, lines=OTHER_SCRIPT))

    def tearDown(self):
        shutil.rmtree(self.dir)

    def ocr(self, *a, **k):
        return {"4": self.dub_ass}, 1.0, None

    def test_dub_image_track_read_in_a_dub_file(self):
        it = item(self.src, streams([("jpn", ""), ("eng", "English (Netflix Dub)")]))
        res = X.ingest_item(it, "eng")                         # no OCR (the Clip screen, a re-clean)
        self.assertEqual([t.id for t in res.index], ["3"])
        self.assertEqual(res.dub_note, X.DUB_OCR_PENDING)
        con = IX.open_index(":memory:")
        self.addCleanup(con.close)
        X.write_index(con, it, res)
        row = con.execute("SELECT mtime_ns, ingest_version, state, note FROM files").fetchone()
        with mock.patch.object(X, "OCR_ENABLED", True):
            self.assertTrue(W.ocr_pending(row))               # the worker gives it one look with OCR
        with mock.patch.object(X, "ocr_tracks", side_effect=self.ocr) as o:
            res = X.ingest_item(it, "eng", ocr=True)
        self.assertEqual([t["id"] for t in o.call_args[0][1]], [4])   # only the likely dub track
        by = {t.id: t for t in res.index}
        self.assertEqual((by["3"].script, by["4"].script), ("translation", "dub"))
        self.assertEqual((by["4"].name, by["4"].audio), ("Netflix dub", 1))
        self.assertIsNone(res.dub_note)
        X.write_index(con, it, res)
        self.assertEqual(con.execute("SELECT script, script_name, audio_pos FROM media WHERE stream_id = '4'").fetchone(),
                         ("dub", "Netflix dub", 1))
        row = con.execute("SELECT mtime_ns, ingest_version, state, note FROM files").fetchone()
        with mock.patch.object(X, "OCR_ENABLED", True):
            self.assertFalse(W.ocr_pending(row))

    def test_dub_ocr_failure_keeps_the_text_index(self):
        import clipper as c
        it = item(self.src, streams([("jpn", ""), ("eng", "English (Netflix Dub)")]))
        with mock.patch.object(X, "ocr_tracks", side_effect=c.ClipError("image subtitles too large to read")):
            res = X.ingest_item(it, "eng", ocr=True)
        self.assertEqual([t.id for t in res.index], ["3"])      # not an error row
        self.assertIsNone(res.dub_note)                          # and not tried again for this file version
        with mock.patch.object(X, "ocr_tracks", side_effect=AssertionError("OCR again")):
            self.assertIsNone(X.ingest_item(it, "eng", ocr=True).dub_note)

    def test_titles_from_the_file_when_the_listing_has_none(self):
        # Tautulli's streams carry no titles (an anime film):
        # the file's own headers give them, once, kept with the stored tracks.
        import json, subprocess
        probe = {"streams": [{"codec_type": "video"},
                             {"codec_type": "audio", "tags": {"title": "Harbor Sound! Dub"}},
                             {"codec_type": "audio", "tags": {}},
                             {"codec_type": "subtitle", "tags": {"title": "Full Subtitles"}},
                             {"codec_type": "subtitle", "tags": {"title": "English (SDH)"}}]}
        st = streams([("eng", ""), ("jpn", "")])
        for x in st:
            x.pop("title", None)
        it = item(self.src, st)
        ran = mock.Mock(return_value=subprocess.CompletedProcess([], 0, stdout=json.dumps(probe)))
        with mock.patch.object(X.subprocess, "run", ran), mock.patch.object(X, "ocr_tracks", side_effect=self.ocr):
            res = X.ingest_item(it, "eng", ocr=True)
            X.ingest_item(it, "eng", read=False)
        self.assertEqual(ran.call_count, 1)                                # kept, not probed again
        by = {t.id: t for t in res.index}
        self.assertEqual(by["3"].script, "translation")                    # English first, but a dub: not the original
        self.assertEqual((by["4"].script, by["4"].name, by["4"].audio), ("dub", "Harbor Sound! dub", 0))

    def test_not_a_dub_file_or_not_a_dub_title(self):
        with mock.patch.object(X, "ocr_tracks", side_effect=AssertionError("OCR'd")):
            # An English film with a Chinese dub: English is the original.
            res = X.ingest_item(item(self.src, streams([("eng", ""), ("chi", "")])), "eng", ocr=True)
            self.assertIsNone(res.dub_note)
            # Full subtitles in image form: a copy of the text, not the dub's script.
            res = X.ingest_item(item(self.src, streams([("jpn", ""), ("eng", "")], "English [Full] (PGS)")), "eng", ocr=True)
            self.assertIsNone(res.dub_note)

    def test_labels_by_hand_cover_the_show(self):
        con = IX.open_index(":memory:")
        self.addCleanup(con.close)
        ep1 = item(self.src, streams([("jpn", ""), ("eng", "")]), kind="episode", rk="501")
        scope = X.set_track_label(con, ep1, "3", "translation", "Netflix subtitles")
        self.assertEqual(scope, "500")
        # Another episode laid out the same way (its own stream IDs) gets it too.
        ep2_streams = streams([("jpn", ""), ("eng", "")])
        for s in ep2_streams:
            s["id"] = s["id"] + 100 if s["type"] == "3" else s["id"]
        ep2 = item(self.src, ep2_streams, kind="episode", rk="502")
        self.assertEqual(X.track_labels(con, ep2), {"103": {"script": "translation", "name": "Netflix subtitles", "audio": None}})
        res = X.ingest_item(ep1, "eng", tlabels=X.track_labels(con, ep1))
        self.assertEqual((res.index[0].name, res.index[0].labelled), ("Netflix subtitles", True))
        self.assertEqual(res.view()["tracks"]["3"]["name"], "Netflix subtitles")
        X.set_track_label(con, ep1, "3", "commentary")
        res = X.ingest_item(ep1, "eng", tlabels=X.track_labels(con, ep1))
        self.assertEqual(res.view()["tracks"]["3"]["label"], "commentary")  # the form shows it again
        # A translation keeps the audio track whose voices it's for; only
        # its language is used.
        X.set_track_label(con, ep1, "3", "translation", None, 0)
        res = X.ingest_item(ep1, "eng", tlabels=X.track_labels(con, ep1))
        v = res.view()["tracks"]["3"]
        self.assertEqual((v["voices"], v["label_audio"], v["audio"]), ("jpn", 0, None))
        X.set_track_label(con, ep1, "3", "empty")
        res = X.ingest_item(ep1, "eng", tlabels=X.track_labels(con, ep1))
        self.assertEqual((res.view()["tracks"]["3"]["role"], res.index), ("empty", []))
        X.set_track_label(con, ep1, "3", None)
        self.assertEqual(X.track_labels(con, ep1), {})


if __name__ == "__main__":
    unittest.main()
