"""Non-square sources (DVDs) come out in square pixels: previews, exports
and stills are sized by their display shape and carry no stretch flag.
Run: python3 tools/run_tests.py test_square_pixels"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from types import SimpleNamespace

import clipper as c

HERE = os.path.dirname(os.path.abspath(__file__))
HAVE_FFMPEG = bool(shutil.which("ffmpeg"))


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height,sample_aspect_ratio", "-of", "json", path],
                         capture_output=True, text=True, check=True).stdout
    s = json.loads(out)["streams"][0]
    return s["width"], s["height"], s.get("sample_aspect_ratio", "1:1")


class Sizes(unittest.TestCase):
    def test_parse_sar(self):
        self.assertAlmostEqual(c.parse_sar("16:15"), 16 / 15)
        self.assertAlmostEqual(c.parse_sar("32:27"), 32 / 27)
        for square in ("1:1", "0:1", "N/A", "", None, "x:y", "100:101"):
            self.assertEqual(c.parse_sar(square), 1.0, square)

    def test_out_size(self):
        self.assertEqual(c.out_size((720, 576), 360, 16 / 15), (480, 360))     # PAL 4:3 DVD
        self.assertEqual(c.out_size((720, 480), 360, 32 / 27), (640, 360))     # NTSC 16:9
        self.assertEqual(c.out_size((720, 576), 360, 64 / 45), (640, 360))     # PAL 16:9
        self.assertEqual(c.out_size((720, 480), 360, 8 / 9), (480, 360))       # NTSC 4:3 (640x480 on screen)
        self.assertEqual(c.out_size((720, 576), 720, 16 / 15), (768, 576))     # export cap above the source: display size
        self.assertEqual(c.out_size((1920, 1080), 360), (640, 360))            # square: unchanged
        self.assertEqual(c.out_size((1920, 1080), 360, 1.0), (640, 360))

    def test_scale_filter(self):
        self.assertEqual(c.scale_filter(360, (720, 576), 16 / 15), "scale=480:360,setsar=1")
        # Square with a known size: out_size's exact numbers too.
        self.assertEqual(c.scale_filter(360, (1920, 1080), 1.0), "scale=640:360,setsar=1")
        self.assertIn("force_original_aspect_ratio", c.scale_filter(360))
        self.assertEqual(c.scale_filter(360, (0, 0), 16 / 15), c.scale_filter(360))   # size unknown

    def test_image_sub_scales(self):
        v, s = c.image_sub_scales((720, 480), 360, 32 / 27)
        self.assertEqual(v, ["scale=640:360"])
        self.assertEqual(s, ["scale=640:360"])     # the subtitle canvas stretches with the picture
        self.assertEqual(c.image_sub_scales((1920, 1080), 360), (["scale=640:360"], ["scale=640:360"]))

    def test_square_letterbox_canvas_unchanged(self):
        # Square sources keep one factor for the subtitle canvas: 1920x800 at
        # a 720p cap shrinks the 1920x1080 canvas to 1280x720, not 1280x718.
        self.assertEqual(c.image_sub_scales((1920, 800), 720), (["scale=1280:532"], ["scale=1280:720"]))
        self.assertEqual(c.image_sub_scales((3840, 1744), 720)[1], ["scale=1280:720"])

    def test_sar_clamped(self):
        for broken in ("100000:1", "1:100000", "inf:1", "nan:1"):
            self.assertEqual(c.parse_sar(broken), 1.0, broken)

    def test_still_size(self):
        import app
        dvd = SimpleNamespace(size=(720, 576), sar=16 / 15)
        self.assertEqual(app.PV._still_size(dvd), (768, 576))
        self.assertEqual(app.PV._still_scale(dvd), "scale=768:576,setsar=1")
        bd = SimpleNamespace(size=(1920, 1080), sar=1.0)
        self.assertEqual(app.PV._still_scale(bd), "scale=-2:'min(1080,ih)'")
        self.assertEqual(app.PV._still_size(SimpleNamespace(size=(3840, 2160), sar=1.0)), (1920, 1080))


def item_for(src):
    fps, transfer, dovi, size, vcodec, matrix, sar = c.video_info(src)
    return c.Item(row_id=None, rating_key="1", sd={}, md={}, kind="movie", show="M", year="2010", top="Movies", ep="",
                  tag_title="M (2010)", duration=30, version={}, part={"streams": []}, src=src, dyn="SDR",
                  fps=fps, transfer=transfer, dovi=dovi, size=size, hdr=False, tm_desc="none", vcodec=vcodec,
                  sar=sar)


def plan_for(item, image_sub=False, height=c.PREVIEW_HEIGHT):
    return c.Plan(item=item, start=2, end=8, dest="share", encoder="h264_qsv", quality=20, a_idx=0, a_desc="",
                  sub=None, sub_pos=0 if image_sub else None, sub_codec="dvd_subtitle" if image_sub else "",
                  image_sub=image_sub, sub_desc="off", saved=datetime.now().astimezone(),
                  target="/share/x.mp4", staging="/share/.staging", comment="", height=height)


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg missing")
class Render(unittest.TestCase):
    """The real ffmpeg graph on generated anamorphic files (libx264 standing
    in for Quick Sync, which this machine doesn't have)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        t = cls.tmp.name
        cls.pal43 = os.path.join(t, "pal43.mkv")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=720x576:r=25:d=12",
                        "-f", "lavfi", "-i", "sine=d=12", "-vf", "setsar=16/15", "-c:v", "libx264",
                        "-preset", "ultrafast", "-c:a", "aac", cls.pal43], check=True)
        # NTSC 16:9 with a VobSub track, as on many TV and anime DVDs.
        sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))
        import vobsub_make as M
        srt = os.path.join(t, "s.srt")
        with open(srt, "w") as f:
            f.write("1\n00:00:01,000 --> 00:00:11,000\nSquare pixels now.\n")
        idx = os.path.join(t, "s.idx")
        with open(srt) as f:
            M.make_idx_sub(M.P.parse_srt(f.read()), idx)
        cls.ntsc169 = os.path.join(t, "ntsc169.mkv")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=black:s=720x480:r=24:d=12",
                        "-f", "lavfi", "-i", "sine=d=12", "-i", idx, "-map", "0:v", "-map", "1:a", "-map", "2:s",
                        "-vf", "setsar=32/27", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                        "-c:s", "copy", cls.ntsc169], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_plan(self, p, name):
        out = os.path.join(self.tmp.name, name)
        cmd, _ = c.build_cmd(p, self.tmp.name, out, preview="libx264", audio_af="anull")
        r = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        return out

    def test_probe_reads_sar(self):
        self.assertAlmostEqual(item_for(self.pal43).sar, 16 / 15)
        self.assertAlmostEqual(item_for(self.ntsc169).sar, 32 / 27)

    def test_pal_preview(self):
        out = self.run_plan(plan_for(item_for(self.pal43)), "pal.mp4")
        self.assertEqual(probe(out), (480, 360, "1:1"))

    def test_pal_export_cap_above_source(self):
        out = self.run_plan(plan_for(item_for(self.pal43), height=720), "pal720.mp4")
        self.assertEqual(probe(out), (768, 576, "1:1"))

    def test_still(self):
        import io
        import app
        from PIL import Image
        for src, size, pos in ((self.pal43, (768, 576), None), (self.ntsc169, (854, 480), 0)):
            item = item_for(src)
            r = app.PV._still(item, 3, pos, [app.PV._still_scale(item), "format=yuvj420p"],
                           ["-frames:v", "1", "-c:v", "mjpeg", "-q:v", "3", "-f", "image2pipe", "pipe:1"],
                           None, None, self.tmp.name)
            self.assertEqual(Image.open(io.BytesIO(r.body)).size, size, src)

    def test_gpu_still_with_label(self):
        """GPU stills shrink at the stored shape; with a label the tail's
        scale must still turn them square before the overlay."""
        import app
        from unittest import mock
        item = item_for(self.pal43)
        seen = []

        def fake(cmd, **kw):
            seen.append(cmd)
            return SimpleNamespace(returncode=0, stdout=b"x", stderr=b"")
        with mock.patch.object(app.PV.subprocess, "run", fake):
            app.PV._still(item, 3, None, [app.PV._still_scale(item), "format=yuvj420p"],
                       ["-f", "image2pipe", "pipe:1"], {"corner": "tl", "parts": ["title"], "fade": 0},
                       None, self.tmp.name, hw=True)
        cmd = next(x for x in seen if "-filter_complex" in x)     # (stills probe the container first)
        graph = cmd[cmd.index("-filter_complex") + 1]
        self.assertIn("scale_vaapi", graph)
        self.assertIn("scale=768:576,setsar=1[b]", graph)

    def test_gpu_export_with_label(self):
        p = plan_for(item_for(self.pal43))
        p.attrib = {"corner": "tl", "parts": ["title"], "fade": 0}
        cmd, _ = c.build_cmd(p, self.tmp.name, os.path.join(self.tmp.name, "g.mp4"), hw=True)
        graph = cmd[cmd.index("-filter_complex") + 1]
        self.assertIn("scale_vaapi=w=480:h=360", graph)
        # The GPU makes the square size itself; no CPU scale after it (it
        # turns AMD's SD frames green), only the flag.
        head = graph.split("[base]")[0]
        self.assertIn("hwdownload,format=nv12,setpts=PTS-STARTPTS,setsar=1", head)
        self.assertNotIn("scale=480:360", head)

    def test_ntsc_widescreen_with_vobsub(self):
        out = self.run_plan(plan_for(item_for(self.ntsc169), image_sub=True), "ntsc.mp4")
        self.assertEqual(probe(out), (640, 360, "1:1"))
        # The subtitle is burned in and stretched with the picture: white text
        # on black, centred and wider than it is on the stored frame.
        png = os.path.join(self.tmp.name, "f.png")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "3", "-i", out, "-frames:v", "1", png], check=True)
        from PIL import Image
        im = Image.open(png).convert("L")
        box = im.point(lambda v: 255 if v > 128 else 0).getbbox()
        self.assertIsNotNone(box, "no subtitle in the frame")
        self.assertGreater(box[1], 200)                           # lower part of the picture
        self.assertLess(abs((box[0] + box[2]) / 2 - 320), 40)    # centred


if __name__ == "__main__":
    unittest.main()


class CaptionsInVideo(unittest.TestCase):
    """EIA-608 captions inside the video (a WEB-DL) can't be burned in: no
    stream for the subtitles filter. The track is never the default, and
    asking for it is refused."""
    def test_not_the_default_and_refused_when_asked(self):
        import clipper as c
        from types import SimpleNamespace
        streams = [{"type": "1", "id": 1},
                   {"type": "3", "id": 7, "subtitle_codec": "eia_608", "selected": "1"}]
        item = SimpleNamespace(part={"streams": streams}, sd={"subtitles": "1", "subtitle_codec": "eia_608"})
        self.assertIsNone(c.default_subtitle(item))
        with self.assertRaisesRegex(c.ClipError, "inside the video"):
            c.plan(SimpleNamespace(part={"streams": streams}, sd={}, src="/x.mkv", duration=100, size=(1280, 720),
                                   hdr=False, fps="24", sar=1.0, unclippable=False, dyn=None, tm_desc=None,
                                   version={}, kind="movie", md={}, rating_key="1", row_id=1),
                   0, 5, sub_id=7)
