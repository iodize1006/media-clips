"""Image subtitles over a file with TrueHD audio: ffmpeg 5.1 makes a
full-size subtitle frame for every packet it reads from the input, and
TrueHD's ~1200 packets a second flood the overlay until the container kills
ffmpeg (a TV episode: 7.9 GB for a 17 s clip, on the GPU path, which
downloads the pre-roll frames before dropping them). So build_cmd reads the
audio through a second input.
Run: python3 tools/run_tests.py test_pgs_truehd"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime

import clipper as c

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import pgs_make as M  # noqa: E402

HAVE_FFMPEG = bool(shutil.which("ffmpeg"))


def item(src, **kw):
    base = dict(row_id=None, rating_key="1", sd={}, md={}, kind="movie", show="M", year="2010", top="Movies", ep="",
                tag_title="M (2010)", duration=120, version={}, part={"streams": []}, src=src, dyn="SDR",
                fps="24000/1001", transfer="bt709", dovi=None, size=(960, 480), hdr=False, tm_desc="none",
                vcodec=("h264", "yuv420p"))
    base.update(kw)
    return c.Item(**base)


def plan(it, image_sub=True, attrib=None):
    return c.Plan(item=it, start=65, end=82, dest="share", encoder="libx264", quality=20, a_idx=0, a_desc="",
                  sub={"id": 5} if image_sub else None, sub_pos=0 if image_sub else None,
                  sub_codec="pgs" if image_sub else "", image_sub=image_sub, sub_desc="",
                  saved=datetime.now().astimezone(), target="/share/x.mp4", staging="/share/.staging",
                  comment="", height=720, attrib=attrib)


class Command(unittest.TestCase):
    def test_audio_from_a_second_read(self):
        cmd, _ = c.build_cmd(plan(item("/x.mkv")), tempfile.gettempdir(), "/tmp/o.mp4", audio_af="anull")
        ins = [i for i, a in enumerate(cmd) if a == "-i"]
        self.assertEqual(len(ins), 2)
        self.assertEqual(cmd[ins[0] + 1], cmd[ins[1] + 1])                 # the same file twice
        d = cmd.index("-discard:a")
        self.assertLess(d, ins[0])                                         # only the first read skips its audio
        self.assertIn("1:a:0", cmd)
        # Both reads start at the same point, so the sound stays in step.
        self.assertEqual(cmd[ins[0] - 1], cmd[ins[1] - 1])

    def test_text_or_no_subs_unchanged(self):
        cmd, _ = c.build_cmd(plan(item("/x.mkv"), image_sub=False), tempfile.gettempdir(), "/tmp/o.mp4", audio_af="anull")
        self.assertEqual(cmd.count("-i"), 1)
        self.assertNotIn("-discard:a", cmd)
        self.assertIn("0:a:0", cmd)


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not installed")
class Encode(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        sup = os.path.join(cls.dir, "t.sup")
        with open(sup, "wb") as f:
            f.write(M.make_sup([(60000, 62000, "Has anyone fed the hens"), (100000, 101000, "Later")], 1080))
        cls.src = os.path.join(cls.dir, "th.mkv")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=960x480:r=24000/1001:d=120",
                        "-i", sup, "-f", "lavfi", "-i", "aevalsrc='if(gte(t,66)*lt(t,66.2),sin(2*PI*1000*t),0)':s=48000:d=200",
                        "-map", "0:v", "-map", "1:s", "-map", "2:a", "-c:v", "libx264", "-preset", "ultrafast", "-g", "48",
                        "-c:s", "copy", "-c:a", "truehd", "-strict", "-2", "-copyts", cls.src], check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def subtitle_frames(self, audio_map):
        r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "info", "-canvas_size", "1920x1080", "-ss", "60",
                            "-t", "10", "-i", self.src, "-filter_complex", "[0:s:0]showinfo,format=rgba[o]",
                            "-map", "[o]", *audio_map, "-f", "null", "-"], capture_output=True, text=True)
        return r.stderr.count("pts_time:")

    def test_truehd_floods_the_subtitles_only_when_read_with_them(self):
        # The mechanism: reading TrueHD from the subtitles' input floods the
        # subtitle branch (~1000 frames a second); not mapping it there doesn't.
        self.assertGreater(self.subtitle_frames(["-map", "0:a:0"]), 5000)
        self.assertLess(self.subtitle_frames([]), 100)
        # And build_cmd never maps the first input's audio with image subtitles.
        cmd, _ = c.build_cmd(plan(item(self.src)), self.dir, "/tmp/o.mp4", preview="libx264", audio_af="anull")
        self.assertNotIn("0:a:0", cmd)

    def test_export_with_sound_in_step(self):
        out = os.path.join(self.dir, "o.mp4")
        cmd, _ = c.build_cmd(plan(item(self.src)), self.dir, out, preview="libx264", audio_af="anull")
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr[-500:])
        r = subprocess.run(["ffmpeg", "-v", "info", "-i", out, "-af", "silencedetect=n=-30dB:d=0.05", "-f", "null", "-"],
                           capture_output=True, text=True)
        ends = [float(ln.split("silence_end:")[1].split("|")[0]) for ln in r.stderr.splitlines() if "silence_end:" in ln]
        self.assertTrue(ends and abs(ends[0] - 1.0) < 0.05, ends)        # the beep at 66 s, 1 s into the clip


if __name__ == "__main__":
    unittest.main()
