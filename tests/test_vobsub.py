"""Tests for vobsub.py (DVD image subtitles) and the VobSub OCR source in indexer.py.

Synthetic VobSub from tools/vobsub_make.py; the OCR tests need Tesseract
with eng (in the app image). Run: python3 tools/run_tests.py test_vobsub
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import index_db as IX
import indexer as X
import ingest as I
import pgs
import vobsub as V
import worker as W

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))
import vobsub_make as M  # noqa: E402

SAMPLE = os.path.join(HERE, "testdata", "ocr_sample.srt")
HAVE_FFMPEG = bool(shutil.which("ffmpeg"))
HAVE_OCR = pgs.available("eng")


def cues():
    with open(SAMPLE, encoding="utf-8") as f:
        return M.P.parse_srt(f.read())


def spu_for(text, swap=False, alpha=(0, 15, 15, 15), dur=2000):
    x, y, img = M.P.render(text, 720, 480, M.P._first(M.P.FONTS), M.P._first(M.P.ITALIC_FONTS), 27)
    vals = M.quantize(img, swap)
    return M.make_spu(vals, x, y, img.width, img.height, dur, alpha), vals, (x, y, img.width, img.height)


def track_of(cs, work, style="white", swap=False):
    idx = os.path.join(work, "t.idx")
    M.make_idx_sub(cs, idx, style, swap)
    mks = os.path.join(work, "t.mks")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", idx, "-map", "0:s", "-c:s", "copy", "-f", "matroska", mks],
                   check=True)
    with open(mks, "rb") as f:
        return V.read_mks(f.read())


class SPU(unittest.TestCase):
    def test_round_trip(self):
        pkt, vals, (x, y, w, h) = spu_for("The lamp needs oil before sundown.")
        s = V.parse_spu(pkt)
        self.assertEqual(s.box, (x, y, x + w - 1, y + h - 1))
        self.assertEqual((s.start_ms, abs(s.stop_ms - 2000) < 12), (0, True))
        self.assertEqual(V.rle_decode(pkt, s.offsets, w, h), vals)

    def test_odd_height_and_long_runs(self):
        w, h = 700, 7
        vals = bytes(([1] * 300 + [0] * 100 + [2] * 300) * h)
        pkt = M.make_spu(vals, 10, 20, w, h, 1000)
        s = V.parse_spu(pkt)
        self.assertEqual(V.rle_decode(pkt, s.offsets, w, h), vals)

    def test_garbage_is_refused(self):
        for bad in (b"", b"\x00\x02", b"\x00\x10\x00\x20" + bytes(12), bytes(range(40))):
            with self.assertRaises(V.VobSubError):
                V.parse_spu(bad)

    def test_truncated_rle_doesnt_crash(self):
        pkt, vals, (x, y, w, h) = spu_for("Write it down.")
        s = V.parse_spu(pkt)
        self.assertEqual(len(V.rle_decode(pkt[:len(pkt) // 3], s.offsets, w, h)), w * h)


class Limits(unittest.TestCase):
    def test_box_past_the_picture_is_dropped(self):
        vals = bytes(1 if 2 <= i % 10 <= 7 and 2 <= i // 10 <= 7 else 0 for i in range(100))   # a square of text
        pkt = M.make_spu(vals, 715, 475, 10, 10, 1000)       # runs past 720x480
        s = V.parse_spu(pkt)
        self.assertIsNone(V.bitmap(s, pkt, None, (720, 480), 0, 1000))
        pkt = M.make_spu(vals, 600, 400, 10, 10, 1000)
        self.assertIsNotNone(V.bitmap(V.parse_spu(pkt), pkt, None, (720, 480), 0, 1000))

    def test_header_canvas_capped(self):
        self.assertEqual(V.parse_header("size: 4096x4096")[0], V.DEFAULT_SIZE)


class Ink(unittest.TestCase):
    """The text colour is found from the picture, whatever the values or palette."""

    def ink(self, swap=False, palette=None, alpha=(0, 15, 15, 15)):
        pkt, vals, (x, y, w, h) = spu_for("Did you bring the spare wicks?", swap, alpha)
        s = V.parse_spu(pkt)
        return V.ink_values(vals, w, h, s.alpha, s.colors, palette)

    def test_fill_found(self):
        self.assertEqual(self.ink(), {1})
        self.assertEqual(self.ink(swap=True), {2})

    def test_antialias_joins_the_fill_when_the_palette_says_so(self):
        pal = [(0, 0, 0), (240, 240, 240), (10, 10, 10), (200, 200, 200)] + [(0, 0, 0)] * 12
        self.assertEqual(self.ink(palette=pal), {1, 3})
        pal[3] = (60, 60, 60)
        self.assertEqual(self.ink(palette=pal), {1})

    def test_lying_palette_ignored(self):
        self.assertEqual(self.ink(palette=[(128, 128, 128)] * 16), {1})

    def test_opaque_background(self):
        # A boxed subtitle: nothing transparent; the edges show what the background is.
        self.assertEqual(self.ink(alpha=(15, 15, 15, 15)), {1})


class Header(unittest.TestCase):
    def test_parse(self):
        size, pal = V.parse_header("size: 720x576\npalette: 000000, ffffff, 808080\n")
        self.assertEqual(size, (720, 576))
        self.assertEqual(pal[:3], [(0, 0, 0), (255, 255, 255), (128, 128, 128)])
        self.assertEqual(len(pal), 16)
        self.assertEqual(V.parse_header(""), (V.DEFAULT_SIZE, None))
        self.assertEqual(V.parse_header("size: 99999x1\npalette: zz")[0], V.DEFAULT_SIZE)


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg missing")
class Matroska(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.work)

    def test_packets_and_times(self):
        cs = cues()[:20]
        tracks = track_of(cs, self.work)
        self.assertEqual(len(tracks), 1)
        t = next(iter(tracks.values()))
        self.assertEqual((t.codec, I.lang_norm(t.lang), len(t.packets)), ("S_VOBSUB", "eng", 20))
        self.assertIn("palette:", t.header)
        bms = V.to_bitmaps(t)
        self.assertEqual(len(bms), 20)
        for b, (a, e, _) in zip(bms, cs):
            self.assertLess(abs(b.start_ms - a), 12)
            self.assertLess(abs(b.end_ms - e), 15)
            self.assertEqual(b.canvas, (720, 480))
            self.assertGreater(b.y, 300)                  # bottom of the picture

    def test_top_lines_stay_on_top(self):
        t = next(iter(track_of([(0, 1000, "{\\an8}NORTH HARBOR"), (1500, 2500, "Hello.")], self.work).values()))
        a, b = V.to_bitmaps(t)
        self.assertLess(a.y, 100)
        self.assertGreater(b.y, 300)

    def test_corrupt_file(self):
        self.assertEqual(V.read_mks(b""), {})
        self.assertEqual(V.read_mks(b"\x1a\x45\xdf\xa3\x84junk" + bytes(50)), {})


@unittest.skipUnless(HAVE_OCR and HAVE_FFMPEG, "tesseract or ffmpeg missing")
class OCR(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.work)

    def check(self, style, swap=False):
        cs = cues()[:30]
        t = next(iter(track_of(cs, self.work, style, swap).values()))
        lines, _ = I.clean(I.parse_ass(V.ocr_track(t)))
        ref = [pgs.tidy(x.replace("<i>", "").replace("</i>", "").replace("\n", " ")) for _, _, x in cs
               if "{\\an8}" not in x and "♪" not in x]
        got = [ln[2].replace("\\N", " ") for ln in lines]
        norm = lambda s: " ".join(s.lower().replace("\\n", " ").split())
        wrong = sum(1 for r in ref if norm(r) not in {norm(g) for g in got})
        self.assertLessEqual(wrong, 2, list(zip(ref, got)))

    def test_white(self):
        self.check("white")

    def test_yellow_swapped(self):
        self.check("yellow", swap=True)

    def test_dark_text_light_outline(self):
        self.check("inverted")

    def test_sidecar(self):
        idx = os.path.join(self.work, "Show.S01E01.en.idx")
        M.make_idx_sub([(1000, 3000, "Somebody had to.")], idx)
        ass = V.read_idx(idx, "eng", "eng")
        self.assertIn("Somebody had to.", ass)


class Candidates(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.src = os.path.join(self.dir, "Show.S01E01.mkv")
        open(self.src, "w").close()

    def tearDown(self):
        shutil.rmtree(self.dir)

    def item(self, *subs):
        streams = [{"type": "1", "id": 1}, {"type": "2", "id": 2, "audio_language_code": "eng"}]
        for k, (codec, ext, lang, title) in enumerate(subs):
            s = {"type": "3", "id": 10 + k, "subtitle_language_code": lang, "subtitle_codec": codec,
                 "title": title, "subtitle_forced": "0", "selected": "0"}
            if ext:
                s["subtitle_location"] = "external"
            streams.append(s)
        return SimpleNamespace(src=self.src, sd={}, part={"streams": streams})

    def touch(self, *names):
        for n in names:
            open(os.path.join(self.dir, n), "w").close()

    def test_embedded_vobsub_and_pgs(self):
        it = self.item(("vobsub", False, "eng", ""), ("pgs", False, "eng", ""), ("vobsub", False, "eng", "Commentary"))
        self.assertEqual([(t["codec"], t["pos"]) for t in X.ocr_candidates(it)], [("vobsub", 0), ("pgs", 1)])

    def test_sidecar_needs_its_files(self):
        it = self.item(("vobsub", True, "eng", ""))
        self.assertEqual(X.ocr_candidates(it), [])
        self.touch("Show.S01E01.en.idx")                 # no .sub: not usable
        self.assertEqual(X.ocr_candidates(it), [])
        self.touch("Show.S01E01.en.sub")
        self.assertEqual([t["idx"] for t in X.ocr_candidates(it)], [os.path.join(self.dir, "Show.S01E01.en.idx")])

    def test_language_from_the_suffix_only(self):
        src = os.path.join(self.dir, "Show.It.Fr.S01E01.mkv")
        names = ["Show.It.Fr.S01E01.en.idx", "Show.It.Fr.S01E01.de.idx"]
        paths = [os.path.join(self.dir, n) for n in names]
        self.assertTrue(X.pick_idx(paths, "fre", src) is None)          # "Fr" in the title isn't a tag
        self.assertTrue(X.pick_idx(paths, "ger", src).endswith(".de.idx"))

    def test_broken_sidecar_keeps_the_embedded_tracks(self):
        it = SimpleNamespace(src=self.src)
        tracks = [{"id": 10, "codec": "pgs", "pos": 0, "lang": "eng"},
                  {"id": 11, "codec": "vobsub", "pos": None, "lang": "eng", "idx": "/x/broken.idx"}]
        with mock.patch.object(pgs, "read_tracks", return_value={0: "ASS"}), \
                mock.patch.object(V, "read_idx", side_effect=V.VobSubError("bad .sub")):
            out, _, _ = X.ocr_tracks(it, tracks, "eng")
        self.assertEqual(out, {"10": "ASS", "11": ""})

    def test_multi_language_idx_picks_by_two_letter_code(self):
        # An .idx names its languages "it", "pt": want "ita" must find "it",
        # not fall back to the first language (here English).
        tracks = {1: SimpleNamespace(lang="en"), 2: SimpleNamespace(lang="it"), 3: SimpleNamespace(lang="pt")}
        with mock.patch.object(V, "_extract"), mock.patch.object(V, "read_mks", return_value=tracks), \
                mock.patch("builtins.open", mock.mock_open(read_data=b"")), \
                mock.patch.object(V, "ocr_track", side_effect=lambda t, lang, progress: t.lang):
            self.assertEqual(V.read_idx("/x/Film.idx", "eng", "ita"), "it")
            self.assertEqual(V.read_idx("/x/Film.idx", "eng", "por"), "pt")
            self.assertEqual(V.read_idx("/x/Film.idx", "eng", "eng"), "en")
            self.assertEqual(V.read_idx("/x/Film.idx", "eng", "swe"), "en")       # none: the first

    def test_pick_idx_by_language(self):
        self.touch("Show.S01E01.en.idx", "Show.S01E01.en.sub", "Show.S01E01.fr.idx", "Show.S01E01.fr.sub",
                   "Show.S01E01.Extra.en.idx", "Show.S01E01.Extra.en.sub")
        paths = X.idx_sidecars(self.src)
        self.assertEqual(len(paths), 2)                  # another file's sidecar isn't this one's
        self.assertTrue(X.pick_idx(paths, "fre").endswith(".fr.idx"))
        self.assertTrue(X.pick_idx(paths, "eng").endswith(".en.idx"))
        self.assertIsNone(X.pick_idx(paths, "spa"))


class Pending(unittest.TestCase):
    """A no-text row gets one more look with OCR only if it was written with OCR off."""

    def test_notes(self):
        with mock.patch.object(X, "OCR_ENABLED", True):
            p = lambda note: W.ocr_pending((1, 1, "no_text", note))
            self.assertFalse(p("image subtitles only (vobsub); " + X.NO_OCR_TRACK))
            self.assertFalse(p("image subtitles only (pgs); OCR: no image subtitle track it can read"))
            self.assertFalse(p("no subtitles; OCR: no image subtitle track it can read"))
            self.assertTrue(p("image subtitles only (vobsub)"))       # written with OCR off
        with mock.patch.object(X, "OCR_ENABLED", False):
            self.assertFalse(W.ocr_pending((1, 1, "no_text", "image subtitles only (vobsub)")))

    def test_cost(self):
        st = [{"streamType": 2, "languageCode": "eng"},
              {"streamType": 3, "codec": "vobsub", "languageCode": "eng", "index": 2}]
        with mock.patch.object(X, "OCR_ENABLED", True):
            self.assertEqual(W.cost(st), "ocr")
        with mock.patch.object(X, "OCR_ENABLED", False):
            self.assertEqual(W.cost(st), "no_text")


@unittest.skipUnless(HAVE_OCR and HAVE_FFMPEG, "tesseract or ffmpeg missing")
class IndexerOCR(unittest.TestCase):
    """A VobSub-only DVD rip: OCR lines land in the index as source 'ocr' and are reused."""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        cls.src = os.path.join(cls.dir, "Lantern Quay (1999).mkv")
        idx = os.path.join(cls.dir, "t.idx")
        M.make_idx_sub(cues(), idx)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=black:s=64x36:r=1:d=360",
                        "-f", "lavfi", "-i", "anullsrc=r=8000:cl=mono:d=360", "-i", idx,
                        "-map", "0", "-map", "1", "-map", "2", "-c:v", "libx264", "-preset", "ultrafast",
                        "-c:a", "aac", "-c:s", "copy", "-metadata:s:s:0", "language=eng", cls.src], check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir)

    def setUp(self):
        self.raw = tempfile.mkdtemp()
        X.RAW_DIR = self.raw
        X._mem_raw.clear()
        self.item = SimpleNamespace(
            src=self.src, sd={"audio_language_code": "eng"}, kind="movie", rating_key="901", duration=360,
            md={"title": "Lantern Quay", "section_id": 1, "media_type": "movie", "year": 1999},
            part={"streams": [{"type": "1", "id": 1}, {"type": "2", "id": 2, "audio_language_code": "eng"},
                              {"type": "3", "id": 3, "subtitle_language_code": "eng", "subtitle_codec": "vobsub",
                               "title": "", "subtitle_forced": "0", "selected": "0"}]})

    def tearDown(self):
        shutil.rmtree(self.raw)

    def test_ocr_indexes_and_is_reused(self):
        res = X.ingest_item(self.item, "eng", ocr=True)
        self.assertEqual(len(res.index), 1)
        self.assertEqual(res.index[0].codec, "vobsub")
        self.assertGreater(len(res.index[0].lines), 100)
        con = IX.open_index(":memory:")
        X.write_index(con, self.item, res)
        self.assertEqual(con.execute("SELECT source FROM media").fetchone()[0], "ocr")
        n = con.execute("SELECT count(*) FROM lines_fts WHERE lines_fts MATCH '\"keepers log\"'").fetchone()[0]
        self.assertEqual(n, 1)
        self.assertEqual(con.execute("SELECT title FROM files").fetchone()[0], "Lantern Quay (1999)")
        with mock.patch.object(pgs, "ocr", side_effect=AssertionError("OCR again")):
            self.assertEqual(len(X.ingest_item(self.item, "eng").index), 1)
            self.assertEqual(len(X.ingest_item(self.item, "eng", read=False).index), 1)

    def test_without_ocr_nothing(self):
        self.assertEqual(X.ingest_item(self.item, "eng").index, [])

    def test_phases_copy_then_ocr(self):
        """The read-on-open clock's steps for VobSub too."""
        seen = []
        res = X.ingest_item(self.item, "eng", ocr=True, on_phase=lambda ph, f: seen.append((ph, f)))
        self.assertEqual(len(res.index), 1)
        phases = [ph for ph, _ in seen]
        self.assertEqual(phases.index("count"), phases.count("copy"))
        self.assertEqual(phases.index("ocr"), phases.count("copy") + 1)
        self.assertGreater(dict(seen)["count"], 0)
        self.assertEqual([f for ph, f in seen if ph == "copy"][-1], 1.0)


class TidyDvd(unittest.TestCase):
    """Misreads of the kinds seen on real DVDs."""

    def test_capital_i(self):
        cases = {
            "{ am quite ready.": "I am quite ready.",
            "{ alone can carry the lamp\\Nup all those stairs now.": "I alone can carry the lamp\\Nup all those stairs now.",
            "They won't have a seat for us\\Nif {vana drives!": "They won't have a seat for us\\Nif Ivana drives!",
            "Look, there's a spare key\\Nat [ngrid's cousin's bakery...": "Look, there's a spare key\\Nat Ingrid's cousin's bakery...",
            "Is this the Marrow [Il ferry?": "Is this the Marrow III ferry?",
        }
        for got, want in cases.items():
            self.assertEqual(V.tidy_dvd(got), want, got)

    def test_question_mark(self):
        cases = {
            "He does”?": "He does?",
            "Are you okay”?": "Are you okay?",
            "When did they unload\\Nthese crates”?": "When did they unload\\Nthese crates?",
            "Huh?! You mean...”": "Huh?! You mean...",
        }
        for got, want in cases.items():
            self.assertEqual(V.tidy_dvd(got), want, got)

    def test_left_alone(self):
        for text in ("[SIGHS]", "[BLOWS LANDING\\NAND MARCO GROANING]", "[IN SPANISH]\\NSon.",
                     "\"Tunnel?\\NWhat tunnel is that”", "You careless—!", "vossa kerrel",
                     "Illegal, I'll say.", "", "Wait!"):
            self.assertEqual(V.tidy_dvd(text), text, text)


if __name__ == "__main__":
    unittest.main()
