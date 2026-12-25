"""Exports from awkward sources, on generated files: interlaced, a first
timestamp that isn't 0, MPEG-TS keyframe seeks, mixed frame rates, a
doubled first frame, vertical video's size and ffmpeg messages that aren't
UTF-8. Run: python3 tools/run_tests.py test_export_sources (about a minute)."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

import clipper as c
import cuts as CU
import gif as G
import settings as S

HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def ff(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


def probe(path, entries, sel="v"):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", sel, "-count_frames", "-show_entries", entries,
                        "-of", "json", path], capture_output=True, text=True)
    return (json.loads(r.stdout).get("streams") or [{}])[0]


def lumas(path):
    out = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-vf",
                          "signalstats,metadata=print:key=lavfi.signalstats.YAVG:file=-", "-an", "-f", "null", "-"],
                         capture_output=True, text=True).stdout
    return [round(float(ln.split("=")[1])) for ln in out.splitlines() if "YAVG" in ln]


def marker(n):
    return (n * 3) % 250       # the generated files' luma for frame n


def item_for(src):
    fps, transfer, dovi, size, vcodec, matrix, sar = c.video_info(src)
    info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", src],
                                     capture_output=True, text=True).stdout)
    streams = [{"type": "1"}] + [{"type": "2", "index": s["index"], "id": 100 + s["index"], "selected": 1,
                                  "audio_language_code": "eng"}
                                 for s in info["streams"] if s["codec_type"] == "audio"]
    return c.Item(row_id=None, rating_key="1", sd={}, md={"title": "T"}, kind="movie", show="T", year="2020",
                  top="Movies", ep="", tag_title="T (2020)", duration=int(float(info["format"]["duration"])),
                  version={}, part={"streams": streams}, src=src, dyn="SDR", fps=fps, transfer=transfer, dovi=dovi,
                  size=size, hdr=False, tm_desc="none", vcodec=vcodec, matrix=matrix, sar=sar, **c.source_info(src))


@unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
class Sources(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp(prefix="srcs-")
        cls.db = mock.patch.object(S, "DB_PATH", os.path.join(cls.d, "s.db"))
        cls.db.start()
        d = cls.d
        marked = "geq=lum='mod(N*3\\,250)':cb=128:cr=128"
        ff("-f", "lavfi", "-i", f"color=c=gray:s=640x360:r=24000/1001:d=40,{marked}", "-f", "lavfi", "-i", "sine=d=40",
           "-c:v", "libx264", "-g", "48", "-crf", "10", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", f"{d}/cfr.mkv")
        ff("-f", "lavfi", "-i", f"color=c=gray:s=640x360:r=24:d=30,{marked}", "-f", "lavfi", "-i", "sine=d=30",
           "-c:v", "libx264", "-g", "48", "-keyint_min", "48", "-sc_threshold", "0", "-crf", "10", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-f", "mpegts", f"{d}/g.ts")
        ff("-f", "lavfi", "-i", "color=c=purple:s=320x180:r=24:d=10", "-f", "lavfi", "-i", "color=c=orange:s=320x180:r=24:d=10",
           "-f", "lavfi", "-i", "color=c=teal:s=320x180:r=24:d=10", "-f", "lavfi", "-i", "sine=d=30",
           "-filter_complex", "[0][1][2]concat=n=3:v=1:a=0,noise=alls=10:allf=t[v]", "-map", "[v]", "-map", "3",
           "-c:v", "libx264", "-g", "48", "-keyint_min", "48", "-sc_threshold", "0", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-f", "mpegts", f"{d}/cuts.ts")
        ff("-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=60000/1001:d=8", "-f", "lavfi", "-i", "sine=d=8",
           "-vf", "tinterlace=mode=interleave_top,setfield=tff", "-c:v", "libx264", "-flags", "+ildct+ilme",
           "-x264opts", "tff=1", "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", f"{d}/int.mkv")
        # Interlaced picture, the container says so, but no frame is marked
        # (an anime ending: 0 of 182 marked).
        ff("-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=60000/1001:d=8", "-f", "lavfi", "-i", "sine=d=8",
           "-vf", "tinterlace=mode=interleave_top,setfield=prog", "-c:v", "libx264", "-crf", "18",
           "-pix_fmt", "yuv420p", "-field_order", "tt", "-c:a", "aac", "-shortest", f"{d}/intx.mkv")
        with open(f"{d}/line.srt", "w") as f:
            f.write("1\n00:00:10,000 --> 00:00:12,000\nHELLO THERE BIG LINE\n\n")
        ff("-f", "lavfi", "-i", "color=c=black:s=640x360:r=25:d=30", "-f", "lavfi", "-i", "sine=d=30", "-i", f"{d}/line.srt",
           "-map", "0", "-map", "1", "-map", "2", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-c:s", "srt",
           "-t", "30", f"{d}/zero.mkv")
        ff("-i", f"{d}/zero.mkv", "-map", "0", "-c", "copy", "-output_ts_offset", "30", f"{d}/off.mkv")
        for name, rate in (("a", "24000/1001"), ("b", "60000/1001")):
            ff("-f", "lavfi", "-i", f"testsrc2=s=640x360:r={rate}:d=10", "-f", "lavfi", "-i", "sine=d=10",
               "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", f"{d}/{name}.mkv")
        with open(f"{d}/l.txt", "w") as f:
            f.write(f"file {d}/a.mkv\nfile {d}/b.mkv\n")
        ff("-f", "concat", "-safe", "0", "-i", f"{d}/l.txt", "-c", "copy", f"{d}/vfr.mkv")
        ff("-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=4", "-f", "lavfi", "-i", "sine=d=4", "-c:v", "libx264",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", f"{d}/flat.mp4")
        ff("-display_rotation:v", "90", "-i", f"{d}/flat.mp4", "-c", "copy", f"{d}/turned.mp4")   # a phone's portrait clip
        shutil.copy(f"{d}/g.ts", f"{d}/ts_named.mpg")
        # An MPEG program stream (.mpg) with 8 s keyframe gaps and a start
        # time, like a TV show's DVR recordings.
        ff("-f", "lavfi", "-i", "testsrc=size=352x240:rate=30000/1001", "-f", "lavfi", "-i", "sine=r=44100", "-t", "60",
           "-c:v", "mpeg1video", "-g", "240", "-bf", "2", "-b:v", "1500k", "-c:a", "mp2", "-b:a", "192k",
           "-output_ts_offset", "0.7267", "-f", "mpeg", f"{d}/ps.mpg")
        ff("-f", "lavfi", "-i", "testsrc2=s=720x1280:r=30:d=6", "-f", "lavfi", "-i", "sine=d=6", "-c:v", "libx264",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", f"{d}/vert.mp4")
        # A title tag that isn't UTF-8 (Latin-1 "Café"), as one film had:
        # ffmpeg prints it in its messages.
        subprocess.run([b"ffmpeg", b"-v", b"error", b"-y", b"-i", f"{d}/cfr.mkv".encode(), b"-t", b"12", b"-c", b"copy",
                        b"-metadata", b"title=Caf\xe9 Ol\xe9", f"{d}/tag.mkv".encode()], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.db.stop()
        shutil.rmtree(cls.d, ignore_errors=True)

    def export(self, it, a, b, name, **kw):
        p = c.plan(it, a, b, dest="share", height=kw.pop("height", 480), saved=datetime.now(timezone.utc),
                   **{"subs": False, **kw})
        p.target, p.staging = os.path.join(self.d, name), os.path.join(self.d, "staging")
        return c.encode(p)[0]

    def test_ts_broken_sound_frame_retries_earlier(self):
        # A TS read landing inside an AAC frame (a TV episode at
        # 1.5 s): the sound fails to start. Once more, reading TS_REREAD earlier.
        it = item_for(f"{self.d}/g.ts")
        real, calls = c.build_cmd, []

        def build(p, *a, **kw):
            cmd, sub = real(p, *a, **kw)
            calls.append((getattr(p, "ts_read_early", 0.0), float(cmd[cmd.index("-ss") + 1])))
            if len(calls) == 1:
                return ["sh", "-c", "echo 'Rematrix is needed between 41 channels and stereo but there is not "
                        "enough information to do it' >&2; echo 'Could not open encoder before EOF' >&2; exit 234"], sub
            return cmd, sub
        with mock.patch.object(c, "build_cmd", side_effect=build), self.assertLogs("uvicorn.error", "WARNING") as logs:
            out = self.export(it, 5.0, 8.0, "rereads.mp4")
        self.assertEqual([x[0] for x in calls], [0.0, c.TS_REREAD])
        self.assertAlmostEqual(calls[1][1], calls[0][1] - c.TS_REREAD, places=2)
        self.assertIn("broken sound frame", "\n".join(logs.output))
        dur = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", out],
                                        capture_output=True, text=True).stdout)["format"]["duration"]
        self.assertAlmostEqual(float(dur), 3.0, delta=.15)

    def test_ts_other_failures_not_reread(self):
        it = item_for(f"{self.d}/g.ts")
        real, n = c.build_cmd, []

        def build(p, *a, **kw):
            n.append(1)
            return ["sh", "-c", "echo 'Invalid data found when processing input' >&2; exit 1"], real(p, *a, **kw)[1]
        with mock.patch.object(c, "build_cmd", side_effect=build), self.assertRaises(c.ClipError):
            self.export(it, 5.0, 8.0, "noreread.mp4")
        self.assertEqual(len(n), 1)

    def gif(self, it, a, b, name):
        p = c.plan(it, a, b, fmt="gif", dest="share", saved=datetime.now(timezone.utc))
        p.target, p.staging = os.path.join(self.d, name), os.path.join(self.d, "staging")
        return G.encode(p, c)[0]

    def test_source_info(self):
        self.assertEqual(c.source_info(f"{self.d}/cfr.mkv"),
                         {"interlaced": False, "start0": 0.0, "mpegts": False, "rotated": False})
        ts = c.source_info(f"{self.d}/g.ts")
        self.assertTrue(ts["mpegts"])
        self.assertGreater(ts["start0"], 1.0)
        self.assertTrue(c.source_info(f"{self.d}/int.mkv")["interlaced"])
        self.assertAlmostEqual(c.source_info(f"{self.d}/off.mkv")["start0"], 30.0, delta=0.01)

    def test_plain_export_no_doubled_first_frame(self):
        it = item_for(f"{self.d}/cfr.mkv")
        for start in (86.5 - 60, 12.345):
            v = lumas(self.export(it, start, start + 4, f"p{start}.mp4"))
            steps = [(y - x) % 250 for x, y in zip(v, v[1:])]
            self.assertEqual(set(steps), {3}, (start, v[:6]))

    def test_vertical_size_square(self):
        s = probe(self.export(item_for(f"{self.d}/vert.mp4"), 1, 4, "v.mp4", height=720),
                  "stream=width,height,sample_aspect_ratio")
        self.assertEqual((s["width"], s["height"]), (404, 720))
        self.assertIn(s.get("sample_aspect_ratio", "1:1"), ("1:1", "N/A"))

    def test_interlaced_deinterlaced(self):
        out = self.export(item_for(f"{self.d}/int.mkv"), 2, 5, "i.mp4", height=1080)
        r = subprocess.run(["ffmpeg", "-v", "info", "-i", out, "-vf", "idet", "-an", "-f", "null", "-"],
                           capture_output=True, text=True).stderr
        last = [ln for ln in r.splitlines() if "Multi frame detection" in ln][-1]
        self.assertIn("TFF:     0", last)
        self.assertEqual(int(probe(out, "stream=nb_read_frames")["nb_read_frames"]), 90)   # frame rate kept

    def test_interlaced_frames_not_marked_still_deinterlaced(self):
        out = self.export(item_for(f"{self.d}/intx.mkv"), 2, 5, "ix.mp4", height=1080)
        r = subprocess.run(["ffmpeg", "-v", "info", "-i", out, "-vf", "idet", "-an", "-f", "null", "-"],
                           capture_output=True, text=True).stderr
        last = [ln for ln in r.splitlines() if "Multi frame detection" in ln][-1]
        self.assertIn("TFF:     0", last)

    def test_offset_start_subtitles(self):
        st = [{"type": "1"}, {"type": "2", "index": 1, "id": 101, "audio_language_code": "eng", "selected": 1},
              {"type": "3", "index": 2, "id": 102, "subtitle_codec": "srt", "subtitle_language_code": "eng", "selected": 1}]
        for mode in ("range", "fallback"):
            it = item_for(f"{self.d}/off.mkv")
            it.part = {"streams": st}
            with mock.patch.object(c, "stored_sub_track", lambda p, w: None), \
                    mock.patch.object(c, "range_sub_track", c.range_sub_track if mode == "range" else lambda *a, **k: None):
                out = self.export(it, 9, 13, f"sub_{mode}.mp4", subs=True, sub_id=102)
            lit = subprocess.run(["ffmpeg", "-v", "error", "-i", out, "-vf",
                                  "signalstats,metadata=print:key=lavfi.signalstats.YMAX:file=-", "-an", "-f", "null", "-"],
                                 capture_output=True, text=True).stdout
            ymax = [float(ln.split("=")[1]) for ln in lit.splitlines() if "YMAX" in ln]
            self.assertTrue(any(y > 100 for y in ymax[30:70]), mode)     # the line is up 1-3 s in
            self.assertFalse(any(y > 100 for y in ymax[:20]), mode)

    def test_pgs_pre_roll_reads_the_files_clock(self):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "30.5,4000\n", "")
        with mock.patch.object(c.subprocess, "run", run):
            self.assertEqual(c.pgs_pre_roll("/x.m2ts", 0, 2.0, start0=30.0), 2)    # line began at 0.5 s
        self.assertIn("30%32.05", " ".join(calls[0]))

    def test_ts_export_starts_on_time(self):
        it = item_for(f"{self.d}/g.ts")
        out = self.export(it, 5.5, 8.0, "ts.mp4")
        v = lumas(out)
        self.assertIn(v[0], (marker(131), marker(132)))           # the frame on screen at 5.5, not 6.0's
        self.assertEqual(len(v), 60)
        a = probe(out, "stream=start_time", "a")
        self.assertLess(abs(float(a.get("start_time") or 0)), 0.05)

    def test_mpeg_ps_end_clip_whole(self):
        """A .mpg has no index either: near its end a plain seek lands late,
        and a 6 s clip comes out with 1.9 s of picture (DVR recordings: 5.74 s
        of it, or sound 0.17 s late). So it reads from the keyframe before."""
        self.assertTrue(c.source_info(f"{self.d}/ps.mpg")["mpegts"])
        out = self.export(item_for(f"{self.d}/ps.mpg"), 52.8, 58.8, "ps.mp4")
        v = probe(out, "stream=duration,start_time")
        a = probe(out, "stream=duration,start_time", "a")
        self.assertAlmostEqual(float(v["duration"]), 6.0, delta=0.1)
        self.assertAlmostEqual(float(a["duration"]), 6.0, delta=0.1)
        self.assertLess(abs(float(a.get("start_time") or 0) - float(v.get("start_time") or 0)), 0.06)

    def test_ts_gif_same_frames_as_mkv(self):
        ts = item_for(f"{self.d}/g.ts")
        self.assertEqual(len(lumas(self.gif(ts, 5.5, 8.0, "ts.gif"))), 30)
        self.assertGreater(len(lumas(self.gif(ts, 7.52, 9.0, "ts2.gif"))), 15)   # a seek that lands late gives no GIF at all

    def test_ts_cuts_found_at_the_right_time(self):
        it = item_for(f"{self.d}/cuts.ts")
        for a, b, want in ((9.8, 20.0, 10.0), (19.8, 29.0, 20.0), (15, 25, 20.0)):
            got = CU.find_cuts(it, a, b)
            self.assertEqual(len(got), 1, (a, b, got))
            self.assertAlmostEqual(got[0], want, delta=0.05)

    def test_mixed_rate_keeps_frames(self):
        it = item_for(f"{self.d}/vfr.mkv")
        self.assertEqual(c.clip_rate(it, 12, 15), "60000/1001")
        self.assertEqual(c.clip_rate(it, 3, 6), it.fps)
        self.assertEqual(int(probe(self.export(it, 12, 15, "vfr.mp4"), "stream=nb_read_frames")["nb_read_frames"]), 180)
        self.assertEqual(c.clip_rate(item_for(f"{self.d}/cfr.mkv"), 10, 20), item_for(f"{self.d}/cfr.mkv").fps)

    def test_non_utf8_tag(self):
        it = item_for(f"{self.d}/tag.mkv")
        self.assertTrue(os.path.getsize(self.gif(it, 2, 4, "tag.gif")) > 0)

    def still(self, it, t):
        import app
        tail = [app.PV._still_scale(it), "format=yuvj420p"]
        out = ["-frames:v", "1", "-c:v", "mjpeg", "-q:v", "3", "-f", "image2pipe", "pipe:1"]
        b = app.PV._still(it, t, None, tail, out, None, False, None)
        path = os.path.join(self.d, f"still{t}.jpg")
        with open(path, "wb") as f:
            f.write(b if isinstance(b, bytes) else b.body)
        return path

    def test_rotated_size(self):
        self.assertEqual(c.video_info(f"{self.d}/turned.mp4")[3], (360, 640))
        self.assertTrue(c.source_info(f"{self.d}/turned.mp4")["rotated"])
        s = probe(self.export(item_for(f"{self.d}/turned.mp4"), 0, 2, "t.mp4", height=480),
                  "stream=width,height,sample_aspect_ratio")
        self.assertEqual((s["width"], s["height"]), (270, 480))
        self.assertIn(s.get("sample_aspect_ratio", "1:1"), ("1:1", "N/A"))

    def test_own_clock_by_container(self):
        self.assertTrue(CU.own_clock(f"{self.d}/ts_named.mpg"))
        self.assertFalse(CU.own_clock(f"{self.d}/cfr.mkv"))

    def test_ts_still_on_time(self):
        # The still is full-range JPEG: back to video levels to read the marker.
        for name in ("g.ts", "ts_named.mpg"):
            it = item_for(f"{self.d}/{name}")
            for t, n in ((5.5, 132), (10.0, 240), (20.25, 486)):
                self.assertEqual(round(16 + lumas(self.still(it, t))[0] * 219 / 255), marker(n), (name, t))

    def test_interlaced_still_deinterlaced(self):
        from PIL import Image
        im = Image.open(self.still(item_for(f"{self.d}/int.mkv"), 3.0)).convert("L")
        w, h = im.size
        px = im.load()
        near = sum(abs(px[x, y] - px[x, y + 1]) for x in range(0, w, 4) for y in range(0, h - 2, 2))
        far = sum(abs(px[x, y] - px[x, y + 2]) for x in range(0, w, 4) for y in range(0, h - 2, 2))
        self.assertLess(near, far * 1.2)          # combed: neighbouring rows differ far more

    def test_gif_over_budget_retry(self):
        it = item_for(f"{self.d}/cuts.ts")
        with mock.patch.object(G, "GIF_BUDGET", 10 ** 9):
            plain = os.path.getsize(self.gif(it, 1, 9, "plain.gif"))
        with mock.patch.object(G, "GIF_BUDGET", plain // 3):
            retried = os.path.getsize(self.gif(it, 1, 9, "retried.gif"))
        self.assertLess(retried, plain * 0.9)
        self.assertEqual(G.out_size((1920, 1080), seconds=10, shrink=0.01)[0], G.RETRY_MIN_WIDTH)
        self.assertLess(G.out_size((1920, 1080), seconds=10, shrink=0.8)[0], G.out_size((1920, 1080), seconds=10)[0])


class Pure(unittest.TestCase):
    def test_scale_exact_when_size_known(self):
        self.assertEqual(c.scale_filter(720, (720, 1280)), "scale=404:720,setsar=1")
        self.assertEqual(c.scale_filter(720, (1920, 1080)), "scale=1280:720,setsar=1")
        self.assertIn("force_original_aspect_ratio", c.scale_filter(720))

    def test_ts_scan_version(self):
        self.assertNotEqual(CU._version("/m/a.ts"), CU._version("/m/a.mkv"))
        self.assertEqual(CU._version("/m/a.mkv"), CU.SCAN_VERSION)
        self.assertEqual(CU.read_args("/m/a.M2TS"), ["-copyts"])
        self.assertEqual(CU.read_args("/m/a.mkv"), [])


if __name__ == "__main__":
    unittest.main()
