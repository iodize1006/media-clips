"""Downmix, loudness gain and PGS pre-roll (clipper). ffmpeg/ffprobe are
faked, so this runs anywhere. Run: python3 tools/run_tests.py test_audio_chain"""
import subprocess
import unittest
from unittest import mock

import clipper as c


class Downmix(unittest.TestCase):
    def test_51_keeps_centre_full(self):
        f, label = c.downmix_filter("5.1(side)", 6)
        self.assertEqual(f, "aformat=sample_fmts=fltp,pan=stereo|FL=FC+0.707*FL+0.5*SL|FR=FC+0.707*FR+0.5*SR")
        self.assertEqual(label, "dialogue downmix")

    def test_71_uses_both_surround_pairs(self):
        f, _ = c.downmix_filter("7.1", 8)
        self.assertIn("FL=FC+0.707*FL+0.5*BL+0.5*SL", f)
        self.assertIn("FR=FC+0.707*FR+0.5*BR+0.5*SR", f)
        self.assertNotIn("LFE", f)

    def test_stereo_and_unknown_layouts(self):
        for layout in ("stereo", "mono", "", "hexagonal"):
            self.assertEqual(c.downmix_filter(layout, 2)[0], "aformat=sample_fmts=fltp:channel_layouts=stereo")


class Chain(unittest.TestCase):
    def chain(self, measured, target=-16.0, layout=("5.1", 6)):
        with mock.patch.object(c, "track_layout", return_value=layout), \
             mock.patch.object(c, "measure_loudness", return_value=measured):
            return c.audio_chain("/x.mkv", 0, 10, 20, target)

    def test_off(self):
        af, note = self.chain((-25.0, -6.0), target=0)
        self.assertTrue(af.startswith("aformat=sample_fmts=fltp,pan=stereo"))
        self.assertNotIn("volume", af)

    def test_gain_without_limiter_when_peaks_fit(self):
        af, note = self.chain((-24.0, -12.0))
        self.assertTrue(af.endswith(",volume=8.00dB"))
        self.assertIn("+8.0 dB", note)

    def test_limiter_only_when_peaks_would_pass_the_ceiling(self):
        af, _ = self.chain((-28.0, -3.0))
        self.assertIn("volume=12.00dB,alimiter=", af)

    def test_gain_capped(self):
        af, _ = self.chain((-60.0, -40.0))
        self.assertIn("volume=20.00dB", af)

    def test_turned_down_when_loud(self):
        af, _ = self.chain((-10.0, -0.5))
        self.assertIn("volume=-6.00dB", af)
        self.assertNotIn("alimiter", af)

    def test_unmeasurable_keeps_level(self):
        af, note = self.chain(None)
        self.assertNotIn("volume", af)
        self.assertIn("not measurable", note)


class Measure(unittest.TestCase):
    def measured(self, summary):
        r = subprocess.CompletedProcess([], 0, stdout="", stderr="... Summary:\n" + summary)
        with mock.patch.object(c.subprocess, "run", return_value=r):
            return c.measure_loudness("/x.mkv", 0, 0, 0.3, "anull")

    def test_under_one_block_is_unmeasurable(self):
        self.assertIsNone(self.measured("  I:         -70.0 LUFS\n  Peak:      -12.0 dBFS\n"))

    def test_parsed(self):
        self.assertEqual(self.measured("  I:         -23.5 LUFS\n  Peak:       -4.0 dBFS\n"), (-23.5, -4.0))


class PreRoll(unittest.TestCase):
    def roll(self, t, stdout, rc=0):
        r = subprocess.CompletedProcess([], rc, stdout=stdout, stderr="")
        with mock.patch.object(c.subprocess, "run", return_value=r):
            return c.pgs_pre_roll("/x.mkv", 0, t)

    def test_back_to_the_picture_on_screen(self):
        self.assertEqual(self.roll(14.0, "4.000000,30\n12.000000,7252\n"), 3)      # ceil(2.1)

    def test_palette_update_reaches_back_to_its_picture(self):
        # 9 s: the picture (8 KB); 12 and 13 s: fade steps (palette only, tiny)
        self.assertEqual(self.roll(14.0, "9.000000,8000\n12.000000,40\n13.000000,40\n"), 6)   # ceil(5.1)

    def test_only_small_packets_uses_the_latest(self):
        self.assertEqual(self.roll(14.0, "12.000000,30\n"), 3)

    def test_nothing_in_window(self):
        self.assertEqual(self.roll(100.0, ""), 0)
        self.assertEqual(self.roll(100.5, ""), 1)      # fractional Start keeps a whole-second offset

    def test_never_more_than_ten(self):
        self.assertEqual(self.roll(30.0, "20.000000,9000\n"), 10)

    def test_start_of_file(self):
        self.assertEqual(self.roll(0, "0.000000,9000\n"), 0)
        self.assertEqual(self.roll(3.0, "0.000000,9000\n"), 3)

    def test_probe_failure_keeps_full_pre_roll(self):
        self.assertEqual(self.roll(14.0, "", rc=1), 10)
        with mock.patch.object(c.subprocess, "run", side_effect=subprocess.TimeoutExpired("ffprobe", 15)):
            self.assertEqual(c.pgs_pre_roll("/x.mkv", 0, 14.0), 10)


if __name__ == "__main__":
    unittest.main()
