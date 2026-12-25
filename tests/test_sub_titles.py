"""Subtitle titles from the file's own headers (the media server's listing
has none, so without them the picker shows no title for a track named
"Full Subs (Official Subs)"). Real ffmpeg; skipped without it."""
import os
import shutil
import subprocess
import tempfile
import unittest

import clipper as c


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class SubTitles(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        srt = os.path.join(cls.dir, "a.srt")
        with open(srt, "w") as f:
            f.write("1\n00:00:00,000 --> 00:00:01,000\nHi\n")
        cls.mkv = os.path.join(cls.dir, "x.mkv")
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-f", "lavfi",
                        "-i", "anullsrc=r=48000:cl=mono", "-i", srt, "-i", srt, "-t", "1",
                        "-map", "0:a", "-map", "1:a", "-map", "2", "-map", "3", "-c:a", "aac", "-c:s", "srt",
                        "-metadata:s:a:0", "title=Netflix Dub", "-metadata:s:a:0", "language=eng",
                        "-metadata:s:a:1", "language=jpn",
                        "-metadata:s:s:0", "title=Full Subs (Official Subs)", "-metadata:s:s:1", "title=",
                        cls.mkv], check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def test_titles_by_position_audio_unchanged(self):
        self.assertEqual(c.sub_titles(self.mkv), ["Full Subs (Official Subs)", ""])
        a = c.audio_tracks(self.mkv)
        self.assertEqual([(t["index"], t["lang"], t["title"]) for t in a], [(0, "eng", "Netflix Dub"), (1, "jpn", "")])

    def test_listing_titles_filled_only_where_missing(self):
        tracks = [{"pos": 0, "id": 1, "title": "", "external": False},
                  {"pos": 1, "id": 2, "title": "", "external": False},
                  {"pos": None, "id": 3, "title": "", "external": True}]
        got = c.titled_subs(tracks, self.mkv)
        self.assertEqual([t["title"] for t in got], ["Full Subs (Official Subs)", "", ""])
        self.assertEqual(c.titled_subs([{"pos": 0, "id": 1, "title": "Mine", "external": False}], self.mkv)[0]["title"], "Mine")
        self.assertEqual(c.titled_subs(tracks, "/nope.mkv"), tracks)


if __name__ == "__main__":
    unittest.main()
