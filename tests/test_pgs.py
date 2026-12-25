"""Tests for pgs.py (PGS reading and OCR) and the OCR source in indexer.py.

Synthetic PGS from tools/pgs_make.py; the OCR tests need Tesseract with
the English model and are skipped without it (the app image has it).
Run: python3 tools/run_tests.py test_pgs
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from PIL import Image

import index_db as IX
import indexer as X
import ingest as I
import pgs
import worker as W

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import pgs_make as M  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
SAMPLE = os.path.join(HERE, "testdata", "ocr_sample.srt")
HAVE_FFMPEG = bool(shutil.which("ffmpeg"))
HAVE_OCR = pgs.available("eng")


def cues():
    with open(SAMPLE, encoding="utf-8") as f:
        return M.parse_srt(f.read())


class RLE(unittest.TestCase):
    def test_round_trip(self):
        w, h = 300, 7
        idx = bytes(((x // 3) % 5 if y % 2 else (0 if x < 150 else 9)) for y in range(h) for x in range(w))
        self.assertEqual(pgs.rle_decode(M.rle_encode(idx, w, h), w, h), idx)

    def test_long_runs(self):
        w, h = 5000, 2
        idx = bytes([0] * 4000 + [7] * 1000 + [7] * 5000)
        self.assertEqual(pgs.rle_decode(M.rle_encode(idx, w, h), w, h), idx)

    def test_truncated_data_does_not_crash(self):
        data = M.rle_encode(bytes([3] * 100), 100, 1)
        self.assertEqual(len(pgs.rle_decode(data[:-3], 100, 1)), 100)


class Parse(unittest.TestCase):
    def setUp(self):
        self.cues = [(1000, 2500, "Hello there."), (3000, 4200, "{\\an8}A SIGN"), (5000, 6000, "Bye.")]
        self.data = M.make_sup(self.cues, 1080)

    def test_times_and_positions(self):
        bm = pgs.parse_sup(self.data)
        self.assertEqual([(b.start_ms, b.end_ms) for b in bm], [(a, b) for a, b, _ in self.cues])
        self.assertEqual(bm[0].canvas, (1920, 1080))
        self.assertGreater(bm[0].y, 800)          # bottom
        self.assertLess(bm[1].y, 200)             # \an8: top
        self.assertEqual(bm[0].image.mode, "LA")

    def _full_screen(self, cues):
        """Each line sent as a full-screen object, as some discs do."""
        font, it = M._first(M.FONTS), M._first(M.ITALIC_FONTS)
        out, parts = b"", []
        for n, (a, b, text) in enumerate(cues):
            x, y, img = M.render(text, 1920, 1080, font, it, 52)
            full = Image.new(img.mode, (1920, 1080), (0, 0, 0, 0) if img.mode == "RGBA" else 0)
            full.paste(img, (x, y))
            bx = img.getchannel("A").getbbox()
            parts.append((x + bx[0], y + bx[1], (bx[2] - bx[0], bx[3] - bx[1])))
            out += M.display_set(a, 2 * n, 1920, 1080, (0, 0, full)) + M.display_set(b, 2 * n + 1, 1920, 1080, None)
        return out, parts

    def test_full_screen_objects_are_kept_cropped(self):
        """Held whole, a remux's full-screen objects can pass 8 GB."""
        data, parts = self._full_screen(self.cues)
        bm = pgs.parse_sup(data)
        self.assertEqual(len(bm), 3)
        for b, (x, y, (w, h)) in zip(bm, parts):
            self.assertLess(b.image.width * b.image.height, 1920 * 1080 // 10)     # not the whole screen
            self.assertLessEqual(abs(b.x - x) + abs(b.y - y), 4)                   # where the text is
            self.assertLessEqual(abs(b.image.width - w), 4)
        self.assertGreater(bm[0].y, 800)
        self.assertLess(bm[1].y, 200)

    def test_iter_sup_gives_each_bitmap_as_it_ends(self):
        # The stream is read lazily: the first bitmap comes out once the
        # second display set ends it, before the rest is parsed.
        it = pgs.iter_sup(self.data)
        first = next(it)
        self.assertEqual((first.start_ms, first.end_ms), (1000, 2500))
        rest = list(it)
        self.assertEqual([(b.start_ms, b.end_ms) for b in [first] + rest],
                         [(b.start_ms, b.end_ms) for b in pgs.parse_sup(self.data)])

    def test_count_sup_matches_the_pictures_read(self):
        self.assertEqual(pgs.count_sup(self.data), len(pgs.parse_sup(self.data)))
        self.assertEqual(pgs.count_sup(b""), 0)

    def test_palette_only_update_keeps_the_bitmap(self):
        # A fade: the same object re-presented with a palette update must
        # not end the bitmap or add a second one.
        x, y, img = M.render("Fading out", 1920, 1080, M._first(M.FONTS), M._first(M.ITALIC_FONTS), 52)
        ds = M.display_set(1000, 0, 1920, 1080, (x, y, img))
        upd = bytearray(M.display_set(1500, 1, 1920, 1080, (x, y, img)))
        # Set palette_update_flag in the PCS (byte 13+8 of the first segment).
        upd[13 + 8] = 0x80
        data = ds + bytes(upd) + M.display_set(2000, 2, 1920, 1080, None)
        bm = pgs.parse_sup(data)
        self.assertEqual([(b.start_ms, b.end_ms) for b in bm], [(1000, 2000)])

    def test_garbage_between_segments(self):
        bm = pgs.parse_sup(b"\x00\x01junk" + self.data + b"PG\x00")
        self.assertEqual(len(bm), 3)

    def test_huge_object_is_skipped_not_allocated(self):
        import struct
        seg = lambda typ, payload: b"PG" + struct.pack(">IIBH", 90000, 0, typ, len(payload)) + payload
        pcs = struct.pack(">HHBHBBBB", 1920, 1080, 0x10, 0, 0x80, 0, 0, 1) + struct.pack(">HBBHH", 0, 0, 0, 0, 0)
        ods = struct.pack(">HBB", 0, 0, 0xC0) + bytes([0, 0, 4]) + struct.pack(">HH", 65535, 65535) + b"\x01\x01\x01\x01"
        data = seg(0x16, pcs) + seg(0x14, bytes([0, 0, 1, 235, 128, 128, 255])) + seg(0x15, ods) + seg(0x80, b"")
        self.assertEqual(pgs.parse_sup(data), [])

    def _reshown(self, n, alpha=0, epoch_every=0):
        """One 400x300 object of one-pixel runs, then n more display sets
        that show it again (45 bytes each): a hostile stream."""
        import struct
        seg = lambda pts, typ, payload: b"PG" + struct.pack(">IIBH", pts * 90, 0, typ, len(payload)) + payload
        w, h = 400, 300
        rle = (b"\x01\x02" * (w // 2) + b"\x00\x00") * h
        body = struct.pack(">HH", w, h) + rle
        n3 = len(body).to_bytes(3, "big")
        chunks = [body[:65535 - 7]] + [body[i:i + 65531] for i in range(65535 - 7, len(body), 65531)]
        ods = b"".join(seg(0, 0x15, struct.pack(">HBB", 0, 0, (0x80 if k == 0 else 0) | (0x40 if k == len(chunks) - 1 else 0))
                           + (n3 if k == 0 else b"") + ch) for k, ch in enumerate(chunks))
        pds = seg(0, 0x14, bytes([0, 0, 1, 235, 128, 128, alpha, 2, 16, 128, 128, alpha]))
        pcs = lambda pts, state: seg(pts, 0x16, struct.pack(">HHBHBBBB", 1920, 1080, 0x10, 0, state, 0, 0, 1)
                                     + struct.pack(">HBBHH", 0, 0, 0, 100, 700))
        data = pcs(0, 0x80) + pds + ods + seg(0, 0x80, b"")
        for k in range(1, n + 1):
            data += pcs(k * 1000, 0) + seg(k * 1000, 0x80, b"")
        return data

    def test_reshown_object_is_decoded_once(self):
        data = self._reshown(200)
        with mock.patch.object(pgs, "rle_decode", wraps=pgs.rle_decode) as dec:
            self.assertEqual(pgs.parse_sup(data), [])          # transparent: nothing to OCR
        self.assertEqual(dec.call_count, 1)
        # Shown, the same picture comes out once per display set.
        bm = pgs.parse_sup(self._reshown(5, alpha=255))
        self.assertEqual([(b.start_ms, b.end_ms) for b in bm], [(k * 1000, (k + 1) * 1000) for k in range(5)]
                         + [(5000, 15000)])
        self.assertTrue(all(b.image.size == (400, 300) for b in bm))

    def test_decoding_is_bounded(self):
        # With no room to keep decoded objects, re-showing costs a decode
        # each time: the track fails once past the budget, never runs on.
        data = self._reshown(50)
        with mock.patch.object(pgs, "DECODE_CACHE", 0), mock.patch.object(pgs, "DECODE_SLACK", 1_000_000), \
                mock.patch.object(pgs, "rle_decode", wraps=pgs.rle_decode) as dec:
            with self.assertRaises(pgs.PGSError):
                pgs.parse_sup(data)
        self.assertLess(dec.call_count, 50)

    def test_forced_flag_has_no_crop_rectangle(self):
        # Two objects, the first flagged forced (0x40): no 8-byte crop block may be read.
        x, y, img = M.render("Top", 1920, 1080, M._first(M.FONTS), M._first(M.ITALIC_FONTS), 52)
        one = M.display_set(1000, 0, 1920, 1080, (x, 100, img))
        # Patch the composition object's flag byte to 0x40 (forced).
        b = bytearray(one)
        b[13 + 11 + 3] = 0x40
        bm = pgs.parse_sup(bytes(b) + M.display_set(2000, 1, 1920, 1080, None))
        top = 100 + img.getchannel("A").getbbox()[1]          # the visible part (bitmaps are kept cropped)
        self.assertEqual([(m.start_ms, m.y) for m in bm], [(1000, top)])

    def test_crop_larger_than_its_picture_is_clamped(self):
        # Unclamped, a corrupt 65535x65535 crop rectangle raises Pillow's
        # DecompressionBombError and fails the whole file's read.
        import struct
        x, y, img = M.render("Cropped", 1920, 1080, M._first(M.FONTS), M._first(M.ITALIC_FONTS), 52)
        b = bytearray(M.display_set(1000, 0, 1920, 1080, (x, y, img)))
        n = struct.unpack(">H", b[11:13])[0]
        pcs = bytearray(b[13:13 + n])
        pcs[11 + 3] |= 0x80                                     # the object is cropped
        pcs += struct.pack(">HHHH", 0, 0, 65535, 65535)
        b = b[:11] + struct.pack(">H", len(pcs)) + pcs + b[13 + n:]
        bm = pgs.parse_sup(bytes(b) + M.display_set(2000, 1, 1920, 1080, None))
        self.assertEqual([(m.start_ms, m.end_ms) for m in bm], [(1000, 2000)])
        self.assertLessEqual(bm[0].image.width, img.width)

    def test_thin_wide_picture_stays_under_tesseracts_limit(self):
        # Without a limit, a 700x1 bar is scaled to 33,632 px wide.
        bar = Image.new("LA", (700, 1), (255, 255))
        self.assertLess(pgs.prepare(bar).width, 32767)

    def test_a_refused_picture_costs_only_itself(self):
        calls = []

        def batch(images, lang):
            calls.append(len(images))
            if any(im.width == 99 for im in images):
                raise pgs.PGSError("tesseract failed: Image too large")
            return [f"line {len(calls)}"] * len(images)
        good = [SimpleNamespace(image=Image.new("L", (50, 40), 255)) for _ in range(3)]
        bad = SimpleNamespace(image=Image.new("L", (99, 40), 255))
        with mock.patch.object(pgs, "_ocr_batch", side_effect=batch), \
                mock.patch.object(pgs, "BATCH", 10), mock.patch.object(pgs, "OCR_THREADS", 1):
            with self.assertLogs("uvicorn.error", "WARNING"):
                out = pgs.ocr(good + [bad], prep=lambda im: im)
        self.assertEqual(len(out), 4)
        self.assertEqual(out[3], "")
        self.assertTrue(all(out[:3]))

    def test_a_broken_tesseract_still_fails_the_read(self):
        imgs = [SimpleNamespace(image=Image.new("L", (50, 40), 255)) for _ in range(3)]
        with mock.patch.object(pgs, "_ocr_batch", side_effect=pgs.PGSError("tesseract failed: no eng.traineddata")), \
                mock.patch.object(pgs, "BATCH", 10), mock.patch.object(pgs, "OCR_THREADS", 1):
            with self.assertLogs("uvicorn.error", "WARNING"), self.assertRaises(pgs.PGSError):
                pgs.ocr(imgs, prep=lambda im: im)

    def test_empty(self):
        self.assertEqual(pgs.parse_sup(b""), [])
        self.assertEqual(pgs.to_ass([], []).count("Dialogue:"), 0)


class Tidy(unittest.TestCase):
    def test_lines_joined(self):
        self.assertEqual(pgs.tidy("- Again?\n- It's quiet there.\n"), "- Again?\\N- It's quiet there.")

    def test_pipe_and_lone_l(self):
        self.assertEqual(pgs.tidy("| don't know"), "I don't know")
        self.assertEqual(pgs.tidy("l'm here. l said so"), "I'm here. I said so")
        self.assertEqual(pgs.tidy("Lily lit it"), "Lily lit it")

    def test_music_note_look_alikes(self):
        self.assertEqual(pgs.tidy("J. Over the sea J"), "♪ Over the sea ♪")
        self.assertEqual(pgs.tidy("# Over the sea #"), "♪ Over the sea ♪")
        self.assertEqual(pgs.tidy("J. Alder was here"), "J. Alder was here")


class ASS(unittest.TestCase):
    def test_rules_drop_top_signs_keep_bottom_dialogue(self):
        bm = pgs.parse_sup(M.make_sup([(1000, 2000, "Hello there."), (3000, 4000, "{\\an8}NORTH HARBOR")]))
        ass = pgs.to_ass(bm, ["Hello there.", "NORTH HARBOR"])
        lines, dropped = I.clean(I.parse_ass(ass))
        self.assertEqual([l[2] for l in lines], ["Hello there."])
        self.assertEqual(dropped["sign"], 1)

    def test_music_lines_dropped_as_song(self):
        bm = pgs.parse_sup(M.make_sup([(1000, 2000, "la")]))
        lines, dropped = I.clean(I.parse_ass(pgs.to_ass(bm, [pgs.tidy("J. Over the sea J")])))
        self.assertEqual(lines, [])
        self.assertEqual(dropped["song"], 1)


@unittest.skipUnless(HAVE_OCR, "tesseract with eng not installed")
class OCR(unittest.TestCase):
    def test_prepare_black_on_white(self):
        x, y, img = M.render("Test", 1920, 1080, M._first(M.FONTS), M._first(M.ITALIC_FONTS), 52)
        im = pgs.prepare(img.convert("LA"))
        self.assertEqual(im.mode, "L")
        self.assertEqual(im.getpixel((0, 0)), 255)
        self.assertLess(im.getextrema()[0], 10)

    def test_reads_the_sample(self):
        c = cues()[:40]
        bm = pgs.parse_sup(M.make_sup(c, 1080))
        texts = pgs.ocr(bm)
        ref = [pgs.tidy(t.replace("<i>", "").replace("</i>", "").replace("{\\an8}", "")) for _, _, t in c]
        wrong = sum(1 for a, b in zip(ref, texts) if a.replace("♪", "").strip() != b.replace("♪", "").strip())
        self.assertLessEqual(wrong, 3, list(zip(ref, texts)))

    def test_small_canvas(self):
        bm = pgs.parse_sup(M.make_sup([(0, 1000, "Somebody had to.")], 480))
        self.assertEqual(pgs.ocr(bm), ["Somebody had to."])


@unittest.skipUnless(HAVE_OCR and HAVE_FFMPEG, "tesseract or ffmpeg missing")
class IndexerOCR(unittest.TestCase):
    """A PGS-only file: nothing to index without OCR; with it, OCR lines
    land in the index as source 'ocr', and later reads reuse them."""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        cls.src = os.path.join(cls.dir, "Lighthouse (2001).mkv")
        sup = os.path.join(cls.dir, "t.sup")
        with open(sup, "wb") as f:
            f.write(M.make_sup(cues(), 720))
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=black:s=64x36:r=1:d=360",
                        "-f", "lavfi", "-i", "anullsrc=r=8000:cl=mono:d=360", "-i", sup,
                        "-map", "0", "-map", "1", "-map", "2", "-c:v", "libx264", "-preset", "ultrafast",
                        "-c:a", "aac", "-c:s", "copy", "-copyts", "-metadata:s:s:0", "language=eng",
                        cls.src], check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir)

    def setUp(self):
        self.raw = tempfile.mkdtemp()
        X.RAW_DIR = self.raw
        X._mem_raw.clear()
        self.item = SimpleNamespace(
            src=self.src, sd={"audio_language_code": "eng"}, kind="movie", rating_key="900", duration=360,
            md={"title": "Lighthouse", "section_id": 1},
            part={"streams": [{"type": "1", "id": 1}, {"type": "2", "id": 2, "audio_language_code": "eng"},
                              {"type": "3", "id": 3, "subtitle_language_code": "eng", "subtitle_codec": "pgs",
                               "title": "English", "subtitle_forced": "0", "selected": "0"}]})

    def tearDown(self):
        shutil.rmtree(self.raw)

    def test_without_ocr_nothing(self):
        res = X.ingest_item(self.item, "eng")
        self.assertEqual(res.index, [])
        self.assertIsNone(res.ocr_note)

    def test_ocr_indexes_and_is_reused(self):
        res = X.ingest_item(self.item, "eng", ocr=True)
        self.assertEqual(len(res.index), 1)
        t = res.index[0]
        self.assertEqual(t.codec, "pgs")
        self.assertGreater(len(t.lines), 100)
        self.assertEqual(res.dialogue.id, "3")
        con = IX.open_index(":memory:")
        X.write_index(con, self.item, res)
        self.assertEqual(con.execute("SELECT source FROM media").fetchone()[0], "ocr")
        n = con.execute("SELECT count(*) FROM lines_fts WHERE lines_fts MATCH '\"keepers log\"'").fetchone()[0]
        self.assertEqual(n, 1)
        self.assertIsNotNone(res.ocr_seconds)
        ocr_s = con.execute("SELECT ocr_seconds FROM files").fetchone()[0]
        self.assertEqual(ocr_s, res.ocr_seconds)          # measured OCR time, for the estimate
        # The Clip screen (no OCR) and a re-clean (no read) reuse the stored OCR.
        with mock.patch.object(pgs, "ocr", side_effect=AssertionError("OCR again")):
            again = X.ingest_item(self.item, "eng")
            self.assertEqual(len(again.index), 1)
            reclean = X.ingest_item(self.item, "eng", read=False)
            self.assertEqual(len(reclean.index), 1)
            self.assertIsNone(reclean.ocr_seconds)
            X.write_index(con, self.item, reclean)
            self.assertEqual(con.execute("SELECT ocr_seconds FROM files").fetchone()[0], ocr_s)  # kept

    def test_phases_copy_then_ocr(self):
        """The read-on-open clock's steps: the copy pass reports its read
        position, then the OCR, each 0..1 in order."""
        seen = []
        X.ingest_item(self.item, "eng", ocr=True, on_phase=lambda ph, f: seen.append((ph, f)))
        phases = [ph for ph, _ in seen]
        self.assertIn("copy", phases)
        self.assertIn("ocr", phases)
        self.assertEqual(phases.index("count"), phases.count("copy"))    # every copy step, then the picture count
        self.assertEqual(phases.index("ocr"), phases.count("copy") + 1)  # then the OCR
        self.assertGreater(dict(seen)["count"], 100)
        copies = [f for ph, f in seen if ph == "copy"]
        self.assertEqual(copies, sorted(copies))
        self.assertEqual(copies[-1], 1.0)

    def with_sidecar(self, shift=7.0):
        """The same words as the PGS in an external .srt, timed `shift`
        seconds late (as a Bazarr download can be out of sync with the
        film). Stored as already fetched."""
        def ts(x):
            ms = int(round(x * 1000)); return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"
        with open(SAMPLE, encoding="utf-8") as f:
            blocks = [b.split("\n") for b in f.read().strip().split("\n\n")]
        out = []
        for b in blocks:
            a, z = [sum(float(p) * m for p, m in zip(x.strip().replace(",", ".").split(":"), (3600, 60, 1))) for x in b[1].split("-->")]
            out.append("\n".join([b[0], f"{ts(a + shift)} --> {ts(z + shift)}", *b[2:]]))
        self.item.part["streams"].append({"type": "3", "id": 9, "subtitle_language_code": "eng", "subtitle_codec": "srt",
                                          "title": "", "subtitle_forced": "0", "selected": "1",
                                          "subtitle_location": "external", "key": "/library/streams/9"})
        key, mtime = X.file_key(self.src)
        srt, ass = os.path.join(self.raw, "s.srt"), os.path.join(self.raw, "s.ass")
        with open(srt, "w", encoding="utf-8") as f:
            f.write("\n\n".join(out) + "\n")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", srt, ass], check=True)    # stored as ASS, as a fetch stores it
        with open(ass, encoding="utf-8") as f:
            X.save_raw(key, {"src": self.src, "mtime_ns": mtime, "tracks": {"9": f.read()}})

    def test_sidecar_only_queues_the_inside_track(self):
        self.with_sidecar()
        res = X.ingest_item(self.item, "eng")                      # Clip screen / OCR off: the sidecar, and a note
        self.assertEqual(([t.id for t in res.index], res.dub_note), (["9"], X.SIDECAR_OCR_PENDING))
        with mock.patch.object(X, "OCR_ENABLED", True):
            self.assertTrue(W.ocr_pending((0, 0, "indexed", res.dub_note)))

    def test_inside_track_wins_over_its_sidecar(self):
        self.with_sidecar()
        res = X.ingest_item(self.item, "eng", ocr=True)
        by = {t.id: t for t in res.tracks}
        self.assertEqual([t.id for t in res.index], ["3"])          # the PGS, timed for this file
        self.assertEqual((by["9"].same_as, res.dialogue.id, res.dub_note), ("3", "3", None))
        # Watched with the sidecar: Dialogue mode still reads the inside track.
        with mock.patch.object(X, "viewing_track_id", return_value="9"):
            self.assertEqual(X.ingest_item(self.item, "eng").dialogue.id, "3")

    def test_commentary_pgs_is_not_read(self):
        """A film's commentary PGS track is never OCR'd as dialogue."""
        self.item.part["streams"][2]["title"] = "Commentary with Director of Photography"
        with mock.patch.object(pgs, "ocr", side_effect=AssertionError("commentary OCR'd")):
            res = X.ingest_item(self.item, "eng", ocr=True)
        self.assertEqual(res.index, [])

    def test_forced_pgs_is_not_read(self):
        self.item.part["streams"][2]["subtitle_forced"] = "1"
        res = X.ingest_item(self.item, "eng", ocr=True)
        self.assertEqual(res.index, [])
        self.assertIn("OCR:", res.ocr_note)
        con = IX.open_index(":memory:")
        X.write_index(con, self.item, res)
        self.assertIn("OCR:", con.execute("SELECT note FROM files").fetchone()[0])


if __name__ == "__main__":
    unittest.main()


class OCRMissing(unittest.TestCase):
    """Without Tesseract or its model, a file needing OCR isn't an error row:
    it waits as OCR hasn't tried it, and is read once the check passes."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        X.RAW_DIR = self.dir
        X._mem_raw.clear()
        X._ocr_ready.clear()
        self.src = os.path.join(self.dir, "Lighthouse (2001).mkv")
        open(self.src, "wb").close()
        self.item = SimpleNamespace(
            src=self.src, sd={"audio_language_code": "eng"}, kind="movie", rating_key="900", duration=360,
            md={"title": "Lighthouse", "section_id": 1},
            part={"streams": [{"type": "1", "id": 1}, {"type": "2", "id": 2, "audio_language_code": "eng"},
                              {"type": "3", "id": 3, "subtitle_language_code": "eng", "subtitle_codec": "pgs",
                               "title": "English", "subtitle_forced": "0", "selected": "0"}]})

    def tearDown(self):
        X._ocr_ready.clear()
        shutil.rmtree(self.dir)

    def test_no_error_row_and_read_later(self):
        with mock.patch.object(pgs, "available", return_value=False), \
                mock.patch.object(pgs, "read_tracks", side_effect=pgs.PGSError("tesseract failed: nice: 'tesseract'")) as rt, \
                self.assertLogs("uvicorn.error", "WARNING"):
            res = X.ingest_item(self.item, "eng", ocr=True)
            X.ingest_item(self.item, "eng", ocr=True)
        rt.assert_not_called()                        # not even the copy pass
        self.assertEqual((res.index, res.ocr_note), ([], X.OCR_MISSING))
        con = IX.open_index(":memory:")
        X.write_index(con, self.item, res)
        row = con.execute("SELECT mtime_ns, ingest_version, state, note FROM files").fetchone()
        self.assertEqual(row[2], "no_text")
        with mock.patch.object(X, "OCR_ENABLED", True):
            self.assertFalse(W.ocr_pending(row))      # still missing: not queued as OCR work each pass
            X._ocr_ready.clear()
            with mock.patch.object(pgs, "available", return_value=True):
                self.assertTrue(W.ocr_pending(row))   # installed: queued again for OCR, not left as done
        # Installed: the next look reads it.
        X._ocr_ready.clear()
        with mock.patch.object(pgs, "available", return_value=True), \
                mock.patch.object(pgs, "read_tracks", return_value={0: ""}) as rt:
            res = X.ingest_item(self.item, "eng", ocr=True)
        rt.assert_called_once()
        self.assertNotEqual(res.ocr_note, X.OCR_MISSING)

    def test_checked_once_in_a_while(self):
        with mock.patch.object(pgs, "available", return_value=True) as av:
            for _ in range(5):
                self.assertTrue(X.ocr_ready("eng"))
        self.assertEqual(av.call_count, 1)


class ReadTracksMemory(unittest.TestCase):
    """A track is decoded and OCR'd a batch at a time: pictures for at most
    OCR_THREADS + 1 batches exist at once, whatever the track's length or
    the number of tracks (a long Blu-ray track held whole takes 1.5 GB)."""

    def _sup(self, n):
        return M.make_sup([(1000 * k, 1000 * k + 800, f"Line {k}.") for k in range(n)], 1080)

    def _read(self, sups, **kw):
        """pgs.read_tracks over in-memory .sup data, the ffmpeg pass faked."""
        def copy(cmd, timeout, duration=None, on_copy=None):
            for p, data in sups.items():
                with open([a for a in cmd if a.endswith(f"{p}.sup")][0], "wb") as f:
                    f.write(data)
            return 0, ""
        with mock.patch.object(pgs, "copy_out", side_effect=copy):
            return pgs.read_tracks("/x/film.mkv", list(sups), **kw)

    def test_pictures_alive_stay_a_few_batches(self):
        import gc
        import weakref
        alive, most = [0], [0]
        real = pgs.iter_sup

        def gone():
            alive[0] -= 1

        def tracked(data):
            for b in real(data):
                alive[0] += 1
                weakref.finalize(b, gone)
                yield b

        def fake_ocr(images, lang):
            gc.collect()
            most[0] = max(most[0], alive[0])
            return [f"t{k}" for k in range(len(images))]

        with mock.patch.object(pgs, "BATCH", 5), mock.patch.object(pgs, "OCR_THREADS", 2), \
                mock.patch.object(pgs, "iter_sup", side_effect=tracked), \
                mock.patch.object(pgs, "_ocr_batch", side_effect=fake_ocr), \
                mock.patch.object(pgs, "prepare", lambda im: im):
            out = self._read({0: self._sup(60), 1: self._sup(40)})
        self.assertEqual(out[0].count("Dialogue:"), 60)
        self.assertEqual(out[1].count("Dialogue:"), 40)
        self.assertLessEqual(most[0], 5 * (2 + 1) + 5)      # batches in flight, plus the one being filled

    def test_same_script_as_reading_the_whole_track(self):
        data = self._sup(23)

        def fake_ocr(images, lang):
            return [f"w{im.width}h{im.height}" for im in images]

        with mock.patch.object(pgs, "BATCH", 4), mock.patch.object(pgs, "_ocr_batch", side_effect=fake_ocr), \
                mock.patch.object(pgs, "prepare", lambda im: im):
            whole = pgs.parse_sup(data)
            expected = pgs.to_ass(whole, pgs.ocr(whole))
            got = self._read({0: data})[0]
        self.assertEqual(got, expected)

    def test_count_then_exact_count_and_progress_to_the_end(self):
        counted, steps = [], []
        with mock.patch.object(pgs, "BATCH", 3), \
                mock.patch.object(pgs, "_ocr_batch", side_effect=lambda ims, lang: ["x"] * len(ims)), \
                mock.patch.object(pgs, "prepare", lambda im: im):
            self._read({0: self._sup(10), 1: self._sup(7)}, on_count=counted.append, progress=steps.append)
        self.assertEqual(counted, [17, 17])                 # the estimate before the OCR, then what was read
        self.assertEqual(steps[0], 0.0)
        self.assertEqual(steps[-1], 1.0)
        self.assertEqual(steps, sorted(steps))              # never backwards

    def test_a_failed_batch_fails_the_track(self):
        with mock.patch.object(pgs, "BATCH", 3), mock.patch.object(pgs, "prepare", lambda im: im), \
                mock.patch.object(pgs, "_ocr_batch", side_effect=pgs.PGSError("tesseract failed: broken")):
            with self.assertRaises(pgs.PGSError):
                self._read({0: self._sup(10)})

    def test_batches_close_early_on_large_pictures(self):
        sizes = []

        def fake_ocr(images, lang):
            sizes.append(len(images))
            return ["x"] * len(images)

        one = pgs.parse_sup(self._sup(1))[0]
        with mock.patch.object(pgs, "BATCH", 100), mock.patch.object(pgs, "BATCH_BYTES", one.w * one.h * 2 * 3), \
                mock.patch.object(pgs, "_ocr_batch", side_effect=fake_ocr), mock.patch.object(pgs, "prepare", lambda im: im):
            out = self._read({0: self._sup(10)})
        self.assertEqual(out[0].count("Dialogue:"), 10)
        self.assertLessEqual(max(sizes), 4)                 # about three pictures' worth per batch, not 100

    def test_one_display_set_past_the_cap_fails_the_track(self):
        # One object shown many times at once (corrupt or hostile): the
        # track fails with a PGSError, the app isn't killed for memory.
        with mock.patch.object(pgs, "SHOW_CAP", 1000):
            with self.assertRaises(pgs.PGSError):
                list(pgs.iter_sup(self._sup(3)))

    def test_a_decode_error_mid_stream_fails_the_track(self):
        real = pgs.iter_sup

        def broken(data):
            for k, b in enumerate(real(data)):
                if k == 7:
                    raise pgs.PGSError("image subtitles too slow to read")
                yield b

        with mock.patch.object(pgs, "BATCH", 3), mock.patch.object(pgs, "iter_sup", side_effect=broken), \
                mock.patch.object(pgs, "_ocr_batch", side_effect=lambda ims, lang: ["x"] * len(ims)), \
                mock.patch.object(pgs, "prepare", lambda im: im):
            with self.assertRaises(pgs.PGSError):
                self._read({0: self._sup(12)})

    def test_empty_track(self):
        self.assertEqual(self._read({0: b""}), {0: ""})

    @unittest.skipUnless(HAVE_OCR, "needs Tesseract with the English model")
    def test_real_ocr_same_as_whole_track(self):
        data = M.make_sup(cues(), 1080)
        whole = pgs.parse_sup(data)
        expected = pgs.to_ass(whole, pgs.ocr(whole))
        with mock.patch.object(pgs, "BATCH", 4):
            got = self._read({0: data})[0]
        self.assertEqual(got, expected)


class WorkFolder(unittest.TestCase):
    """Copied-out tracks go to a folder on disk, not /tmp (RAM in the example
    compose), and are read from their files, not loaded (one Blu-ray's ~1 GB
    of tracks, held twice, runs a 2 GB machine out of memory)."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        patch = mock.patch.dict(pgs._work, {"root": None, "swept": False})
        patch.start()
        self.addCleanup(patch.stop)

    def read(self, sups):
        seen = {}

        def copy(cmd, timeout, duration=None, on_copy=None):
            for p, data in sups.items():
                path = [a for a in cmd if a.endswith(f"{p}.sup")][0]
                seen[p] = path
                with open(path, "wb") as f:
                    f.write(data)
            return 0, ""
        kinds = []
        real = pgs.iter_sup

        def note(data):
            kinds.append(type(data).__name__)
            return real(data)
        with mock.patch.dict(os.environ, {"OCR_WORK_DIR": self.root}), \
                mock.patch.object(pgs, "copy_out", side_effect=copy), \
                mock.patch.object(pgs, "iter_sup", side_effect=note), \
                mock.patch.object(pgs, "_ocr_batch", side_effect=lambda ims, lang: ["x"] * len(ims)), \
                mock.patch.object(pgs, "prepare", lambda im: im):
            out = pgs.read_tracks("/x/film.mkv", list(sups))
        return out, seen, kinds

    def test_copies_on_disk_read_from_their_files_then_gone(self):
        sup = M.make_sup([(1000 * k, 1000 * k + 800, f"Line {k}.") for k in range(12)], 1080)
        out, seen, kinds = self.read({0: sup, 2: sup, 5: b""})
        self.assertTrue(all(os.path.dirname(os.path.dirname(p)) == self.root for p in seen.values()), seen)
        self.assertEqual(kinds, ["mmap", "mmap", "bytes"])          # never loaded whole; an empty track is b""
        self.assertEqual(out[0].count("Dialogue:"), 12)
        self.assertEqual(out[2], out[0])
        self.assertEqual(out[5], "")
        self.assertEqual(os.listdir(self.root), [])                # the read's folder is gone

    def test_a_failed_copy_leaves_nothing(self):
        with mock.patch.dict(os.environ, {"OCR_WORK_DIR": self.root}), \
                mock.patch.object(pgs, "copy_out", return_value=(1, "No space left on device")):
            with self.assertRaises(pgs.PGSError):
                pgs.read_tracks("/x/film.mkv", [0])
        self.assertEqual(os.listdir(self.root), [])

    def test_beside_the_index_by_default(self):
        with mock.patch.dict(os.environ, {}, clear=False), mock.patch("index_db.DB_PATH",
                                                                     os.path.join(self.root, "dialogue-index.db")):
            os.environ.pop("OCR_WORK_DIR", None)
            self.assertEqual(pgs.work_root(), os.path.join(self.root, ".ocr-work"))

    def test_stale_leftovers_cleared_once_fresh_ones_kept(self):
        old, new = os.path.join(self.root, "pgs-old"), os.path.join(self.root, "pgs-new")
        os.makedirs(old)
        os.makedirs(new)
        past = time.time() - pgs.STALE_WORK - 60
        os.utime(old, (past, past))
        with mock.patch.dict(os.environ, {"OCR_WORK_DIR": self.root}):
            self.assertEqual(pgs.work_root(), self.root)
        self.assertEqual(sorted(os.listdir(self.root)), ["pgs-new"])

    def test_a_folder_it_cant_make_falls_back_to_the_system_temp(self):
        blocker = os.path.join(self.root, "file")
        open(blocker, "w").close()
        with mock.patch.dict(os.environ, {"OCR_WORK_DIR": os.path.join(blocker, "sub")}):
            self.assertIsNone(pgs.work_root())
            with pgs.work_dir("pgs-") as d:
                self.assertTrue(os.path.isdir(d))


class CopyOutStall(unittest.TestCase):
    """A read that stops moving mid-file is killed after `timeout` without
    progress (a wait(timeout) after the read loop would never fire)."""

    def test_stalled_read_is_killed(self):
        import subprocess
        import time
        import pgs as P
        seen = []
        cmd = ["sh", "-c", "echo out_time_us=1000000; sleep 30", "-i", "x"]
        t0 = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            P.copy_out(cmd, 1.0, duration=10, on_copy=seen.append)
        self.assertLess(time.monotonic() - t0, 10)
        self.assertEqual(seen, [0.1])

    def test_read_that_keeps_moving_is_left_alone(self):
        import pgs as P
        seen = []
        script = "for i in 1 2 3 4 5 6; do echo out_time_us=${i}000000; sleep 0.4; done"
        rc, _ = P.copy_out(["sh", "-c", script, "-i", "x"], 1.0, duration=6, on_copy=seen.append)
        self.assertEqual(rc, 0)
        self.assertEqual(seen[-1], 1.0)
