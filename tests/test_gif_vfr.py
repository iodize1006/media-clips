"""GIFs from mixed-rate sources: frames picked by time where a stretch
isn't on the stated rate. Run: python3 tools/run_tests.py test_gif_vfr"""
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone

from PIL import Image

import clipper as c
import gif as G
from test_gif import make_item

HAVE_FFMPEG = bool(shutil.which("ffmpeg"))


def ff(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


def delays(path):
    im = Image.open(path)
    out = []
    for i in range(im.n_frames):
        im.seek(i)
        out.append(im.info.get("duration"))
    return out


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not installed")
class MixedRate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = d = tempfile.mkdtemp(prefix="gifvfr-")
        for name, rate in (("a", "24000/1001"), ("b", "30000/1001")):
            ff("-f", "lavfi", "-i", f"testsrc2=s=320x180:r={rate}:d=4", "-c:v", "libx264", "-pix_fmt", "yuv420p",
               f"{d}/{name}.mkv")
        with open(f"{d}/l.txt", "w") as f:
            f.write(f"file {d}/a.mkv\nfile {d}/b.mkv\n")
        ff("-f", "concat", "-safe", "0", "-i", f"{d}/l.txt", "-c", "copy", f"{d}/vfr.mkv")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d, ignore_errors=True)

    def gif(self, src, a, b, name):
        it = make_item(src, duration=8)
        p = c.plan(it, a, b, fmt="gif", dest="share", saved=datetime.now(timezone.utc))
        p.target, p.staging = os.path.join(self.d, name), os.path.join(self.d, "staging")
        return it, G.encode(p, c)[0]

    def test_steady_stretch_picked_by_index(self):
        it = make_item(f"{self.d}/a.mkv", duration=4)
        self.assertIsNone(G.mixed_slop(it, 0.5, 3.5))
        self.assertNotIn("prev_selected_t", ",".join(G.grid_chain(it.src, 0, it.fps, keep=(0.5, 3.5))))

    def test_mixed_stretch_even_and_not_extra_frames(self):
        it, out = self.gif(f"{self.d}/vfr.mkv", 2, 6, "vfr.gif")
        self.assertEqual(it.fps, "24000/1001")          # the file states the first part's rate
        self.assertIsNotNone(G.mixed_slop(it, 2, 6))
        ds = delays(out)
        # 2 s at 12 fps (every 2nd frame of 23.976) and 2 s at 10 fps (every 3rd
        # of 29.97): about 44 frames, not the ~54-60 the index grid gives.
        self.assertTrue(40 <= len(ds) <= 47, (len(ds), ds))
        second = ds[len(ds) // 2 + 4:-1]                 # well inside the 29.97 part
        self.assertTrue(second and max(second) - min(second) <= 10, second)
        self.assertGreaterEqual(min(ds[:-1]), 80, ds)    # no 40 ms frames


if __name__ == "__main__":
    unittest.main()
