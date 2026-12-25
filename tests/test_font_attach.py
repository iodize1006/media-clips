"""Font attachments are dumped under names made by the app, never the
file's own."""
import glob
import os
import shutil
import subprocess
import tempfile
import unittest

import clipper as c

FONT = sorted(glob.glob(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fonts", "*.ttf")))[0]


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class FontAttachments(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.target = os.path.join(self.tmp, "target.db")
        with open(self.target, "w") as f:
            f.write("ORIGINAL")
        self.src = os.path.join(self.tmp, "src.mkv")
        names = [(self.target, "application/x-truetype-font"),        # absolute path
                 ("../../escaped.ttf", "application/x-truetype-font"),  # climbs out
                 ("Open Sans Bold.ttf", "application/x-truetype-font"), # a real-looking name with spaces
                 ("cover.jpg", "image/jpeg")]                          # not a font
        cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=black:s=64x36:d=1"]
        for n, _ in names:
            cmd += ["-attach", FONT]
        for i, (n, mime) in enumerate(names):
            cmd += [f"-metadata:s:t:{i}", f"filename={n}", f"-metadata:s:t:{i}", f"mimetype={mime}"]
        subprocess.run(cmd + ["-c:v", "libx264", self.src], check=True)
        self.work = os.path.join(self.tmp, "a", "b", "work")
        os.makedirs(self.work)

    def test_names_from_file_never_used(self):
        fontdir, n = c.extract_fonts(self.src, self.work)
        with open(self.target) as f:
            self.assertEqual(f.read(), "ORIGINAL")
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "a", "escaped.ttf")))
        self.assertFalse(glob.glob(os.path.join(self.tmp, "**", "escaped.ttf"), recursive=True))
        got = sorted(os.listdir(fontdir))
        self.assertEqual(n, 3)                                  # three fonts, the jpeg skipped
        self.assertTrue(all(g.startswith("font_") and g.endswith(".ttf") for g in got), got)
        with open(FONT, "rb") as f:
            want = f.read()
        for g in got:
            with open(os.path.join(fontdir, g), "rb") as f:
                self.assertEqual(f.read(), want)

    def test_no_attachments(self):
        plain = os.path.join(self.tmp, "plain.mkv")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=black:s=64x36:d=1",
                        "-c:v", "libx264", plain], check=True)
        fontdir, n = c.extract_fonts(plain, self.work)
        self.assertEqual((n, os.listdir(fontdir)), (0, []))


if __name__ == "__main__":
    unittest.main()
