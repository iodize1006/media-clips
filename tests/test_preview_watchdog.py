"""Preview watchdog (clipper._Stall, render_preview) and the stretch-only
read of a text subtitle track with no stored copy (range_sub_track).
Without the watchdog a frozen run leaves the preview at "Rendering
preview · 0%" until a setting is changed. Real ffmpeg on small generated
files.
Run: python3 tools/run_tests.py test_preview_watchdog"""
import os
import subprocess
import tempfile
import time
import unittest
from unittest import mock

import clipper as c
from test_gpu_decode import HAVE_FFMPEG, _x264, item, plan

REAL_BUILD = c._real_build_cmd


def srt(path, cues):
    f = lambda t: "%02d:%02d:%02d,%03d" % (t // 3600, t // 60 % 60, int(t % 60), round(t % 1 * 1000))
    with open(path, "w") as fh:
        fh.write("\n".join(f"{i + 1}\n{f(a)} --> {f(b)}\n{text}\n" for i, (a, b, text) in enumerate(cues)))


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg missing")
class Watchdog(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.src = os.path.join(cls.tmp.name, "v.mkv")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=24:d=30",
                        "-f", "lavfi", "-i", "sine=f=440:d=30", "-map", "0", "-map", "1",
                        "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", cls.src], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        fps, transfer, dovi, size, vcodec, matrix, sar = c.video_info(self.src)
        self.item = item(src=self.src, fps=fps, transfer=transfer, size=size, vcodec=vcodec)
        for p in (mock.patch.object(c, "RENDER_NODE", "/dev/null"),
                  mock.patch.object(c, "PREVIEW_ENCODER", "libx264"),
                  mock.patch.object(c, "PREVIEW_STALL", 1.5)):
            p.start()
            self.addCleanup(p.stop)

    def out(self, name):
        return os.path.join(self.tmp.name, name)

    def test_frozen_gpu_run_retries_on_cpu(self):
        """The GPU run never moves (a frozen Quick Sync run): stopped, then the CPU delivers."""
        retried = []

        def frozen_gpu(*a, **k):
            if k.get("hw"):
                return ["sleep", "30"], None
            return _x264(REAL_BUILD(*a, **k))
        t0 = time.monotonic()
        with mock.patch.object(c, "build_cmd", side_effect=frozen_gpu):
            with self.assertLogs("uvicorn.error", "INFO") as logs:
                c.render_preview(plan(self.item, height=c.PREVIEW_HEIGHT), self.out("f.mp4"),
                                 on_retry=lambda: retried.append(1))
        self.assertLess(time.monotonic() - t0, 15)
        self.assertTrue(os.path.getsize(self.out("f.mp4")) > 0)
        self.assertEqual(retried, [1])
        text = "\n".join(logs.output)
        self.assertIn("no progress for 2 s", text.replace("1.5", "2"))
        self.assertIn("trying again on the CPU", text)
        self.assertIn("video decode: CPU, preview", text)
        self.assertIn("first progress after", text)
        self.assertFalse(self.item.hw_failed)          # a stall isn't proof the GPU can't do this file

    def test_two_stalls_fail(self):
        with mock.patch.object(c, "build_cmd", side_effect=lambda *a, **k: (["sleep", "30"], None)):
            t0 = time.monotonic()
            with self.assertRaises(c.ClipError) as e, self.assertLogs("uvicorn.error", "WARNING"):
                c.render_preview(plan(self.item, height=c.PREVIEW_HEIGHT), self.out("x.mp4"))
        self.assertEqual(str(e.exception), "Preview stalled")
        self.assertLess(time.monotonic() - t0, 10)

    def test_stall_then_real_failure_reports_the_failure(self):
        """GPU stalls, the CPU runs fail outright: the real error, not "stalled"."""
        def cmd(*a, **k):
            return (["sleep", "30"] if k.get("hw") else ["sh", "-c", "echo boom >&2; exit 3"]), None
        with mock.patch.object(c, "build_cmd", side_effect=cmd):
            with self.assertRaises(c.ClipError) as e, self.assertLogs("uvicorn.error", "WARNING"):
                c.render_preview(plan(self.item, height=c.PREVIEW_HEIGHT), self.out("y.mp4"))
        self.assertIn("boom", str(e.exception))

    def test_cpu_only_still_retries_once(self):
        """One way to render (no GPU, libx264 only): a stall still gets its one retry."""
        calls = []

        def cmd(*a, **k):
            calls.append(k.get("hw"))
            return (["sleep", "30"], None) if len(calls) == 1 else _x264(REAL_BUILD(*a, **k))
        with mock.patch.object(c, "RENDER_NODE", "/nonexistent"), mock.patch.object(c, "build_cmd", side_effect=cmd):
            with self.assertLogs("uvicorn.error", "INFO"):
                c.render_preview(plan(self.item, height=c.PREVIEW_HEIGHT), self.out("z.mp4"))
        self.assertEqual(calls, [False, False])
        self.assertTrue(os.path.getsize(self.out("z.mp4")) > 0)

    def test_slow_but_moving_run_is_left_alone(self):
        """Progress every 0.6 s for 4 s, longer than the window in all: never stopped."""
        script = "for i in 1 2 3 4 5 6 7; do echo out_time_us=${i}000000; sleep 0.6; done"
        with mock.patch.object(c, "build_cmd", side_effect=lambda *a, **k: (["sh", "-c", script], None)):
            got = c.render_preview(plan(self.item, height=c.PREVIEW_HEIGHT), self.out("s.mp4"))
        self.assertEqual(got, self.out("s.mp4"))

    def test_reports_without_time_moving_count_as_stalled(self):
        """ffmpeg reports twice a second even with no frame out: the same out_time isn't progress."""
        script = "while true; do echo out_time_us=0; sleep 0.2; done"
        with mock.patch.object(c, "build_cmd", side_effect=lambda *a, **k: (["sh", "-c", script], None)):
            with self.assertRaises(c.ClipError) as e, self.assertLogs("uvicorn.error", "WARNING"):
                c.render_preview(plan(self.item, height=c.PREVIEW_HEIGHT), self.out("r.mp4"))
        self.assertEqual(str(e.exception), "Preview stalled")


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg missing")
class StretchRead(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        d = cls.tmp.name
        # Dense lines every 2 s, one held 95-112, and a long quiet stretch
        # after 120 s with one last line at 590 s.
        cues = [(a, a + 1.5, f"Line at {a}") for a in range(0, 120, 2)] + [(95, 112, "Long line"), (590, 591, "Last")]
        srt(os.path.join(d, "s.srt"), sorted(cues))
        cls.src = os.path.join(d, "v.mkv")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=24:d=600",
                        "-f", "lavfi", "-i", "sine=f=440:d=600", "-i", os.path.join(d, "s.srt"),
                        "-map", "0", "-map", "1", "-map", "2", "-c:v", "libx264", "-preset", "ultrafast", "-g", "48",
                        "-c:a", "aac", "-c:s", "srt", cls.src], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def plan(self, start, end):
        fps, transfer, dovi, size, vcodec, matrix, sar = c.video_info(self.src)
        it = item(src=self.src, fps=fps, transfer=transfer, size=size, vcodec=vcodec, duration=600)
        p = plan(it, height=c.PREVIEW_HEIGHT, sub_pos=0)
        p.start, p.end = start, end
        p.sub, p.sub_codec = {"id": 7}, "srt"
        return p

    def events(self, path):
        with open(path) as f:
            return [ln for ln in f if ln.startswith("Dialogue:")]

    def test_reads_the_stretch_in_source_time(self):
        work = tempfile.mkdtemp(dir=self.tmp.name)
        with self.assertLogs("uvicorn.error", "INFO") as logs:
            path = c.range_sub_track(self.plan(100, 104), work)
        ev = self.events(path)
        self.assertTrue(any("0:01:40.00" in e and "Line at 100" in e for e in ev))
        self.assertTrue(any("Long line" in e for e in ev))        # on screen at Start, from before it
        self.assertFalse(any("Line at 80," in e or e.rstrip().endswith("Line at 80") for e in ev))   # before the lookback
        self.assertFalse(any("Last" in e for e in ev))
        self.assertIn("no stored copy of track 7", "\n".join(logs.output))

    def test_stops_in_a_quiet_stretch(self):
        """No line after End for minutes: the read stops at End, not at the
        next line. Late in the file too (ffmpeg's own progress counts from the
        seek: taken as file time, 400-404 would read on to the end of the file)."""
        for start in (115, 400):
            work = tempfile.mkdtemp(dir=self.tmp.name)
            seen = []
            with self.assertLogs("uvicorn.error", "INFO") as logs:
                path = c.range_sub_track(self.plan(start, start + 4), work, on_proc=seen.append)
            self.assertTrue(path)
            self.assertFalse(any("Last" in e for e in self.events(path)), start)
            self.assertEqual(len(seen), 1)
            self.assertIn(f"-{c.short_time(start + 5)} of it", "\n".join(logs.output))   # stopped a second past End

    def test_image_or_sidecar_tracks_are_left_alone(self):
        p = self.plan(10, 14)
        p.image_sub = True
        self.assertIsNone(c.range_sub_track(p, self.tmp.name))
        p = self.plan(10, 14)
        p.sub = {"id": 7, "subtitle_location": "external"}
        self.assertIsNone(c.range_sub_track(p, self.tmp.name))

    def test_preview_never_reads_the_whole_file(self):
        """The stretch read fails: the preview says so instead of falling back to a read it can't finish."""
        with mock.patch.object(c, "stored_sub_track", return_value=None), \
             mock.patch.object(c, "range_sub_track", return_value=None), mock.patch.object(c, "RENDER_NODE", "/nonexistent"):
            with self.assertRaises(c.ClipError) as e:
                c.render_preview(self.plan(100, 104), os.path.join(self.tmp.name, "n.mp4"))
        self.assertIn("Couldn't read the subtitles", str(e.exception))

    def test_cancelled_read_is_quiet(self):
        work = tempfile.mkdtemp(dir=self.tmp.name)
        with mock.patch.object(c.logging.getLogger("uvicorn.error"), "warning") as warn:
            self.assertIsNone(c.range_sub_track(self.plan(100, 104), work, on_proc=c.stop, cancelled=lambda: True))
        warn.assert_not_called()

    def test_out_of_time_gives_up(self):
        work = tempfile.mkdtemp(dir=self.tmp.name)
        p = self.plan(10, 14)
        real = subprocess.Popen

        def slow(cmd, **k):          # an ffmpeg that never answers
            return real(["sleep", "30"], **k)
        with mock.patch.object(c.subprocess, "Popen", side_effect=slow):
            t0 = time.monotonic()
            with self.assertLogs("uvicorn.error", "WARNING") as logs:
                self.assertIsNone(c.range_sub_track(p, work, timeout=1))
        self.assertLess(time.monotonic() - t0, 8)
        self.assertIn("ran out of time", "\n".join(logs.output))

    def test_preview_burns_from_the_stretch(self):
        """No stored copy: the preview's subtitles filter reads range.ass, not the source."""
        cmds = []

        def spy(*a, **k):
            cmd, sub_file = _x264(REAL_BUILD(*a, **k))
            cmds.append(" ".join(cmd))
            return cmd, sub_file
        out = os.path.join(self.tmp.name, "b.mp4")
        with mock.patch.object(c, "PREVIEW_ENCODER", "libx264"), mock.patch.object(c, "RENDER_NODE", "/nonexistent"), \
             mock.patch.object(c, "stored_sub_track", return_value=None), mock.patch.object(c, "build_cmd", side_effect=spy):
            with self.assertLogs("uvicorn.error", "INFO"):
                c.render_preview(self.plan(100, 104), out)
        self.assertTrue(os.path.getsize(out) > 0)
        self.assertIn("range.ass", cmds[0])
        self.assertNotIn(":si=", cmds[0])


if __name__ == "__main__":
    unittest.main()
