"""Shot cuts (cuts.py): times on the file's own clock, the chunk cache, and
a failed scan not cached. Run: python3 tools/run_tests.py test_cuts"""
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import cuts as CU

HAVE_FFMPEG = bool(shutil.which("ffmpeg"))


class Item:
    def __init__(self, src, duration=60):
        self.src, self.duration, self.dovi = src, duration, None


class Parse(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(CU.parse_cuts("frame:1 pts:2\nlavfi.scd.time=4.2501\nlavfi.scd.time=1\nx=2\n"), [1.0, 4.25])


class Boundaries(unittest.TestCase):
    """Detections to boundaries."""
    F = 1 / 24

    def test_flash_is_one_boundary(self):
        self.assertEqual(CU.boundaries([10.0, 10.0 + 2 * self.F]), [(10.0, 10.0 + 2 * self.F)])

    def test_real_fast_cutting_stays(self):
        xs = [1.0, 1.4, 1.65, 2.2, 2.45, 3.0]              # fast-cut anime: 0.25-0.55 s shots
        self.assertEqual(CU.boundaries(xs), [(x, x) for x in xs])

    def test_drawings_on_3s_and_4s_keep_their_ends(self):
        for every in (3, 4):
            run = [5 + every * self.F * i for i in range(10)]
            self.assertEqual(CU.boundaries(run), [(run[0], run[0]), (run[-1], run[-1])])

    def test_three_drawings_are_not_a_run(self):
        xs = [5, 5 + 4 * self.F, 5 + 8 * self.F]
        self.assertEqual(len(CU.boundaries(xs)), 3)

    def test_uneven_close_detections_pair_up(self):
        self.assertEqual(CU.boundaries([1, 1.1, 1.3, 1.4, 1.6]), [(1, 1.1), (1.3, 1.4), (1.6, 1.6)])

    def test_a_burst_stops_growing(self):
        xs = [1.0, 1.1, 1.2, 1.3, 1.45]                     # each under BURST apart, uneven
        self.assertTrue(all(b - a <= CU.BURST_SPAN for a, b in CU.boundaries(xs)))


class Cache(unittest.TestCase):
    def setUp(self):
        CU._cache.clear()

    def test_chunks_and_failures(self):
        item = Item("/nofile", duration=100)
        calls = []

        def fake(it, a, b, **kw):
            calls.append((round(a, 1), round(b, 1)))
            return None if a > 19 else [t for t in (5.0, 12.0, 19.99) if a <= t <= b]
        with mock.patch.object(CU, "find_cuts", fake):
            self.assertEqual(CU.window(item, 3, 25), (3, 25, [5.0, 12.0, 19.99]))   # 20-30 failed: nothing from it
            self.assertEqual(calls, [(-0.2, 10.0), (9.8, 20.0), (19.8, 30.0)])
            calls.clear()
            CU.window(item, 4, 26)
            self.assertEqual(calls, [(19.8, 30.0)])            # the failed chunk is asked again, the rest cached
        self.assertEqual(CU.window(item, 0, 500)[1], CU.MAX_SPAN)   # capped

    def test_busy_or_cancelled_answers_what_is_covered(self):
        item = Item("/nofile", duration=100)
        with mock.patch.object(CU, "find_cuts", lambda it, a, b, **kw: [a + 1]):
            CU.window(item, 0, 10)                                  # chunk 0 cached
            self.assertTrue(CU._scan.acquire())                     # someone else's scan running
            try:
                self.assertEqual(CU.window(item, 0, 25, wait=0.05), (0, 10.0, [0.8]))
            finally:
                CU._scan.release()
            self.assertEqual(CU.window(item, 0, 25, cancelled=lambda: True), (0, 10.0, [0.8]))
            self.assertEqual(CU.window(item, 0, 25)[1], 25)

    def test_failed_probe_not_cached(self):
        CU._starts_cached.cache_clear()
        with mock.patch.object(CU.subprocess, "run", side_effect=OSError("spinning up")):
            self.assertEqual(CU._starts("/x", 1), (0.0, 0.0))
        self.assertEqual(CU._starts_cached.cache_info().currsize, 0)


class Saved(unittest.TestCase):
    """Scans kept in the database: never read twice, a new rip starts over,
    rows of files that are gone are pruned."""
    def setUp(self):
        import settings as S
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)
        self.src = os.path.join(self.d, "film.mkv")
        with open(self.src, "wb") as f:
            f.write(b"x" * 100)
        p = mock.patch.object(S, "DB_PATH", os.path.join(self.d, "mc.db"))
        p.start()
        self.addCleanup(p.stop)
        # A test in another file that leaves the database "broken" (an
        # unwritable DB_PATH) turns saved scans off for these when run in
        # one process.
        CU._db_ready, CU._db_broken = False, False
        CU._cache.clear()
        self.calls = []

    def scan(self, it, a, b, **kw):
        self.calls.append(round(a + CU.LEAD, 1))
        return [round(a + CU.LEAD + 5, 3)]

    def run_window(self, a, b):
        with mock.patch.object(CU, "find_cuts", self.scan):
            return CU.window(Item(self.src, duration=100), a, b)

    def test_kept_across_restarts(self):
        self.assertEqual(self.run_window(3, 18)[2], [5.0, 15.0])
        self.assertEqual(self.calls, [0.0, 10.0])
        CU._cache.clear()                                  # a rebuild: memory gone, the database isn't
        self.assertEqual(self.run_window(3, 18)[2], [5.0, 15.0])
        self.assertEqual(self.calls, [0.0, 10.0])          # nothing read again

    def test_new_rip_starts_over(self):
        self.run_window(3, 18)
        os.utime(self.src, (1, 1))                         # replaced: another modified time
        CU._cache.clear()
        self.run_window(3, 8)
        self.assertEqual(self.calls, [0.0, 10.0, 0.0])
        con = CU._connect()
        n = con.execute("SELECT COUNT(*) FROM cut_chunks").fetchone()[0]
        con.close()
        self.assertEqual(n, 1)                             # the old rip's rows dropped

    def test_new_scan_version_starts_over(self):
        self.run_window(3, 8)
        CU._cache.clear()
        with mock.patch.object(CU, "SCAN_VERSION", "other"):
            self.run_window(3, 8)
        self.assertEqual(self.calls, [0.0, 0.0])

    def paths(self):
        con = CU._connect()
        try:
            return {p for (p,) in con.execute("SELECT DISTINCT path FROM cut_chunks")}
        finally:
            con.close()

    def prune(self):
        self.assertTrue(CU._prune_lock.acquire(blocking=False))
        CU._prune()

    def test_gone_files_pruned(self):
        for name in ("a.mkv", "b.mkv"):
            p = os.path.join(self.d, name)
            with open(p, "wb") as f:
                f.write(b"y")
            CU._store(p, CU._file_key(p), 0, [1.0])
        self.run_window(3, 8)
        os.remove(os.path.join(self.d, "a.mkv"))
        self.prune()
        self.assertEqual(self.paths(), {self.src, os.path.join(self.d, "b.mkv")})

    def test_old_version_and_old_rip_rows_pruned(self):
        """Rows nothing can use any more go at the daily prune, not only when
        that file is opened again."""
        CU._store(self.src, CU._file_key(self.src), 0, [1.0])
        b = os.path.join(self.d, "b.mkv")
        with open(b, "wb") as f:
            f.write(b"y")
        CU._store(b, CU._file_key(b), 0, [1.0])
        con = CU._connect()
        try:
            con.execute("INSERT INTO cut_chunks VALUES (?,?,?,?,?,?,?)", (b, 1, 1, 1.0, CU._version(b), "[]", 0))
            con.execute("INSERT INTO cut_chunks VALUES (?,?,?,?,?,?,?)", (self.src, 1, *CU._file_key(self.src),
                                                                          "old-version", "[]", 0))
            con.commit()
        finally:
            con.close()
        self.prune()
        con = CU._connect()
        try:
            rows = sorted(con.execute("SELECT path, chunk FROM cut_chunks").fetchall())
        finally:
            con.close()
        self.assertEqual(rows, sorted([(self.src, 0), (b, 0)]))

    def test_missing_folder_or_most_gone_not_pruned(self):
        # A pool not mounted yet: its folder is missing; or most files look gone.
        CU._store("/not/mounted/x.mkv", (1, 1.0), 0, [1.0])
        self.run_window(3, 8)
        self.prune()
        self.assertIn("/not/mounted/x.mkv", self.paths())
        lone = os.path.join(self.d, "lone.mkv")
        CU._store(lone, (1, 1.0), 0, [1.0])        # gone, folder there, but 1 of 3 with x.mkv? make most gone:
        for i in range(3):
            CU._store(os.path.join(self.d, f"g{i}.mkv"), (1, 1.0), 0, [1.0])
        self.prune()
        self.assertIn(lone, self.paths())          # 4 of 6 look gone: nothing dropped

    def test_prune_runs_in_the_background_a_day_after_start(self):
        self.assertGreater(CU._last_prune, 0)      # not at every restart
        with mock.patch.object(CU, "_last_prune", 0), mock.patch.object(CU.threading, "Thread") as th:
            CU._store(self.src, CU._file_key(self.src), 0, [])
        th.assert_called_once()
        CU._prune_lock.release()

    def test_unwritable_database_still_gives_cuts(self):
        import settings as S
        with mock.patch.object(S, "DB_PATH", "/nonexistent/dir/mc.db"), self.assertLogs("uvicorn.error", "WARNING") as lg:
            self.assertEqual(self.run_window(3, 8)[2], [5.0])
            CU._cache.clear()
            self.run_window(3, 8)
        self.assertEqual(len([m for m in lg.output if "memory only" in m]), 1)    # said once
        CU._db_broken = False

    def test_database_hits_respect_the_memory_cap(self):
        self.run_window(0, 40)
        CU._cache.clear()
        with mock.patch.object(CU, "CACHE_CHUNKS", 2):
            self.run_window(0, 40)
            self.assertEqual(len(CU._cache), 2)

    def test_scanned_while_waiting_not_scanned_again(self):
        it = Item(self.src, duration=100)
        key = (self.src, CU._file_key(self.src), 0)

        def scan(*a, **kw):
            raise AssertionError("scanned again")
        real_acquire = CU._scan.acquire

        def acquire(*a, **kw):
            CU._cache[key] = [4.0]                # another ask finished it meanwhile
            return real_acquire(*a, **kw)
        with mock.patch.object(CU, "find_cuts", scan), mock.patch.object(CU._scan, "acquire", acquire):
            self.assertEqual(CU.window(it, 3, 8)[2], [4.0])
        self.assertTrue(CU._scan.acquire(blocking=False))     # released again
        CU._scan.release()

    def test_waits_its_turn_without_a_limit(self):
        import threading as th
        CU._scan.acquire()                                     # another scan running
        th.Timer(0.2, CU._scan.release).start()
        self.assertEqual(self.run_window(3, 8)[2], [5.0])      # waited, then scanned


class GPU(unittest.TestCase):
    def item(self):
        it = Item("/f.mkv")
        it.size, it.vcodec, it.hdr, it.matrix, it.hw_failed = (1920, 1080), ("hevc", "yuv420p"), False, "bt709", False
        return it

    def test_gpu_command_shrinks_at_most_8x_on_the_gpu(self):
        cmd = CU._scan_cmd(self.item(), 10.0, 20.0, (), hw=True)
        self.assertIn("-hwaccel", cmd)
        vf = cmd[cmd.index("-vf") + 1]
        self.assertTrue(vf.startswith("setpts=PTS+10.0000/TB,scale_vaapi=w=240:h=136"), vf)   # 1920/8
        self.assertIn("hwdownload", vf)
        self.assertIn("format=yuv420p,scale=160:-2,scdet=threshold=10", vf)
        it = self.item()
        it.size, it.hdr, it.transfer, it.dovi = (3840, 1600), True, "smpte2084", {"dv_profile": 7}
        it.vcodec = ("hevc", "yuv420p10le")
        cmd = CU._scan_cmd(it, 10.0, 20.0, (), hw=True)
        vf = cmd[cmd.index("-vf") + 1]
        self.assertIn("scale_vaapi=w=480:h=200:format=p010,hwdownload,format=p010le", vf)
        self.assertLess(cmd.index("-bsf:v"), cmd.index("-hwaccel"))

    def test_gpu_failure_retries_on_the_cpu_for_scans_only(self):
        it, cmds = self.item(), []

        def run(item, a, b, timeout, cmd, on_proc):
            cmds.append(("-hwaccel" in cmd, timeout))
            return None if "-hwaccel" in cmd else [12.0]
        with mock.patch.object(CU, "_gpu_why_not", return_value=""), mock.patch.object(CU, "_run_scan", run):
            self.assertEqual(CU.find_cuts(it, 10, 20), [12.0])
            self.assertEqual(CU.find_cuts(it, 20, 30), [12.0])
        self.assertEqual(cmds, [(True, CU.GPU_TIMEOUT), (False, 60), (False, 60)])   # second scan: straight to the CPU
        self.assertFalse(it.hw_failed)                     # previews and exports keep the GPU

    def test_killed_from_outside_no_cpu_retry(self):
        it, cmds = self.item(), []

        def run(item, a, b, timeout, cmd, on_proc):
            cmds.append(1)
            return "killed"
        with mock.patch.object(CU, "_gpu_why_not", return_value=""), mock.patch.object(CU, "_run_scan", run):
            self.assertIsNone(CU.find_cuts(it, 10, 20))
        self.assertEqual(cmds, [1])


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg missing")
class OnAFile(unittest.TestCase):
    def test_cut_on_the_apps_clock(self):
        # 48 kHz AAC starts the file 21 ms before the video: on the app's
        # clock (ffmpeg -ss), the cut (frame 240, 10.010 s into the video)
        # is at 10.031, and -ss there lands on it.
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        src = os.path.join(d, "c.mkv")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=green:s=160x90:r=24000/1001:d=10.01",
                        "-f", "lavfi", "-i", "color=c=yellow:s=160x90:r=24000/1001:d=3",
                        "-f", "lavfi", "-i", "sine=d=13:sample_rate=48000", "-filter_complex",
                        "[0][1]concat=n=2:v=1,noise=alls=8:allf=t[v]", "-map", "[v]", "-map", "2",
                        "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", src], check=True)
        cuts = CU.find_cuts(Item(src), 9.0, 11.0)
        self.assertEqual(len(cuts), 1)
        self.assertAlmostEqual(cuts[0], 10.031, delta=0.0015)

    def test_file_starting_late(self):
        # As in one black-and-white film: timestamps start at 2.8 s; the cut
        # at frame 240 is 10.01 s on the app's clock, not 12.81.
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        src = os.path.join(d, "late.mkv")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=green:s=160x90:r=24000/1001:d=10.01",
                        "-f", "lavfi", "-i", "color=c=yellow:s=160x90:r=24000/1001:d=3", "-filter_complex",
                        "[0][1]concat=n=2:v=1,noise=alls=8:allf=t", "-c:v", "libx264", "-preset", "ultrafast",
                        "-output_ts_offset", "2.8", src], check=True)
        cuts = CU.find_cuts(Item(src), 9.0, 11.0)
        self.assertEqual(len(cuts), 1)
        self.assertAlmostEqual(cuts[0], 10.010, delta=0.0015)
        self.assertAlmostEqual(CU.video_start(src), 0.0, delta=0.0015)


if __name__ == "__main__":
    unittest.main()
