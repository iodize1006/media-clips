"""GIF captions: right-to-left scripts and backslashes."""
import shutil
import subprocess
import tempfile
import unittest

import gif as G


class CaptionText(unittest.TestCase):
    def test_backslash_drawn_once(self):
        self.assertEqual(G._ass_text("C:\\Users\\me"), "C:\\Users\\me")
        self.assertEqual(G._ass_text("a\\nb"), "a\\\u2060nb")          # not libass's soft break
        self.assertEqual(G._ass_text("x{y}z"), "x\\{y\\}z")
        self.assertEqual(G._ass_text("back\\{b}"), "back\\\u2060\\{b\\}")
        self.assertEqual(G._ass_text("one\ntwo"), "one\\Ntwo")

    def test_style_lays_out_by_bidi(self):
        self.assertTrue(G.caption_ass([(0, 1, "x")], 480, 270).split("Style: Caption,")[1].split("\n")[0].endswith(",-1"))

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_hebrew_not_reversed(self):
        """The same Hebrew caption drawn with the style's encoding 1 (laid out
        reversed) and -1 (by bidi): the pictures differ, so -1 takes effect."""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        new = G.caption_ass([(0, 5, "שלום עולם")], 480, 120)
        old = new.replace(",-1\n\n[Events]", ",1\n\n[Events]")
        outs = []
        for name, text in (("old", old), ("new", new)):
            with open(f"{d}/{name}.ass", "w", encoding="utf-8") as f:
                f.write(text)
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:s=480x120:d=1", "-vf",
                            f"subtitles={d}/{name}.ass:fontsdir={G.FONT_DIR}", "-frames:v", "1", "-f", "rawvideo",
                            "-pix_fmt", "gray", f"{d}/{name}.raw"], check=True)
            with open(f"{d}/{name}.raw", "rb") as f:
                outs.append(f.read())
        self.assertNotEqual(outs[0], outs[1])


if __name__ == "__main__":
    unittest.main()
