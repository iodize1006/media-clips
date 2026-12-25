"""GIF export (gif.py): planning, the caption, the encode on a generated
file, and the API. Run: python3 tools/run_tests.py test_gif"""
import errno
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime
from unittest import mock

from PIL import Image, ImageChops

import clipper as c
import cuts as CU
import gif as G
import index_db as IX

HAVE_FFMPEG = bool(shutil.which("ffmpeg"))


def make_item(src, size=None, duration=60):
    fps, transfer, dovi, vsize, vcodec, matrix, sar = c.video_info(src)
    return c.Item(row_id=None, rating_key="1", sd={}, md={"title": "Pilot", "parent_media_index": "1", "media_index": "2"},
                  kind="episode", show="Harbor Lights", year="2020", top="Shows", ep="S01E002",
                  tag_title="Harbor Lights S01E002", duration=duration, version={}, part={"streams": []}, src=src,
                  dyn="SDR", fps=fps, transfer=transfer, dovi=dovi, size=size or vsize, hdr=False, tm_desc="none",
                  vcodec=vcodec)


class Caption(unittest.TestCase):
    def test_clean(self):
        lines = [{"start": 99, "end": 101.5, "text": "  Meet me at\nthe  lighthouse. "},
                 {"start": 100.5, "end": 104, "text": "Now."}, {"start": 90, "end": 99, "text": "before"},
                 {"start": 101, "end": 102, "text": "   "}, (103.5, 120, "Last"), (104, 105, "C:\\New")]
        self.assertEqual(G.clean_caption(lines, 100, 105),
                         [(0.0, 1.5, "Meet me at\nthe lighthouse."), (0.5, 4.0, "Now."), (3.5, 5.0, "Last"),
                          (4.0, 5.0, "C:\\New")])

    def test_edges_near_start_and_end_reach_them(self):
        # A line ending a few hundredths before End shows as ✓ End on the
        # page; it is drawn to End, so the GIF's last frame has it. Further
        # than CAP_EDGE stays as it is.
        lines = [(100.03, 101, "a"), (102, 104.96, "b"), (101, 104.9, "c")]
        self.assertEqual(G.clean_caption(lines, 100, 105), [(0.0, 1.0, "a"), (1.0, 4.9, "c"), (2.0, 5.0, "b")])

    def test_ass_holds_a_line_reaching_the_end(self):
        ass = G.caption_ass([(0, 1.0, "a"), (1.0, 2.5, "b")], 480, 270, length=2.5)
        self.assertIn("0:00:00.00,0:00:01.00,Caption,,0,0,0,,a", ass)
        self.assertIn("0:00:01.00,0:00:03.50,Caption,,0,0,0,,b", ass)

    def test_limits(self):
        with self.assertRaises(ValueError):
            G.clean_caption([{"start": 0, "end": 1, "text": "x" * 301}], 0, 5)
        with self.assertRaises(ValueError):
            G.clean_caption([{"start": 0, "end": 1, "text": "x"}] * 41, 0, 5)

    def test_ass_escapes_and_sizes(self):
        ass = G.caption_ass([(0, 1.5, "a {b} \\c\nd")], 480, 270)
        self.assertIn("PlayResX: 480\nPlayResY: 270", ass)
        self.assertIn("Style: Caption,Anton,32,", ass)
        # A backslash is drawn once, not doubled.
        self.assertIn("Dialogue: 0,0:00:00.00,0:00:01.50,Caption,,0,0,0,,a \\{b\\} \\c\\Nd", ass)

    def test_length(self):
        self.assertIsNone(G.check_length(10.0))
        self.assertEqual(G.check_length(14.2), "GIF limit 10 s (clip 14.2 s)")


class Bars(unittest.TestCase):
    def test_parse_last_box(self):
        log = ("[Parsed_cropdetect_2 @ 0x1] x1:0 x2:639 y1:44 y2:315 w:640 h:272 x:0 y:44 pts:1 t:0.25 limit:0.094 crop=640:272:0:44\n"
               "[Parsed_cropdetect_2 @ 0x1] x1:0 x2:639 y1:42 y2:317 w:640 h:276 x:0 y:42 pts:2 t:0.5 limit:0.094 crop=640:276:0:42\n")
        self.assertEqual(G.parse_cropdetect(log), (640, 276, 0, 42))
        self.assertIsNone(G.parse_cropdetect("nothing here"))

    def test_letterbox_to_source_pixels(self):
        # 640x360 probe of a 1920x1080 file, picture 640x268 at y 46 (2.39:1).
        self.assertEqual(G.bars_crop((640, 268, 0, 46), (640, 360), (1920, 1080)), (1920, 804, 0, 138))

    def test_pillarbox(self):
        self.assertEqual(G.bars_crop((480, 360, 80, 0), (640, 360), (1920, 1080)), (1440, 1080, 240, 0))

    def test_no_bars_or_thin_edges(self):
        self.assertIsNone(G.bars_crop((640, 360, 0, 0), (640, 360), (1920, 1080)))
        self.assertIsNone(G.bars_crop((636, 356, 2, 2), (640, 360), (1920, 1080)))     # a few px of edge noise
        self.assertIsNone(G.bars_crop(None, (640, 360), (1920, 1080)))

    def test_dark_or_lopsided_shots_kept(self):
        self.assertIsNone(G.bars_crop((640, 100, 0, 130), (640, 360), (1920, 1080)))   # a lit strip in a dark shot
        self.assertIsNone(G.bars_crop((640, 280, 0, 0), (640, 360), (1920, 1080)))     # dark at the bottom only

    def test_window_matches_the_page(self):
        class I: duration = 100.0
        self.assertEqual(G.crop_window(I, 10.04, 15.25), (8.0, 17.3))
        self.assertEqual(G.crop_window(I, 1.0, 99.0), (0.0, 100.0))

    def test_detect_on_a_real_letterbox(self):
        import shutil, subprocess, tempfile, os
        if not shutil.which("ffmpeg"):
            self.skipTest("no ffmpeg")
        d = tempfile.mkdtemp()
        src = os.path.join(d, "lb.mkv")
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i",
                        "testsrc2=s=1920x804:r=24,pad=1920:1080:0:138:black", "-t", "3", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", src], check=True)

        class It:
            pass
        it = It()
        it.src, it.size, it.dovi, it.duration = src, (1920, 1080), None, 3.0
        import clipper as c
        orig = c.hw_decode_why_not
        c.hw_decode_why_not = lambda item: "test"
        try:
            crop = G.detect_bars(it, 0.0, 3.0)
        finally:
            c.hw_decode_why_not = orig
        self.assertIsNotNone(crop)
        w, h, x, y = crop
        self.assertEqual((w, x), (1920, 0))
        self.assertTrue(134 <= y <= 138 and 804 <= h <= 812, crop)
        self.assertIs(G.detect_bars(it, 0.0, 3.0), crop)       # remembered

    def test_a_dark_stretch_takes_no_more_than_the_films_bars(self):
        import shutil, subprocess, tempfile, os
        if not shutil.which("ffmpeg"):
            self.skipTest("no ffmpeg")
        d = tempfile.mkdtemp()
        src = os.path.join(d, "dark.mkv")
        # 2.39:1 letterbox throughout; the second half a dark shot (a small lit box in the middle).
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=1920x804:r=24:d=4",
                        "-f", "lavfi", "-i", "color=black:s=1920x804:r=24:d=4", "-filter_complex",
                        "[1]drawbox=x=760:y=300:w=400:h=200:color=gray:t=fill[dk];[0][dk]concat=n=2,pad=1920:1080:0:138:black",
                        "-g", "12", "-c:v", "libx264", "-pix_fmt", "yuv420p", src], check=True)

        class It:
            pass
        it = It()
        it.src, it.size, it.dovi, it.duration = src, (1920, 1080), None, 8.0
        import clipper as c
        orig = c.hw_decode_why_not
        c.hw_decode_why_not = lambda item: "test"
        try:
            crop = G.detect_bars(it, 5.0, 7.5)
        finally:
            c.hw_decode_why_not = orig
        self.assertIsNotNone(crop)
        w, h, x, y = crop
        self.assertEqual((w, x), (1920, 0), crop)                # the sides kept
        self.assertTrue(130 <= y <= 138 and h >= 804, crop)       # only the real bars

    def test_union(self):
        self.assertEqual(G.union_box([(100, 50, 10, 20), (80, 80, 0, 0), None, (-5, -5, 0, 0)]), (110, 80, 0, 0))
        self.assertIsNone(G.union_box([None]))


class Size(unittest.TestCase):
    def test_sizes(self):
        self.assertEqual(G.out_size((1920, 1080)), (360, 202))
        self.assertEqual(G.out_size((1920, 800)), (418, 174))              # scope: 360 x 202's pixels, wider
        self.assertEqual(G.out_size((3840, 1600)), (418, 174))
        self.assertEqual(G.out_size((1920, 1080), 1.0, (1920, 800, 0, 140)), (418, 174))   # bars cropped off
        self.assertEqual(G.out_size((1920, 1080), 1.0, (1920, 600, 0, 240)), (480, 150))   # very wide: capped
        self.assertEqual(G.out_size((1920, 1080), 1.0, (1440, 1080, 240, 0)), (360, 270))  # pillarbox: 4:3
        self.assertEqual(G.out_size((720, 480), 32 / 27), (360, 202))      # NTSC 16:9 DVD
        self.assertEqual(G.out_size((720, 480), 8 / 9), (360, 270))        # NTSC 4:3 DVD
        self.assertEqual(G.out_size((720, 576), 16 / 15), (360, 270))      # PAL 4:3 DVD
        # Narrower than 4:3: the width floor scales with the shape, so the budget's pixels.
        self.assertEqual(G.out_size((1080, 1920), seconds=10), (202, 358))   # portrait phone video
        self.assertEqual(G.out_size((1080, 1920), seconds=2), (270, 480))
        self.assertEqual(G.out_size((1080, 1080), seconds=10), (270, 270))   # square
        self.assertEqual(G.out_size((320, 240)), (320, 240))               # never scaled up

    def test_size_budget(self):
        # Short GIFs get the sharper picture, long ones the smaller one.
        film = "24000/1001"
        self.assertEqual(G.out_size((1920, 1080), 1.0, None, 2, film), (480, 270))
        self.assertEqual(G.out_size((1920, 1080), 1.0, None, 4, film), (480, 270))
        self.assertEqual(G.out_size((1920, 1080), 1.0, None, 6.5, film)[0] // 10, 41)   # in between
        self.assertEqual(G.out_size((1920, 1080), 1.0, None, 10, film), (360, 202))
        self.assertEqual(G.out_size((1920, 1080), 1.0, (1920, 800, 0, 140), 2, film), (556, 230))   # scope: 480 x 270's pixels
        self.assertEqual(G.out_size((1920, 1080), 1.0, (1920, 800, 0, 140), 10, film), (418, 174))
        self.assertEqual(G.out_size((1920, 1080), 1.0, (1920, 600, 0, 240), 2, film), (640, 200))   # very wide: capped
        self.assertEqual(G.out_size((1920, 1080), 1.0, (1440, 1080, 240, 0), 10, film), (360, 270))  # 4:3, long
        self.assertEqual(G.out_size((1440, 1080), 1.0, None, 2, film), (414, 310))      # 4:3, short: the same pixels
        self.assertEqual(G.out_size((640, 360), 1.0, None, 2, film), (480, 270))
        self.assertEqual(G.out_size((320, 240), 1.0, None, 2, film), (320, 240))         # never scaled up
        # Longer GIFs never get more pixels than shorter ones.
        px = [G.budget_px(t / 2, film) for t in range(1, 21)]
        self.assertEqual(px, sorted(px, reverse=True))
        # Estimated size stays near the budget once the picture is between the bounds.
        for t in (5.5, 7, 8):
            self.assertAlmostEqual(G.GIF_BYTES_PX * G.budget_px(t, film) * 24000 / 1001 / 2 * t, G.GIF_BUDGET, delta=1)

    def test_crisp_caption_graph(self):
        g = G.crisp_graph("scale=4:4", "subtitles=filename=x.ass", "palettegen", "paletteuse=dither=bayer")
        self.assertIn("maskedmerge", g)
        self.assertIn("paletteuse=dither=none", g)
        self.assertTrue(g.endswith("[out]"))

    def test_frame_rate_even_steps(self):
        self.assertEqual(G.gif_fps("24000/1001"), "24000/2002")            # film: every other frame
        self.assertEqual(G.gif_fps("25/1"), "25/2")
        self.assertEqual(G.gif_fps("30000/1001"), "30000/3003")            # TV: every third, ~10 fps
        self.assertEqual(G.gif_fps("60/1"), "60/5")
        self.assertEqual(G.gif_fps("10/1"), "10/1")                        # slower sources keep theirs
        self.assertEqual(G.gif_fps(None), "12")
        self.assertEqual(G.gif_fps("nan"), "12")
        self.assertEqual(G.gif_fps("inf"), "12")


class Default(unittest.TestCase):
    def test_from_the_index(self):
        con = IX.open_index(":memory:")
        for mid, script, src_kind in ((1, "commentary", "text"), (2, "original", "ocr")):
            con.execute("INSERT INTO media (id, rating_key, kind, path, mtime_ns, stream_id, language, source,"
                        " indexed_at, script) VALUES (?, '1', 'movie', '/m.mkv', 1, ?, 'eng', ?, 0, ?)",
                        (mid, str(mid), src_kind, script))
        IX.insert_lines(con, 1, [(100000, 102000, "commentary line")])
        IX.insert_lines(con, 2, [(95000, 100500, "Meet me\\Nat the lighthouse."), (101000, 103000, "Now."),
                                 (110000, 111000, "later")])
        got = G.default_caption("/m.mkv", 100, 105, "eng", con=con)
        self.assertEqual(got, [{"start": 95.0, "end": 100.5, "text": "Meet me\nat the lighthouse."},
                               {"start": 101.0, "end": 103.0, "text": "Now."}])
        self.assertEqual(G.default_caption("/other.mkv", 100, 105, "eng", con=con), [])

    def test_slop_overlap_trimmed(self):
        # A line running 80 ms into the next ends where it starts (no stacked
        # frame at the hand-off); 0.5 s of overlap is two people at once and stays.
        lines = [{"start": 0.0, "end": 1.28, "text": "a"}, {"start": 1.2, "end": 3.4, "text": "b"},
                 {"start": 3.0, "end": 5.0, "text": "c"}, {"start": 5.0, "end": 6.0, "text": "d"}]
        got = G._trim_overlaps(lines)
        self.assertEqual([(l["start"], l["end"]) for l in got], [(0.0, 1.2), (1.2, 3.4), (3.0, 5.0), (5.0, 6.0)])
        self.assertEqual(lines[0]["end"], 1.28)          # input untouched
        # Touching lines never share a frame in the burned-in caption either.
        ass = G.caption_ass(G.clean_caption(got, 0, 6), 480, 270)
        self.assertIn("0:00:01.20,Caption,,0,0,0,,a", ass)
        self.assertIn("Dialogue: 0,0:00:01.20,0:00:03.40,Caption,,0,0,0,,b", ass)


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg missing")
class Encode(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        cls.src = os.path.join(cls.dir, "src.mkv")
        # A DVD-shaped 16:9 file: 720x480 stored, 32:27 pixels.
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=720x480:r=30000/1001:d=20",
                        "-f", "lavfi", "-i", "sine=d=20", "-vf", "setsar=32/27", "-c:v", "libx264", "-preset",
                        "ultrafast", "-c:a", "aac", cls.src], check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir)

    def setUp(self):
        self.share = tempfile.mkdtemp(dir=self.dir)
        self.patches = [mock.patch.object(c, "SHARE", self.share),
                        mock.patch.object(c, "SHARE_STAGING", os.path.join(self.share, ".staging"))]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def plan(self, caption, start=5, end=8):
        return c.plan(make_item(self.src), start, end, dest="share", fmt="gif", caption=caption,
                      saved=datetime(2024, 10, 28, 15, 0).astimezone())

    def test_plan(self):
        p = self.plan([{"start": 5.5, "end": 7, "text": "Hi"}])
        self.assertEqual((p.fmt, p.encoder, p.a_idx, p.sub, p.attrib), ("gif", "gif", None, None, None))
        self.assertTrue(p.target.endswith(".gif"))
        self.assertTrue(p.vault_name.endswith(".gif"))
        self.assertEqual(p.caption, [(0.5, 2.0, "Hi")])
        with self.assertRaises(c.ClipError) as e:
            self.plan(None, 0, 10.5)
        self.assertIn("GIF limit 10 s", str(e.exception))
        with self.assertRaises(c.ClipError):
            c.plan(make_item(self.src), 1, 2, fmt="webm")

    def test_encode_with_and_without_caption(self):
        plain, _ = c.encode(self.plan([]))
        capt, warn = c.encode(self.plan([{"start": 5, "end": 8, "text": "Meet me at the lighthouse."}]))
        self.assertNotIn("memory font", str(warn))                   # only fonts in fontsdir
        for path in (plain, capt):
            self.assertTrue(path.endswith(".gif"))
            self.assertEqual(os.path.dirname(path), self.share)
        a, b = Image.open(plain), Image.open(capt)
        self.assertEqual(a.format, "GIF")                                   # 3 s: the size budget's top, ~16:9
        self.assertTrue(476 <= a.size[0] <= 480 and 266 <= a.size[1] <= 270, a.size)
        self.assertEqual(a.info.get("loop"), 0)
        self.assertGreaterEqual(a.n_frames, 27)                              # 3 s of 29.97 fps at every third frame
        self.assertLessEqual(a.n_frames, 31)
        self.assertLess(os.path.getsize(plain), 6_000_000)
        # The caption is drawn in the bottom part of the picture only.
        a.seek(10)
        b.seek(10)
        # (the palettes differ a little everywhere, so only big changes count)
        d = ImageChops.difference(a.convert("RGB"), b.convert("RGB")).convert("L")
        diff = d.point(lambda v: 255 if v > 80 else 0).getbbox()
        self.assertIsNotNone(diff)
        self.assertGreater(diff[1], a.size[1] * 0.55)
        self.assertEqual(os.listdir(os.path.join(self.share, ".staging")), [])

    def test_caption_reaching_end_is_on_the_last_frame(self):
        # A caption ending 40 ms before End (as a dialogue line's own end)
        # must still be on the last frame. End 7.85 sits just after a kept
        # frame, which starts after the caption's own end, so this End fails
        # unless the caption is drawn to End.
        end = 7.85
        plain, _ = c.encode(self.plan([], end=end))
        capt, _ = c.encode(self.plan([{"start": 5, "end": end - 0.045, "text": "Meet me"}], end=end))
        a, b = Image.open(plain), Image.open(capt)
        self.assertEqual(a.n_frames, b.n_frames)
        a.seek(a.n_frames - 1)
        b.seek(b.n_frames - 1)
        d = ImageChops.difference(a.convert("RGB"), b.convert("RGB")).convert("L")
        self.assertIsNotNone(d.point(lambda v: 255 if v > 80 else 0).getbbox())

    def test_over_budget_retry_never_renames_across_disks(self):
        # A retry written in /tmp (a RAM mount in the container) and renamed
        # into staging on another disk gets EXDEV, and every over-budget GIF
        # fails. Here any rename out of the temp folder fails the same way
        # (the share folder stands for the other disk), and a tiny budget
        # makes both retries run.
        real = os.replace
        disk = os.path.realpath(self.share) + os.sep

        def replace(src, dst):
            if os.path.realpath(src).startswith(disk) != os.path.realpath(dst).startswith(disk):
                raise OSError(errno.EXDEV, "Invalid cross-device link")
            return real(src, dst)
        with mock.patch.object(G, "GIF_BUDGET", 20_000), mock.patch.object(G.os, "replace", side_effect=replace):
            out, _ = c.encode(self.plan([]))
        self.assertEqual(Image.open(out).format, "GIF")
        self.assertEqual(os.listdir(os.path.join(self.share, ".staging")), [])

    def test_letterbox_cropped_and_given_the_pixel_budget(self):
        src = os.path.join(self.dir, "scope.mkv")
        if not os.path.exists(src):
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                            "testsrc2=s=1920x804:r=24:d=12,pad=1920:1080:0:138:black", "-c:v", "libx264",
                            "-preset", "ultrafast", src], check=True)
        p = c.plan(make_item(src, duration=12), 4, 7, dest="share", fmt="gif",
                   caption=[{"start": 4, "end": 7, "text": "Long day."}], saved=datetime(2024, 11, 15, 19, 0).astimezone())
        with mock.patch.object(c, "hw_decode_why_not", return_value="test"):
            out, _ = c.encode(p)
        im = Image.open(out)
        w, h = im.size
        self.assertTrue(550 <= w <= 560 and 226 <= h <= 234, im.size)      # 2.39:1, a 3 s GIF: ~480 x 270's pixels
        im.seek(5)
        rgb = im.convert("RGB")
        top = [rgb.getpixel((x, 1)) for x in range(0, w, 20)]
        self.assertTrue(any(sum(px) > 60 for px in top), "a black bar is still at the top")

    def test_progress_moves_while_reading(self):
        # The palette needs the whole clip before anything is written; progress
        # must follow the read, not the output (which sits at 0% and looks hung).
        seen = []
        c.encode(self.plan([]), on_progress=seen.append)
        self.assertGreater(len(seen), 20)                                    # one per frame read
        self.assertLessEqual(len(seen), 50)                                  # 3 s at 15 fps: the read stops at the clip's end
        self.assertEqual(seen, sorted(seen))
        self.assertTrue(0 < seen[len(seen) // 2] < 0.9)
        self.assertLessEqual(max(seen), 0.99)

    def test_cancel(self):
        with self.assertRaises(c.Cancelled):
            c.encode(self.plan([]), cancelled=lambda: True)



from test_search_api import HAVE_HTTPX, setup_app  # noqa: E402

H = {"X-Media-Clips": "1"}


class Cuts(unittest.TestCase):
    """Shot cuts at the edges: an End a tenth past a cut would keep a frame
    of the next shot, a flash at the loop point."""
    def test_snap_edges(self):
        self.assertEqual(G.snap_edges(10, 12, [11.95]), (10, 11.95))        # End 0.05 past a cut: back to it
        self.assertEqual(G.snap_edges(10, 12, [10.08]), (10.08, 12))        # Start 0.08 before one: on to it
        self.assertEqual(G.snap_edges(10, 12, [11.5, 12.0, 9.95]), (10, 12))  # too far, on End, before Start
        self.assertEqual(G.snap_edges(10, 12, [11.9, 11.95]), (10, 11.9))   # two: the earlier, so neither shows
        self.assertEqual(G.snap_edges(10, 10.6, [10.1, 10.5]), (10, 10.6))  # would leave under half a second
        # A flash at either edge stays out: End before its first, Start after its last.
        self.assertEqual(G.snap_edges(10, 12, [(11.92, 11.97)]), (10, 11.92))
        self.assertEqual(G.snap_edges(10, 12, [(10.02, 10.08)]), (10.08, 12))

    def test_parse(self):
        out = "frame:3 pts:3 pts_time:0.125\nlavfi.scd.time=12.512\nlavfi.scd.time=bad\nlavfi.scd.time=3.25\n"
        self.assertEqual(CU.parse_cuts(out), [3.25, 12.512])

    def test_grid(self):
        self.assertEqual(G.frame_step("24000/1001"), (24000 / 1001, 2))
        self.assertEqual(G.frame_step("bogus"), (None, None))
        self.assertEqual(G.gif_fps("24000/1001"), "24000/2002")
        ch = G.grid_chain("/nofile", 100.0, "30000/1001")
        self.assertEqual(ch[0], "setpts=PTS+100.0000/TB")
        self.assertIn("select='not(mod(round((t-0.0000)*29.970030),3))'", ch)
        self.assertIn("select='gte(t,99.9990)*lt(t,101.9990)*not(mod(round((t-0.0000)*29.970030),3))'",
                      G.grid_chain("/nofile", 100.0, "30000/1001", keep=(100.0, 102.0)))
        self.assertEqual(ch[-1], "setpts=PTS-STARTPTS")
        self.assertNotIn("select", " ".join(G.grid_chain("/nofile", 0, "10")))     # every frame already: nothing to pick
        self.assertIn("metadata=mode=print:key=mc.f:file=/w/f.txt", G.grid_chain("/nofile", 0, "24", frames="/w/f.txt"))
        out = "frame:0    pts:6006   pts_time:6.006\nmc.f=1\nframe:1    pts:6089   pts_time:6.0894\nmc.f=1\n"
        self.assertEqual(G.parse_frames(out), [6.006, 6.0894])

    def test_snapped_plan_shifts_the_caption(self):
        p = mock.Mock(start=10.0, end=12.0, caption=[(0.0, 1.0, "a"), (1.5, 2.0, "b")])
        with mock.patch.object(G.dataclasses, "replace", lambda p, **kw: kw):
            kw = G.snapped(p, [10.1])
        self.assertEqual((kw["start"], kw["end"]), (10.1, 12.0))
        self.assertEqual(kw["caption"], [(0.0, 0.9, "a"), (1.4, 1.9, "b")])
        self.assertIs(G.snapped(p, []), p)


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg missing")
class CutsOnAFile(unittest.TestCase):
    """A film-rate file that cuts from green to yellow at frame 240 (10.010 s)."""
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        cls.src = os.path.join(cls.dir, "cut.mkv")
        subprocess.run(["ffmpeg", "-v", "error", "-y",
                        "-f", "lavfi", "-i", "color=c=green:s=320x180:r=24000/1001:d=10.01",
                        "-f", "lavfi", "-i", "color=c=yellow:s=320x180:r=24000/1001:d=5",
                        "-filter_complex", "[0][1]concat=n=2:v=1,noise=alls=8:allf=t", "-c:v", "libx264",
                        "-preset", "ultrafast", "-g", "48", cls.src], check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir)

    def setUp(self):
        self.share = tempfile.mkdtemp(dir=self.dir)
        self.patches = [mock.patch.object(c, "SHARE", self.share),
                        mock.patch.object(c, "SHARE_STAGING", os.path.join(self.share, ".staging"))]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def frames(self, start, end):
        p = c.plan(make_item(self.src), start, end, dest="share", fmt="gif", caption=[],
                   saved=datetime(2024, 11, 5, 21, 0).astimezone())
        final, _ = c.encode(p)
        im, out = Image.open(final), []
        for i in range(im.n_frames):
            im.seek(i)
            r, g, b = im.convert("RGB").getpixel((im.width // 2, im.height // 2))
            out.append("Y" if r > 150 else "G")
        return out

    def test_finds_the_cut(self):
        cuts = CU.find_cuts(make_item(self.src), 9.5, 10.5)
        self.assertEqual(len(cuts), 1)
        self.assertAlmostEqual(cuts[0], 10.01, places=2)

    def test_end_past_the_cut_drops_the_next_shot(self):
        f = self.frames(8.0, 10.1)                 # End 0.09 s past the cut
        self.assertEqual(set(f), {"G"})
        self.assertEqual(len(f), 24)               # 8.008 .. 9.926, every other frame

    def test_counted_from_the_first_video_frame(self):
        # Counted from 0, a video stream starting 21 ms in puts every frame on
        # the rounding edge of the count, and the picks come out 1-2-4 frames
        # apart.
        with mock.patch.object(G.CU, "video_start", lambda src: 0.021):
            self.assertIn("not(mod(round((t-0.0210)*23.976024),2))", " ".join(G.grid_chain("/x", 0, "24000/1001")))

    def test_even_steps_with_aac_priming(self):
        # AAC that starts before 0 moves the file's start time (-0.023 s):
        # times are put back on the file's own clock (cuts.shift).
        src = os.path.join(self.dir, "aac.mkv")       # 48 kHz: -0.021 s, half a film frame
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc2=s=320x180:r=24000/1001:d=8", "-f", "lavfi", "-i", "sine=d=8:sample_rate=48000",
                        "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", src], check=True)
        p = c.plan(make_item(src), 2.0, 4.0, dest="share", fmt="gif", caption=[],
                   saved=datetime(2024, 11, 5, 21, 0).astimezone())
        im, d = Image.open(c.encode(p)[0]), []
        for i in range(im.n_frames):
            im.seek(i)
            d.append(im.info["duration"])
        self.assertEqual(set(d), {80, 90})
        self.assertIn(len(d), (23, 24))

    def test_even_delays_to_the_last_frame(self):
        p = c.plan(make_item(self.src), 6.1, 10.0, dest="share", fmt="gif", caption=[],
                   saved=datetime(2024, 11, 5, 21, 0).astimezone())
        im, d = Image.open(c.encode(p)[0]), []
        for i in range(im.n_frames):
            im.seek(i)
            d.append(im.info["duration"])
        self.assertEqual(set(d), {80, 90})         # 83.4 ms, to the centisecond; the last one too

    def test_start_before_the_cut_drops_the_old_shot(self):
        f = self.frames(9.9, 12.0)                 # Start 0.11 s before the cut
        self.assertEqual(set(f), {"Y"})

    def test_far_from_a_cut_unchanged(self):
        f = self.frames(9.0, 10.5)                 # 0.49 s past it: a choice, kept
        self.assertIn("Y", f)
        self.assertEqual(f[0], "G")


@unittest.skipUnless(HAVE_HTTPX, "httpx not installed")
class API(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = setup_app(cls.tmp.name)
        cls.cl = TestClient(cls.app.app, base_url="https://testserver")

    @classmethod
    def tearDownClass(cls):
        cls.app.IW._worker.stop()
        cls.tmp.cleanup()

    def setUp(self):
        self.app.JB._jobs.jobs.clear()
        self.app.JB._jobs.pending.clear()
        item = c.Item(row_id=None, rating_key="700", sd={}, md={"title": "The Long Quiet"}, kind="movie",
                      show="The Long Quiet", year="2019", top="Movies", ep="", tag_title="The Long Quiet (2019)",
                      duration=600, version={}, part={"streams": []}, src="/m/700.mkv", dyn="SDR", fps="24",
                      transfer="bt709", dovi=None, size=(1920, 1080), hdr=False, tm_desc="none")
        p = mock.patch.object(self.app.PX, "_get_item", return_value=item)
        p.start()
        self.addCleanup(p.stop)

    def post(self, **kw):
        body = {"library_key": 700, "start": 10, "end": 14, "vault": False, "format": "gif", **kw}
        return self.cl.post("/api/clips", json=body, headers=H)

    def test_gif_job(self):
        r = self.post(caption=[{"start": 10, "end": 12, "text": "Hi"}], height=2160)
        self.assertEqual(r.status_code, 202, r.text)
        v = r.json()
        self.assertEqual((v["format"], v["height"]), ("gif", 360))
        self.assertTrue(v["filename"].endswith(".gif"))
        self.assertEqual(v["caption"], [{"start": 10.0, "end": 12.0, "text": "Hi"}])

    def test_too_long_and_bad_format(self):
        r = self.post(end=20.5)
        self.assertEqual(r.status_code, 400)
        self.assertIn("GIF limit 10 s (clip 10.5 s)", r.json()["error"])
        self.assertEqual(self.post(format="webm").status_code, 422)

    def test_default_caption_endpoint(self):
        d = self.cl.get("/api/gif/caption?library_key=700&start=10&end=14").json()
        self.assertEqual((d["max_seconds"], d["fps"]), (10.0, 12.5))   # no fixed width: the size budget sets it
        self.assertIsInstance(d["lines"], list)


class SavedFilmBars(unittest.TestCase):
    """The film's bars saved in the database: read once per rip, kept across
    restarts, redone for a new rip, never saved after running out of time,
    pruned with the cut scans."""
    def setUp(self):
        import settings as S
        import cuts as CU
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)
        self.src = os.path.join(self.d, "film.mkv")
        with open(self.src, "wb") as f:
            f.write(b"x" * 100)
        p = mock.patch.object(S, "DB_PATH", os.path.join(self.d, "mc.db"))
        p.start()
        self.addCleanup(p.stop)
        G._bars_db.update(ready=False, broken=False)
        CU._db_ready, CU._db_broken = False, False
        G._films.clear()
        G._crops.clear()
        self.reads = 0

    def item(self):
        class It:
            pass
        it = It()
        it.src, it.size, it.dovi, it.duration = self.src, (1920, 1080), None, 100.0
        return it

    def fake_box(self, item, pw, ph, deadline, on_proc, cancelled):
        self.reads += 1
        return (640, 268, 0, 46)

    def test_kept_across_restarts(self):
        with mock.patch.object(G, "_film_box", self.fake_box):
            G.warm_film(self.item())
            self.assertEqual(self.reads, 1)
            G.warm_film(self.item())                       # known: nothing read
            G._films.clear()                               # a rebuild: memory gone, the database isn't
            G.warm_film(self.item())
            self.assertEqual(self.reads, 1)
            mt = os.path.getmtime(self.src)
            self.assertEqual(G._films[(self.src, mt)], (640, 268, 0, 46))

    def test_detect_uses_the_read_ahead(self):
        with mock.patch.object(G, "_film_box", self.fake_box), \
                mock.patch.object(G, "_run_probe", lambda *a, **k: "crop=640:268:0:46\ncropdetect"), \
                mock.patch.object(c, "hw_decode_why_not", lambda item: "test"):
            G.warm_film(self.item())
            G._films.clear()
            crop = G.detect_bars(self.item(), 10.0, 14.0)
        self.assertEqual(self.reads, 1)
        self.assertEqual(crop, (1920, 804, 0, 138))

    def test_new_rip_reads_again(self):
        with mock.patch.object(G, "_film_box", self.fake_box):
            G.warm_film(self.item())
            with open(self.src, "wb") as f:
                f.write(b"y" * 200)
            os.utime(self.src, (1, 1))
            G._films.clear()
            G.warm_film(self.item())
        self.assertEqual(self.reads, 2)

    def test_all_dark_film_saved_as_no_box(self):
        with mock.patch.object(G, "_film_box", lambda *a: None):
            G.warm_film(self.item())
        self.assertIsNone(G._bars_stored(self.src, 640, 360))

    def test_timeout_not_saved(self):
        def slow(item, pw, ph, deadline, on_proc, cancelled):
            self.reads += 1
            return "failed"                                # out of time
        with mock.patch.object(G, "_film_box", slow):
            G.warm_film(self.item())
        self.assertEqual(G._bars_stored(self.src, 640, 360), "unread")
        self.assertEqual(G._films, {})

    def test_cancel_between_samples_not_saved(self):
        # A cancelled read must not come back as "all dark" and be saved for good.
        calls = []

        def probe(cmd, deadline, on_proc, cancelled):
            calls.append(1)
            return "crop=640:268:0:46 cropdetect" if len(calls) < 3 else None
        def cancelled():
            return len(calls) >= 3
        with mock.patch.object(G, "_run_probe", probe):
            mt = os.path.getmtime(self.src)
            film, _ = G._film(self.item(), mt, 640, 360, G.time.monotonic() + 15, None, cancelled)
        self.assertEqual(film, "stopped")
        self.assertEqual(G._bars_stored(self.src, 640, 360), "unread")
        self.assertEqual(G._films, {})

    def test_too_few_samples_not_saved(self):
        with mock.patch.object(G, "_run_probe", lambda *a: None):
            G.warm_film(self.item())
        self.assertEqual(G._bars_stored(self.src, 640, 360), "unread")
        self.assertEqual(G._films, {})

    def test_preview_waits_on_a_read_ahead_within_its_budget_and_cancel(self):
        lock = G._file_lock(self.src)
        lock.acquire()                                     # a read-ahead holding the file
        try:
            t = G.time.monotonic()
            self.assertIsNone(G.detect_bars(self.item(), 1.0, 3.0, cancelled=lambda: G.time.monotonic() - t > 0.5))
            self.assertLess(G.time.monotonic() - t, 2.0)
            with mock.patch.object(G, "CROP_DEADLINE", 0.6):
                t = G.time.monotonic()
                self.assertIsNone(G.detect_bars(self.item(), 1.0, 3.0))
                self.assertLess(G.time.monotonic() - t, 2.0)
        finally:
            lock.release()

    def test_unwritable_database_still_works(self):
        import settings as S
        with mock.patch.object(S, "DB_PATH", "/nonexistent/dir/mc.db"), \
                mock.patch.object(G, "_film_box", self.fake_box):
            G.warm_film(self.item())
            G.warm_film(self.item())
        self.assertEqual(self.reads, 1)                    # memory still holds it

    def test_pruned_with_cut_scans(self):
        import cuts as CU
        gone = os.path.join(self.d, "gone.mkv")
        keep = os.path.join(self.d, "keep.mkv")
        for p in (gone, keep):
            with open(p, "wb") as f:
                f.write(b"z")
        G._bars_store(gone, 640, 360, (1, 1, 0, 0))
        G._bars_store(keep, 640, 360, (1, 1, 0, 0))
        G._bars_store(self.src, 640, 360, None)
        os.remove(gone)
        CU._prune_lock.acquire()
        CU._prune()
        import sqlite3, settings as S
        con = sqlite3.connect(S.DB_PATH)
        paths = {p for (p,) in con.execute("SELECT path FROM gif_film_bars")}
        con.close()
        self.assertEqual(paths, {keep, self.src})


if __name__ == "__main__":
    unittest.main()
