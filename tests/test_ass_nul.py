"""A NUL in an ASS track's header (Matroska headers can end in one, and
ffmpeg copies it into the .ass it writes) makes ffmpeg read no lines from
the stored copy: the burn-in draws nothing and says nothing. So the copy
is written without control characters.
Run: python3 tools/run_tests.py test_ass_nul"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import clipper as c

HAVE_FFMPEG = bool(shutil.which("ffmpeg"))
ASS = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,sans-serif,71,&H00FFFFFF,&H00FFFFFF,&H000F0F0F,&H000F0F0F,0,0,0,0,100,100,0,0.00,1,2.37,1.97,2,20,20,20,0
\x00
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:05.00,Default,,0,0,0,,{\\b1}{\\an2}Brace, brace.{\\b0}
Dialogue: 0,0:00:06.00,0:00:07.00,Default,,0,0,0,,Hmm.
"""


def packets(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-show_entries", "stream=nb_read_packets",
                          "-of", "csv=p=0", path], capture_output=True, text=True).stdout.strip()
    return int(out) if out.isdigit() else 0


class Clean(unittest.TestCase):
    def test_control_characters_go_text_stays(self):
        got = c.clean_ass_text("a\x00b\tc\r\nd\x1fé\n")
        self.assertEqual(got, "ab\tc\r\ndé\n")

    def test_stored_copy_written_clean(self):
        with tempfile.TemporaryDirectory() as work:
            p = SimpleNamespace(sub={"id": 7}, image_sub=False, item=SimpleNamespace(src="/x.mkv"))
            fake = SimpleNamespace(load_raw=lambda key: {"tracks": {"7": ASS}}, file_key=lambda src: ("k", 0))
            with mock.patch.dict(sys.modules, {"indexer": fake}):
                path = c.stored_sub_track(p, work)
            with open(path, "rb") as f:
                self.assertNotIn(b"\x00", f.read())
            if HAVE_FFMPEG:
                self.assertEqual(packets(path), 2)

    @unittest.skipUnless(HAVE_FFMPEG, "ffmpeg missing")
    def test_the_fault_itself(self):
        """With the NUL left in, ffmpeg reads nothing: if this ever starts
        passing lines through, the cleaning is no longer what saves it."""
        with tempfile.TemporaryDirectory() as t:
            raw = os.path.join(t, "raw.ass")
            with open(raw, "w", encoding="utf-8") as f:
                f.write(ASS)
            self.assertEqual(packets(raw), 0)

    @unittest.skipUnless(HAVE_FFMPEG, "ffmpeg missing")
    def test_burned_in_from_the_cleaned_copy(self):
        from PIL import Image, ImageChops
        with tempfile.TemporaryDirectory() as t:
            sub = os.path.join(t, "sub.ass")
            with open(sub, "w", encoding="utf-8") as f:
                f.write(c.clean_ass_text(ASS))
            frames = []
            for vf in (f"subtitles=filename={sub}", "null"):
                png = os.path.join(t, "f.png")
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=gray:s=640x360:r=25:d=4",
                                "-vf", vf, "-ss", "2", "-frames:v", "1", png], check=True)
                frames.append(Image.open(png).convert("L").copy())
            self.assertGreater(sum(ImageChops.difference(*frames).histogram()[70:]), 200)


if __name__ == "__main__":
    unittest.main()
