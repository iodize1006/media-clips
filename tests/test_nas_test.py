"""The NAS-sized test (tools/nas_test.py): reading the container's memory,
picking files from a copy of the index, the report. Run: python3 tools/run_tests.py test_nas_test

NAS_E2E=1 also runs it end to end on generated files (a few minutes):
real reads, OCR, exports and page requests, Whisper and the media server
faked (tests/nas_fake.py). With NAS_CGROUP set to a cgroup v1 memory
folder this process may write to (root), the run goes into it with a
small limit and one job made to hold too much memory: the out-of-memory
path, the driver surviving it, and a stop and carry-on.
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import index_db as IX          # noqa: E402
import nas_test as N           # noqa: E402


def write(d, name, text):
    with open(os.path.join(d, name), "w") as f:
        f.write(text)


class CgroupFiles(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)

    def test_v2(self):
        write(self.d, "memory.current", "1500000000\n")
        write(self.d, "memory.stat", "anon 900000000\nfile 400000000\nshmem 100000000\n")
        write(self.d, "memory.events", "low 0\nhigh 0\nmax 3\noom 1\noom_kill 1\n")
        write(self.d, "memory.peak", "1900000000\n")
        write(self.d, "memory.max", "2147483648\n")
        write(self.d, "memory.swap.max", "0\n")
        cg = N.Cgroup(self.d)
        self.assertTrue(cg.ok and cg.v2)
        self.assertEqual(cg.sample(), {"current": 1500000000, "anon": 900000000, "shmem": 100000000,
                                       "file": 400000000})
        self.assertEqual(cg.peak(), 1900000000)
        self.assertEqual(cg.oom_kills(), 1)
        self.assertEqual(cg.limits(), {"memory": 2147483648, "swap": 0})

    def test_v2_without_peak_or_limit(self):
        write(self.d, "memory.current", "10\n")
        write(self.d, "memory.max", "max\n")
        cg = N.Cgroup(self.d)
        self.assertIsNone(cg.peak())
        self.assertEqual(cg.limits()["memory"], None)

    def test_v1_uses_the_totals(self):
        write(self.d, "memory.usage_in_bytes", "800\n")
        write(self.d, "memory.stat", "cache 5\nrss 1\nshmem 2\ntotal_cache 50\ntotal_rss 10\ntotal_shmem 20\n")
        write(self.d, "memory.oom_control", "oom_kill_disable 0\nunder_oom 0\noom_kill 4\n")
        write(self.d, "memory.max_usage_in_bytes", "900\n")
        write(self.d, "memory.limit_in_bytes", str(2 << 30))
        write(self.d, "memory.memsw.limit_in_bytes", str(2 << 30))
        cg = N.Cgroup(self.d)
        self.assertTrue(cg.ok and not cg.v2)
        self.assertEqual(cg.sample(), {"current": 800, "anon": 10, "shmem": 20, "file": 50})
        self.assertEqual((cg.peak(), cg.oom_kills()), (900, 4))
        self.assertEqual(cg.limits(), {"memory": 2 << 30, "swap": 0})

    def test_nothing_there(self):
        self.assertFalse(N.Cgroup(self.d).ok)


def index():
    con = IX.open_index(":memory:")
    con.row_factory = sqlite3.Row
    return con


def add_file(con, path, kind="episode", rk="1", show=None, show_title=None, title="t", size=10**9,
             sources=("text",), ocr=None, scripts=None, state="indexed"):
    con.execute("INSERT INTO files (path, language, mtime_ns, rating_key, state, ingest_version, bytes, done_at,"
                " ocr_seconds, kind, show_key, show_title, title) VALUES (?, 'eng', 1, ?, ?, 1, ?, 0, ?, ?, ?, ?, ?)",
                (path, rk, state, size, ocr, kind, show, show_title, title))
    for i, src in enumerate(sources):
        cur = con.execute("INSERT INTO media (rating_key, kind, show_key, title, path, mtime_ns, stream_id, language,"
                          " source, indexed_at, script) VALUES (?, ?, ?, ?, ?, 1, ?, 'eng', ?, 0, ?)",
                          (rk, kind, show, title, path, str(i + 3), src, (scripts or [None] * 9)[i]))
        IX.insert_lines(con, cur.lastrowid, [(1000, 2000, "Meet me at the lighthouse tonight")])


class Picks(unittest.TestCase):
    def test_text_takes_the_show_nearest_the_median_size_and_spreads_episodes(self):
        con = index()
        for i in range(12):
            add_file(con, f"/m/big/e{i:02d}.mkv", show="B", show_title="Bulky", title=f"S01E{i:02d}", size=4 * 10**9)
        for i in range(20):
            add_file(con, f"/m/mid/e{i:02d}.mkv", show="M", show_title="Mid", title=f"S01E{i:02d}", size=10**9)
        for i in range(10):
            add_file(con, f"/m/small/e{i:02d}.mkv", show="S", show_title="Small", title=f"S01E{i:02d}")
        for i in range(6):           # read by OCR: never the text pick
            add_file(con, f"/m/ocr/e{i}.mkv", show="O", show_title="Ocr", title=f"S01E{i}", sources=("ocr",))
        sizes = lambda path: 4 * 10**9 if "/big/" in path else 9 * 10**8 if "/small/" in path else 10**9
        p = N.pick_text(con, lambda path: True, size=sizes)
        self.assertEqual(p["show"], "Mid")
        self.assertEqual(len(p["files"]), N.TEXT_EPISODES)
        self.assertEqual(p["files"][0]["title"], "S01E00")
        self.assertNotEqual(p["files"][1]["title"], "S01E01")      # spread, not the first eight
        self.assertIn("median", p["why"])

    def test_text_skips_missing_files_and_honours_only(self):
        con = index()
        for i in range(8):
            add_file(con, f"/m/a/e{i}.mkv", show="A", show_title="Alpha", title=f"S01E{i}")
        one = lambda path: 10**9
        self.assertIsNone(N.pick_text(con, lambda path: False, size=one))
        self.assertIsNone(N.pick_text(con, lambda path: True, only="beta", size=one))
        self.assertEqual(N.pick_text(con, lambda path: True, only="ALPHA", size=one)["show"], "Alpha")

    def test_ocr_takes_the_biggest_that_fits_the_budget(self):
        con = index()
        add_file(con, "/m/huge.mkv", kind="movie", rk="1", title="Huge", sources=("ocr",), ocr=1200)
        add_file(con, "/m/fits.mkv", kind="movie", rk="2", title="Fits", sources=("ocr",), ocr=350)
        add_file(con, "/m/small.mkv", kind="movie", rk="3", title="Small", sources=("ocr",), ocr=100)
        add_file(con, "/m/text.mkv", kind="movie", rk="4", title="Text", ocr=900)    # text dialogue: not OCR'd
        pgs = lambda path: {"pgs": True, "vobsub": False}
        p = N.pick_ocr_pgs(con, lambda path: True, 20 * 60, probe=pgs)
        self.assertEqual(p["title"], "Fits")                      # 350 s × 3 fits 20 min; 1200 × 3 doesn't
        nothing_fits = N.pick_ocr_pgs(con, lambda path: True, 60, probe=pgs)
        self.assertEqual(nothing_fits["title"], "Small")          # then the smallest
        vob_only = lambda path: {"pgs": False, "vobsub": path.endswith("small.mkv")}
        self.assertIsNone(N.pick_ocr_pgs(con, lambda path: True, 20 * 60, probe=vob_only))
        v = N.pick_ocr_vobsub(con, lambda path: True, probe=vob_only)
        self.assertEqual(v["title"], "Small")

    def test_listen_takes_one_paired_and_one_translation(self):
        con = index()
        for i, (path, verdict) in enumerate([("/m/a.mkv", "paired"), ("/m/b.mkv", "paired"),
                                             ("/m/c.mkv", "translation"), ("/m/d.mkv", "skipped")]):
            add_file(con, path, kind="movie", rk=str(i), title=path[3], scripts=["dub"])
            con.execute("INSERT INTO match_runs (scope, layout, verdict, version, path, run_at) VALUES (?, 'l', ?,"
                        " 'v', ?, ?)", (f"s{i}", verdict, path, i))
        p = N.pick_listen(con, lambda path: True)
        self.assertEqual([f["verdict"] for f in p["files"]], ["translation", "paired"])
        self.assertEqual(p["files"][1]["path"], "/m/b.mkv")      # the newest paired one

    def test_export_wants_1080p_sdr_with_a_text_track(self):
        con = index()
        add_file(con, "/m/hdr.mkv", kind="movie", rk="1", title="HDR")
        add_file(con, "/m/720.mkv", kind="movie", rk="2", title="Small")
        add_file(con, "/m/ocr.mkv", kind="movie", rk="3", title="Ocr", sources=("ocr",))
        add_file(con, "/m/good.mkv", kind="movie", rk="4", title="Good")
        shapes = {"/m/hdr.mkv": (1080, "smpte2084"), "/m/720.mkv": (720, "bt709"),
                  "/m/ocr.mkv": (1080, "bt709"), "/m/good.mkv": (1080, "bt709")}

        def probe(path):
            h, trc = shapes[path]
            return {"streams": [{"codec_type": "video", "codec_name": "h264", "height": h, "color_transfer": trc}],
                    "format": {"duration": "5400"}}
        p = N.pick_export(con, lambda path: True, probe=probe)
        self.assertEqual((p["title"], p["sub_id"]), ("Good", "3"))

    def test_search_phrases_come_from_real_lines(self):
        con = index()
        add_file(con, "/m/a.mkv")
        qs = N.search_phrases(con)
        self.assertTrue(qs)
        self.assertTrue(all(q in "meet me at the lighthouse tonight" for q in qs))


class Sizes(unittest.TestCase):
    def test_docker_stats_figures(self):
        self.assertEqual(N.parse_size("812.5MiB / 7.6GiB"), int(812.5 * 1024 ** 2))
        self.assertEqual(N.parse_size("1.2GiB / 8GiB"), int(1.2 * 1024 ** 3))
        self.assertIsNone(N.parse_size(""))
        self.assertIsNone(N.parse_size(None))


class Report(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)
        self.paths = N.Paths(self.d)
        con = sqlite3.connect(self.paths.live)
        con.executescript("CREATE TABLE files (state TEXT); INSERT INTO files VALUES ('indexed'), ('indexed');")
        con.close()
        json.dump({"started": 0, "cpus": 2.0, "limits": {"memory": 2 << 30, "swap": 0}, "tmp": 512 << 20,
                   "cpu": "Test CPU", "ocr_threads": "1", "whisper_threads": "1", "raw_bytes": 10 << 20},
                  open(self.paths.setup, "w"))
        json.dump({"text": {"show": "Mid", "files": [{"title": "S01E01"}], "why": "w"}, "export": None,
                   "phrases": ["meet me at"]}, open(self.paths.picks, "w"))

    def row(self, job, **kw):
        r = {"job": job, "secs": 60, "rc": 0, "oom_kills": 0,
             "peak": {"current": 1, "anon": 1, "shmem": 50 << 20, "anon_shmem": 700 << 20}, "cgroup_peak": None}
        r.update(kw)
        N.append(self.paths, r)

    def test_problems_come_first(self):
        self.row("text", files=[{"title": "S01E01", "secs": 30, "bytes": 10**9, "read_seconds": 10, "lines": 300}])
        self.row("ocr-pgs", rc=-9, oom_kills=1, killed="memory", error="exited with code -9: ")
        with open(self.paths.probes, "w") as f:
            f.write(json.dumps({"phase": "ocr-pgs", "kind": "preview", "secs": 4.5, "error": None}) + "\n")
            f.write(json.dumps({"phase": "idle", "kind": "preview", "secs": 1.0, "error": None}) + "\n")
        text = N.render_report(self.paths)
        probs = text.index("## Problems")
        self.assertLess(probs, text.index("## What it picked"))
        self.assertIn("ocr-pgs: killed for memory", text)
        self.assertIn("preview under ocr-pgs: 1 of 1 took over 3 s", text)
        self.assertIn("2.00 GB with no swap is not enough: OCR (PGS) ran out", text)
        self.assertIn("Not finished:", text)
        self.assertIn("8.3 h per 1,000 episodes", text)

    def test_the_web_servers_memory_counts_toward_the_recommendation(self):
        setup = json.load(open(self.paths.setup))
        setup["live_mem"] = "1.5GiB / 8GiB"
        json.dump(setup, open(self.paths.setup, "w"))
        for name, *_ in N.JOBS:
            self.row(name, files=[{"title": "x", "secs": 10}], error=None)
        text = N.render_report(self.paths)
        self.assertIn("plus the live container's 1.50 GB", text)
        self.assertIn("3.00 GB recommended", text)        # (0.68 + 1.5) × 1.25 = 2.7 → 3 GB

    def test_a_run_with_gaps_says_so(self):
        self.row("text", files=[{"title": "x", "secs": 10}], error=None)
        N.append(self.paths, {"job": "listen", "skipped": True, "error": "no Whisper model"})
        self.row("export-plain", files=[], error="no output file")
        text = N.render_report(self.paths)
        self.assertIn("was enough for text reads (", text)
        self.assertIn("Failed (fix or explain before writing Requirements):** exports.", text)
        self.assertIn("Not tested in this run:** OCR (PGS), OCR (VobSub), listening, burn-in, GIFs.", text)

    def test_a_clean_run(self):
        for name, *_ in N.JOBS:
            files = [{"title": "x", "secs": 10, "ocr_seconds": 600, "duration": 7200, "speed": 2.0, "out_mb": 5}]
            self.row(name, files=files, error=None)
        text = N.render_report(self.paths)
        self.assertIn("- None: nothing was killed", text)
        self.assertIn("2.00 GB recommended", text)       # never under the tested limit
        self.assertIn("peak 700 MB in text reads", text) # the jobs, not the idle page requests
        self.assertIn("2.00 GB with no swap was enough for text reads, OCR (PGS)", text)
        self.assertNotIn("Not tested in this run", text)
        self.assertIn("wasn't measured", text)        # no page timings under load in this run
        self.assertNotIn("Not finished", text)
        self.assertIn("5.0 min per hour of video", text)
        self.assertIn("MB per 1,000 indexed files", text)


# ---------- end to end (NAS_E2E=1) ----------

def ff(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


def srt(path, dur, step=4, words=("Meet me at the lighthouse.", "Nobody has been out there since the storm.",
                                  "The keeper's log stops that night.", "Then who keeps lighting it?")):
    with open(path, "w") as f:
        for i in range((dur - 4) // step):
            t = 2 + i * step
            ts = lambda x: f"{x // 3600:02d}:{x % 3600 // 60:02d}:{x % 60:02d}"
            f.write(f"{i + 1}\n{ts(t)},000 --> {ts(t + 2)},500\n{words[i % len(words)]}\n\n")


def build_library(d):
    """Episodes with text subtitles, a dub-style episode, a PGS-only and a
    VobSub-only movie, and an 11-minute 1080p movie: {rk: entry}."""
    media = os.path.join(d, "media")
    os.makedirs(media)
    m, rk = {}, 100
    s = os.path.join(d, "lines.srt")
    srt(s, 150, step=3)
    for i in range(1, 7):
        p = os.path.join(media, f"Harbor S01E{i:02d}.mkv")
        ff("-f", "lavfi", "-i", "testsrc=s=320x240:r=10:d=150", "-f", "lavfi", "-i", "sine=f=300:d=150", "-i", s,
           "-map", "0", "-map", "1", "-map", "2", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
           "-c:s", "srt", "-metadata:s:a:0", "language=eng", "-metadata:s:s:0", "language=eng", p)
        rk += 1
        m[str(rk)] = {"path": p, "kind": "episode", "title": f"S01E{i:02d}", "show": "Harbor", "episode": i}
    p = os.path.join(media, "Dubbed S01E01.mkv")
    ff("-f", "lavfi", "-i", "testsrc=s=320x240:r=10:d=150", "-f", "lavfi", "-i", "sine=f=200:d=150",
       "-f", "lavfi", "-i", "sine=f=400:d=150", "-i", s, "-map", "0", "-map", "1", "-map", "2", "-map", "3",
       "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-c:s", "srt", "-metadata:s:a:0", "language=jpn",
       "-metadata:s:a:1", "language=eng", "-metadata:s:s:0", "language=eng", p)
    m["200"] = {"path": p, "kind": "episode", "title": "S01E01", "show": "Dubbed", "episode": 1}
    long_srt = os.path.join(d, "long.srt")
    srt(long_srt, 90, step=3)
    for name, maker, rkey in (("Pictures", "pgs_make.py", "300"), ("Disc", "vobsub_make.py", "301")):
        tmp = os.path.join(d, f"{name}-raw.mkv")
        subprocess.run([sys.executable, os.path.join(ROOT, "tools", maker), "--mkv", long_srt, tmp], check=True,
                       capture_output=True)
        p = os.path.join(media, f"{name} (2020).mkv")
        ff("-i", tmp, "-f", "lavfi", "-i", "sine=f=300:d=90", "-map", "0:v", "-map", "1:a", "-map", "0:s:0",
           "-c", "copy", "-c:a", "aac", "-shortest", "-metadata:s:a:0", "language=eng",
           "-metadata:s:s:0", "language=eng", p)
        m[rkey] = {"path": p, "kind": "movie", "title": f"{name} (2020)"}
    big_srt = os.path.join(d, "big.srt")
    srt(big_srt, 620)
    p = os.path.join(media, "Wide (2020).mkv")
    ff("-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=5:d=620", "-f", "lavfi", "-i", "sine=f=250:d=620", "-i", big_srt,
       "-map", "0", "-map", "1", "-map", "2", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "35", "-c:a", "aac",
       "-c:s", "srt", "-metadata:s:a:0", "language=eng", "-metadata:s:s:0", "language=eng", p)
    m["400"] = {"path": p, "kind": "movie", "title": "Wide (2020)"}
    return m


BUILD_INDEX = r"""
import json, os, sys, time
sys.path.insert(0, os.environ["NAS_APP"])
import importlib.util
spec = importlib.util.spec_from_file_location("nas_fake", os.environ["NAS_TEST_PATCH"])
F = importlib.util.module_from_spec(spec); spec.loader.exec_module(F)
import index_db as IX, indexer as X
con = IX.open_index()
for rk, e in F.MAP.items():
    item = F.index_item(rk)
    res = X.ingest_item(item, "eng", ocr=True)
    X.write_index(con, item, res)
    show = e.get("show")
    con.execute("UPDATE files SET kind = ?, show_key = ?, show_title = ?, title = ?, bytes = COALESCE(bytes, ?)"
                " WHERE path = ?", (e["kind"], show and "k" + show, show, e["title"], os.path.getsize(e["path"]),
                                    e["path"]))
dub = F.MAP["200"]["path"]
con.execute("UPDATE media SET script = 'translation' WHERE path = ?", (dub,))
con.execute("INSERT INTO match_runs (scope, layout, verdict, version, path, run_at) VALUES ('kDubbed', 'l',"
            " 'paired', 'v', ?, ?)", (dub, time.time()))
con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
con.close()
"""


@unittest.skipUnless(os.environ.get("NAS_E2E") == "1", "end to end: NAS_E2E=1 (a few minutes)")
class EndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp(prefix="nas-e2e-")
        cls.map = build_library(cls.d)
        cls.map_path = os.path.join(cls.d, "map.json")
        json.dump(cls.map, open(cls.map_path, "w"))
        cls.live = os.path.join(cls.d, "live")
        os.makedirs(cls.live)
        models = os.path.join(cls.d, "models")
        snap = os.path.join(models, "models--Systran--faster-whisper-small.en", "snapshots",
                            "d1d751a5f8271d482d14ca55d9e2deeebbae577f")
        os.makedirs(snap)
        open(os.path.join(snap, "model.bin"), "w").close()
        cls.env = dict(os.environ, NAS_APP=ROOT, NAS_TEST_PATCH=os.path.join(HERE, "nas_fake.py"),
                       NAS_FAKE_MAP=cls.map_path, MEDIA_ROOTS=os.path.join(cls.d, "media"),
                       WHISPER_MODELS=models, INDEX_OCR_THREADS="1", WHISPER_THREADS="1",
                       INDEX_DB=os.path.join(cls.live, "dialogue-index.db"),
                       DIALOGUE_RAW_DIR=os.path.join(cls.live, "raw"), SETTINGS_DB=os.path.join(cls.live, "s.db"))
        subprocess.run([sys.executable, "-c", BUILD_INDEX], env=cls.env, check=True, cwd=ROOT)

    @classmethod
    def tearDownClass(cls):
        if not os.environ.get("NAS_KEEP"):
            shutil.rmtree(cls.d, ignore_errors=True)

    def run_driver(self, scratch, *args, cgroup=None, hog=None, stop_after=None):
        os.makedirs(scratch, exist_ok=True)
        if not os.path.exists(os.path.join(scratch, "live-index.db")):
            shutil.copy(os.path.join(self.live, "dialogue-index.db"), os.path.join(scratch, "live-index.db"))
        env = {k: v for k, v in self.env.items() if k not in ("INDEX_DB", "DIALOGUE_RAW_DIR", "SETTINGS_DB")}
        if hog:
            env.update(NAS_TEST_HOG=hog, NAS_TEST_HOG_MB="700")
        if stop_after:
            env["NAS_TEST_STOP_AFTER"] = stop_after
        cmd = [sys.executable, os.path.join(ROOT, "tools", "nas_test.py"), "--scratch", scratch, *args]
        if cgroup:
            env["NAS_CGROUP"] = cgroup
            cmd = ["sh", "-c", f'echo $$ > {cgroup}/cgroup.procs && exec "$@"', "sh", *cmd]
        p = subprocess.Popen(cmd, env=env, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        out = p.communicate(timeout=1800)[0]
        self.assertEqual(p.returncode, 0, out)
        return out

    def test_whole_run(self):
        scratch = os.path.join(self.d, "scratch")
        cg = os.environ.get("NAS_CGROUP")
        if cg:
            for name in ("memory.limit_in_bytes", "memory.memsw.limit_in_bytes"):    # no swap either
                if os.path.exists(os.path.join(cg, name)):
                    with open(os.path.join(cg, name), "w") as f:
                        f.write(str(600 << 20))
        out = self.run_driver(scratch, "--ocr-minutes", "5", cgroup=cg, hog="ocr-vobsub" if cg else None,
                              stop_after="ocr-pgs")
        self.assertIn("stopped (STOP)", out)
        done = N.load_results(N.Paths(scratch))
        self.assertIn("ocr-pgs", done)
        self.assertNotIn("listen", done)
        out = self.run_driver(scratch, "--ocr-minutes", "5", cgroup=cg, hog="ocr-vobsub" if cg else None)
        done = N.load_results(N.Paths(scratch))
        self.assertEqual(set(done), {n for n, *_ in N.JOBS}, out)
        report = open(os.path.join(scratch, "report.md")).read()
        print("\n" + report)
        picks = json.load(open(os.path.join(scratch, "picks.json")))
        self.assertEqual(picks["text"]["show"], "Harbor")
        self.assertEqual(picks["ocr-pgs"]["title"], "Pictures (2020)")
        self.assertEqual(picks["ocr-vobsub"]["title"], "Disc (2020)")
        self.assertEqual(picks["export"]["title"], "Wide (2020)")
        for name in ("text", "ocr-pgs", "listen", "export-plain", "export-burn", "gif"):
            self.assertFalse(done[name].get("error"), (name, done[name]))
        self.assertTrue(done["ocr-pgs"]["files"][0]["ocr_seconds"])
        self.assertGreater(done["ocr-pgs"]["files"][0]["lines"], 5)
        if cg:
            self.assertEqual(done["ocr-vobsub"].get("killed"), "memory", done["ocr-vobsub"])
            self.assertIn("ocr-vobsub: killed for memory", report)
        else:
            self.assertFalse(done["ocr-vobsub"].get("error"), done["ocr-vobsub"])
        probes = N.read_probes(N.Paths(scratch))
        self.assertTrue(any(r["phase"] == "idle" and r["kind"] == "preview" and not r["error"] for r in probes))
        self.assertTrue(any(r["phase"] == "ocr-pgs" and r["kind"] == "search" and not r["error"] for r in probes))
        self.assertFalse([r for r in probes if r.get("error")])


if __name__ == "__main__":
    unittest.main()
