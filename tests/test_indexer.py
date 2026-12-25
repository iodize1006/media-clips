"""Tests for indexer.py: real ffmpeg reads of small generated MKVs, the
rules, stored raw tracks and the index. Skipped without ffmpeg.
Run: python3 tools/run_tests.py test_indexer"""
import os
import shutil
import subprocess
import tempfile
import unittest
from types import SimpleNamespace

import index_db as IX
import indexer as X
import ingest as I
from test_ingest import ass, dialogue, ed_block, titles

HAVE_FFMPEG = bool(shutil.which("ffmpeg"))


def make_mkv(path, subs, seconds=1400, audio=("eng", "jpn")):
    """subs: [(ass_text, lang, title, forced)]."""
    work = os.path.dirname(path)
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"color=black:s=32x18:r=1:d={seconds}"]
    for _ in audio:
        cmd += ["-f", "lavfi", "-i", f"anullsrc=r=8000:cl=mono:d={seconds}"]
    for i, (text, *_rest) in enumerate(subs):
        p = os.path.join(work, f"in{i}.ass")
        with open(p, "w") as f:
            f.write(text)
        cmd += ["-i", p]
    for i in range(1 + len(audio) + len(subs)):
        cmd += ["-map", str(i)]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-c:s", "copy"]
    for i, lang in enumerate(audio):
        cmd += [f"-metadata:s:a:{i}", f"language={lang}"]
    for i, (_t, lang, title, forced) in enumerate(subs):
        cmd += [f"-metadata:s:s:{i}", f"language={lang}", f"-metadata:s:s:{i}", f"title={title}"]
        if forced:
            cmd += [f"-disposition:s:{i}", "forced"]
    subprocess.run(cmd + [path], check=True)


def plex_item(path, subs, audio=("eng", "jpn"), sd=None, kind="episode", seconds=1400):
    """A clipper.Item-shaped object with Plex-style streams."""
    streams = [{"type": "1", "id": 1}]
    streams += [{"type": "2", "id": 10 + i, "audio_language_code": a} for i, a in enumerate(audio)]
    for i, (_t, lang, title, forced) in enumerate(subs):
        streams.append({"type": "3", "id": 100 + i, "subtitle_language_code": lang, "subtitle_codec": "ass",
                        "title": title, "subtitle_forced": "1" if forced else "0",
                        "selected": "1" if i == 0 else "0"})
    md = {"title": "Lamp / Lantern / Kettle", "section_id": 2, "grandparent_rating_key": 500,
          "parent_rating_key": 501, "parent_media_index": 1, "media_index": 3}
    return SimpleNamespace(src=path, part={"streams": streams}, sd=sd or {"audio_language_code": "eng"},
                           md=md, kind=kind, rating_key="503", duration=seconds)


TRANSLATED = [
    (ass(ed_block() + titles()), "eng", "e", False),
    (ass(dialogue(335, 101, 1287) + dialogue(5, 651, 922, style="Alt") + ed_block() + titles()), "jpn", "j", False),
]


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not installed")
class MistaggedTranslation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        cls.src = os.path.join(cls.dir, "Feather Town - S01E03.mkv")
        make_mkv(cls.src, TRANSLATED)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir)

    def setUp(self):
        self.raw = tempfile.mkdtemp()
        X.RAW_DIR = self.raw
        X._mem_raw.clear()

    def tearDown(self):
        shutil.rmtree(self.raw)

    def test_reads_both_tracks_once_and_picks_the_jpn_tagged_translation(self):
        item = plex_item(self.src, TRANSLATED)
        seen = []
        res = X.ingest_item(item, "eng", on_progress=seen.append)
        self.assertEqual(sorted(res.raw), ["100", "101"])
        self.assertIsNotNone(res.read_seconds)
        self.assertEqual([t.id for t in res.index], ["101"])
        self.assertEqual(res.index[0].script, "translation")
        self.assertEqual(res.dialogue.id, "101")
        self.assertTrue(seen and max(seen) > 0.5)
        v = res.view()
        self.assertEqual(v["dialogue"], "101")
        self.assertEqual(v["tracks"]["100"]["role"], "partial")    # signs/songs, not empty
        self.assertEqual(len(res.lines_for("101")), 340)
        # Hand-picked lyrics track still lists its lines.
        self.assertEqual(len(res.lines_for("100")), 30)

    def test_second_time_comes_from_stored_raw_tracks(self):
        item = plex_item(self.src, TRANSLATED)
        X.ingest_item(item, "eng")
        X._mem_raw.clear()
        again = X.ingest_item(item, "eng", read=False)
        self.assertIsNotNone(again)
        self.assertIsNone(again.read_seconds)
        self.assertEqual([t.id for t in again.index], ["101"])

    def test_read_false_without_raw_is_none(self):
        self.assertIsNone(X.ingest_item(plex_item(self.src, TRANSLATED), "eng", read=False))

    def test_written_to_the_index(self):
        item = plex_item(self.src, TRANSLATED)
        con = IX.open_index(os.path.join(self.raw, "idx.db"))
        self.assertFalse(X.is_current(con, item))
        n = X.write_index(con, item, X.ingest_item(item, "eng"))
        self.assertEqual(n, 340)
        self.assertTrue(X.is_current(con, item))
        row = con.execute("SELECT stream_id, script, language, show_key, episode_index, ingest_version"
                          " FROM media").fetchone()
        self.assertEqual(row, ("101", "translation", "eng", "500", 3, I.INGEST_VERSION))
        hits = con.execute("SELECT count(*) FROM lines_fts WHERE lines_fts MATCH ?", ('"old mill"',)).fetchone()[0]
        self.assertGreater(hits, 0)
        lyric = con.execute("SELECT count(*) FROM lines_fts WHERE lines_fts MATCH ?", ('"kaze ni nagare"',)).fetchone()[0]
        self.assertEqual(lyric, 0)
        # Writing again replaces, not duplicates.
        X.write_index(con, item, X.ingest_item(item, "eng"))
        self.assertEqual(con.execute("SELECT count(*) FROM lines").fetchone()[0], 340)
        con.close()

    def test_new_rules_rewrite_from_stored_tracks(self):
        # A rules change (INGEST_VERSION) makes the index stale; the stored
        # raw tracks re-clean it without reading the file.
        item = plex_item(self.src, TRANSLATED)
        con = IX.open_index(os.path.join(self.raw, "idx.db"))
        X.write_index(con, item, X.ingest_item(item, "eng"))
        was = I.INGEST_VERSION
        try:
            I.INGEST_VERSION = was + 1
            self.assertFalse(X.is_current(con, item))
            res = X.ingest_item(item, "eng", read=False)
            self.assertIsNone(res.read_seconds)
            X.write_index(con, item, res)
            self.assertTrue(X.is_current(con, item))
        finally:
            I.INGEST_VERSION = was
        con.close()

    def test_reclean_keeps_line_ids_and_matches_a_fresh_write(self):
        # Same times, a few texts changed -> the same ids, only those rows
        # rewritten, and the result identical to writing from scratch.
        item = plex_item(self.src, TRANSLATED)
        con = IX.open_index(os.path.join(self.raw, "idx.db"))
        res = X.ingest_item(item, "eng")
        X.write_index(con, item, res)
        ids0 = [r[0] for r in con.execute("SELECT id FROM lines ORDER BY id")]
        mid0 = con.execute("SELECT id FROM media").fetchone()[0]
        t = res.index[0]
        t.lines = [(a, b, (txt + " Indeed.") if k % 10 == 0 else txt) for k, (a, b, txt) in enumerate(t.lines)]
        churn0 = int(con.execute("SELECT value FROM meta WHERE key = ?", (IX.CHURN_KEY,)).fetchone()[0])
        X.write_index(con, item, res)
        self.assertEqual([r[0] for r in con.execute("SELECT id FROM lines ORDER BY id")], ids0)
        self.assertEqual(con.execute("SELECT id FROM media").fetchone()[0], mid0)
        churn1 = int(con.execute("SELECT value FROM meta WHERE key = ?", (IX.CHURN_KEY,)).fetchone()[0])
        self.assertEqual(churn1 - churn0, 34)                     # only the changed lines
        fresh = IX.open_index(os.path.join(self.raw, "fresh.db"))
        X.write_index(fresh, item, res)
        q = "SELECT start_ms, end_ms, text, plain FROM lines ORDER BY id"
        self.assertEqual(con.execute(q).fetchall(), fresh.execute(q).fetchall())
        for c in (con, fresh):
            hits = [r[0] for r in c.execute("SELECT l.start_ms FROM lines_fts JOIN lines l ON l.id = lines_fts.rowid"
                                            " WHERE lines_fts MATCH ? ORDER BY l.start_ms", ('"indeed"',))]
            self.assertEqual(len(hits), 34)
            c.execute("INSERT INTO lines_fts (lines_fts) VALUES ('integrity-check')")
        # A track whose times changed is replaced.
        t.lines = t.lines[1:]
        X.write_index(con, item, res)
        self.assertEqual(con.execute("SELECT count(*) FROM lines").fetchone()[0], 339)
        self.assertEqual(con.execute("SELECT count(*) FROM media").fetchone()[0], 1)
        con.execute("INSERT INTO lines_fts (lines_fts) VALUES ('integrity-check')")
        con.close()
        fresh.close()

    def test_no_text_is_recorded(self):
        subs = [TRANSLATED[0]]
        src = os.path.join(self.raw, "only-lyrics.mkv")
        make_mkv(src, subs, seconds=1400)
        item = plex_item(src, subs)
        con = IX.open_index(os.path.join(self.raw, "idx.db"))
        X.write_index(con, item, X.ingest_item(item, "eng"))
        state, note = con.execute("SELECT state, note FROM files").fetchone()
        self.assertEqual(state, "no_text")
        self.assertIn("track 100", note)
        con.close()

    def test_watched_with_its_own_track_on(self):
        # Subtitles on with track `j` (tagged jpn): Dialogue mode lists it.
        sd = {"audio_language_code": "jpn", "subtitles": "1", "subtitle_codec": "ass",
              "subtitle_language_code": "jpn"}
        res = X.ingest_item(plex_item(self.src, TRANSLATED, sd=sd), "eng")
        self.assertEqual(res.dialogue.id, "101")



class CaptionsInVideo(unittest.TestCase):
    """Some WEB-DLs list an eia_608 stream before the SRT; ffmpeg has no
    stream for captions inside the video."""

    def test_cc_takes_no_ffmpeg_slot(self):
        import clipper as c
        streams = [{"type": "3", "id": 1, "subtitle_codec": "eia_608", "subtitle_language_code": "eng"},
                   {"type": "3", "id": 2, "subtitle_codec": "srt", "subtitle_language_code": "eng"},
                   {"type": "3", "id": 3, "subtitle_codec": "srt", "subtitle_location": "external"}]
        item = SimpleNamespace(part={"streams": streams})
        self.assertEqual([t["pos"] for t in c.subtitle_tracks(item)], [None, 0, None])
        self.assertEqual(c.pick_subtitle(streams, True, force_id=2)[1], 0)


if __name__ == "__main__":
    unittest.main()
