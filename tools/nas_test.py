"""NAS-sized test: on a small box (2 CPUs, 2 GB, no swap), does the
background work fail (killed for memory, a timeout) or only go slower, and
do the page's heavy requests stay quick meanwhile? The numbers become the
README's Requirements section.

Started by tools/nas_test.sh, which runs this in a throwaway container
from the live app's image, beside the live app (nothing stopped, nothing
to undo), with the NAS limits on the container itself, the media and the
Whisper model read-only, no /config, and a copy of the live dialogue index
in the scratch folder (/scratch). It:

  1. Picks the files from the copied index: a show read from text tracks,
     the biggest image-subtitle movie that fits the OCR budget (and a
     VobSub one if one is cheap), a title the live app has listened to,
     and a 1080p SDR movie for exports. picks.json, reused on a rerun.
  2. Runs each job with the app's own code, one at a time, each in its own
     process: text reads, OCR, listening, exports (30 s plain, 30 s with
     burn-in, a 2 s GIF). Reads go into a scratch index and raw-track
     folder, exports into /scratch/work; nothing under /config exists here.
  3. Measures each job: time, the container's memory (sampled 4 times a
     second, plus its own high-water mark), out-of-memory kills. While OCR
     and listening run, a second process times the page's heavy requests
     (dialogue searches on the copied full index, a 6 s preview render),
     first once with nothing else running for comparison.
  4. Writes report.md: problems first, then the picks, the jobs, the page
     requests, time per 1,000 files and draft Requirements lines.

Stop: touch /scratch/STOP (ends after the current job), or `docker stop`
(the current job is dropped). Run again: finished jobs are kept
(results.jsonl) and the rest run. --fresh starts over (new picks too).

Options (passed through by nas_test.sh): --only TEXT (picks restricted to
titles or paths containing TEXT), --ocr-minutes N (the OCR pick's budget
at these limits, default 20), --fresh, --pick-only, --report-only.
"""
import argparse
import json
import os
import random
import re
import shutil
import signal
import sqlite3
import statistics
import subprocess
import sys
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.environ.get("NAS_APP") or ("/app" if os.path.isfile("/app/clipper.py") else os.path.dirname(HERE))

WANT = "eng"
TEXT_EPISODES = 8
EXPORT_SECONDS = 30.0
GIF_SECONDS = 2.0
PREVIEW_SECONDS = 6.0
SLOW_REQUEST = 3.0          # a page request slower than this is flagged
OCR_SLOWDOWN = 3.0          # the live app's OCR used 3 threads; here 1 (picking budget only)
VOBSUB_MINUTES = 6
PROBE_GAP = 4.0             # seconds between rounds of page requests
IDLE_ROUNDS = 3
SAMPLE_EVERY = 0.25
# (job, what it does, time limit in seconds, page requests timed meanwhile)
JOBS = [("probe-idle", "page requests with nothing else running", 600, False),
        ("text", "text subtitle reads", 3600, False),
        ("ocr-pgs", "OCR of a PGS-only movie", None, True),
        ("ocr-vobsub", "OCR of a VobSub-only title", None, True),
        ("listen", "listening (Match subtitles to audio)", 3600, True),
        ("export-plain", f"{EXPORT_SECONDS:.0f} s export, 720p", 1200, False),
        ("export-burn", f"{EXPORT_SECONDS:.0f} s export, 720p, subtitles burnt in", 1200, False),
        ("gif", f"{GIF_SECONDS:.0f} s GIF", 900, False)]


def save_json(path, obj):
    """Written whole or not at all (a kill mid-write leaves the old file)."""
    tmp = f"{path}.part"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, path)


def app_version():
    try:
        return open(os.path.join(APP, "VERSION")).read().strip()
    except OSError:
        return "?"


def log(msg, path=None):
    line = f"{time.strftime('%H:%M:%S')} {msg}"
    print(line, flush=True)
    if path:
        with open(path, "a") as f:
            f.write(line + "\n")


# ---------- the scratch folder ----------

class Paths:
    def __init__(self, scratch):
        real = os.path.realpath(scratch)
        if real == "/config" or real.startswith("/config/"):
            sys.exit(f"refusing to use {real}: the NAS test never writes under /config")
        self.root = real
        self.work = os.path.join(real, "work")
        self.jobs = os.path.join(self.work, "jobs")
        self.live = os.path.join(real, "live-index.db")
        self.picks = os.path.join(real, "picks.json")
        self.results = os.path.join(real, "results.jsonl")
        self.probes = os.path.join(real, "probes.jsonl")
        self.run_log = os.path.join(real, "run.log")
        self.report = os.path.join(real, "report.md")
        self.stop = os.path.join(real, "STOP")
        self.setup = os.path.join(real, "setup.json")

    def env(self):
        """Every database, cache and temp folder the app's code uses, in the
        scratch folder; set before the app's modules are imported."""
        os.makedirs(os.path.join(self.work, "raw"), exist_ok=True)
        os.makedirs(os.path.join(self.work, "hf"), exist_ok=True)
        os.makedirs(os.path.join(self.work, "sqlite-tmp"), exist_ok=True)
        os.makedirs(self.jobs, exist_ok=True)
        os.environ.update(DIALOGUE_RAW_DIR=os.path.join(self.work, "raw"),
                          INDEX_DB=os.path.join(self.work, "scratch-index.db"),
                          SETTINGS_DB=os.path.join(self.work, "settings.db"),
                          SQLITE_TMPDIR=os.path.join(self.work, "sqlite-tmp"),
                          HF_HOME=os.path.join(self.work, "hf"),
                          HF_HUB_OFFLINE="1")


def app_imports():
    if APP not in sys.path:
        sys.path.insert(0, APP)
    patch = os.environ.get("NAS_TEST_PATCH")      # tests only: a fake media server and Whisper
    if patch:
        import importlib.util
        spec = importlib.util.spec_from_file_location("nas_test_patch", patch)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    return None


# ---------- the container's memory (cgroup v2, or v1) ----------

class Cgroup:
    """The container's own memory figures. NAS_CGROUP points elsewhere (tests)."""

    def __init__(self, root=None):
        root = root or os.environ.get("NAS_CGROUP")
        if root is None:
            root = "/sys/fs/cgroup" if os.path.exists("/sys/fs/cgroup/memory.current") else "/sys/fs/cgroup/memory"
        self.root = root
        self.v2 = os.path.exists(os.path.join(root, "memory.current"))
        self.ok = self.v2 or os.path.exists(os.path.join(root, "memory.usage_in_bytes"))

    def _read(self, name):
        try:
            with open(os.path.join(self.root, name)) as f:
                return f.read()
        except OSError:
            return None

    def _int(self, name):
        v = self._read(name)
        if v is None:
            return None
        v = v.strip()
        if v == "max":
            return None
        try:
            return int(v)
        except ValueError:
            return None

    def _kv(self, name):
        out = {}
        for line in (self._read(name) or "").splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[1].lstrip("-").isdigit():
                out[parts[0]] = int(parts[1])
        return out

    def sample(self):
        """{current, anon, shmem, file} in bytes (None when unreadable)."""
        st = self._kv("memory.stat")
        if self.v2:
            return {"current": self._int("memory.current"), "anon": st.get("anon"),
                    "shmem": st.get("shmem"), "file": st.get("file")}
        pick = lambda *ks: next((st[k] for k in ks if k in st), None)
        return {"current": self._int("memory.usage_in_bytes"), "anon": pick("total_rss", "rss"),
                "shmem": pick("total_shmem", "shmem"), "file": pick("total_cache", "cache")}

    def peak(self):
        """The cgroup's own high-water mark (None: not kept by this kernel)."""
        return self._int("memory.peak") if self.v2 else self._int("memory.max_usage_in_bytes")

    def oom_kills(self):
        if self.v2:
            return self._kv("memory.events").get("oom_kill")
        return self._kv("memory.oom_control").get("oom_kill")

    def limits(self):
        if self.v2:
            mem, swap = self._int("memory.max"), self._int("memory.swap.max")
        else:
            mem = self._int("memory.limit_in_bytes")
            both = self._int("memory.memsw.limit_in_bytes")
            mem = None if mem is not None and mem >= 1 << 60 else mem
            swap = None if both is None or both >= 1 << 60 or mem is None else max(0, both - mem)
        return {"memory": mem, "swap": swap}


def cpu_limit():
    """CPUs' worth of time this container may use (the cgroup quota), or None."""
    for path in ("/sys/fs/cgroup/cpu.max",):
        try:
            a, b = open(path).read().split()[:2]
            return None if a == "max" else int(a) / int(b)
        except (OSError, ValueError):
            pass
    for d in ("/sys/fs/cgroup/cpu", "/sys/fs/cgroup/cpu,cpuacct"):
        try:
            a = int(open(os.path.join(d, "cpu.cfs_quota_us")).read())
            b = int(open(os.path.join(d, "cpu.cfs_period_us")).read())
            if a > 0 and b > 0:
                return a / b
        except (OSError, ValueError):
            pass
    return None


def cpu_model():
    try:
        for line in open("/proc/cpuinfo"):
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return "unknown CPU"


def tmp_size():
    try:
        st = os.statvfs("/tmp")
        return st.f_blocks * st.f_frsize
    except OSError:
        return None


# ---------- picking (from the copy of the live index) ----------

def ro(path, rows=True):
    """The copy, read-only. rows=False: plain tuples, as the app's own code
    expects (search adds rows to tuples)."""
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    if rows:
        con.row_factory = sqlite3.Row
    return con


def prepare_live(path):
    """The copy, once: its WAL folded in (journal_mode DELETE), so every
    later reader opens it read-only with no -wal or -shm beside it, and
    checked. The live file itself is never opened here."""
    if not os.path.exists(path):
        sys.exit(f"no copy of the live index at {path} (nas_test.sh copies it there)")
    con = sqlite3.connect(path, timeout=30)
    try:
        con.execute("PRAGMA journal_mode=DELETE")
        bad = con.execute("PRAGMA integrity_check(1)").fetchone()[0]     # tables and their indexes agree too
        if bad != "ok":
            sys.exit(f"the copy of the live index is damaged ({bad}): run nas_test.sh again to copy it again")
    finally:
        con.close()


def _matches(only, *texts):
    return not only or any(only.lower() in (t or "").lower() for t in texts)


def _probe_streams(path, timeout=60):
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                            "stream=index,codec_type,codec_name,height,color_transfer:format=duration",
                            "-of", "json", path], capture_output=True, text=True, timeout=timeout)
        return json.loads(r.stdout or "{}")
    except (subprocess.SubprocessError, OSError, ValueError):
        return {}


def _size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return None


def pick_text(con, exists, only=None, n=TEXT_EPISODES, size=_size, per_show=3):
    """One show whose episodes are indexed from text tracks only (no OCR),
    its typical episode size (a few looked at on disk) nearest the
    library's median: n episodes spread across it."""
    rows = con.execute("""
        SELECT f.path, f.rating_key, f.show_key, f.show_title, f.title
        FROM files f
        WHERE f.kind = 'episode' AND f.state = 'indexed' AND f.language = ? AND f.rating_key IS NOT NULL
          AND f.show_key IS NOT NULL
          AND EXISTS (SELECT 1 FROM media m WHERE m.path = f.path AND m.source = 'text')
          AND NOT EXISTS (SELECT 1 FROM media m WHERE m.path = f.path AND m.source != 'text')
        ORDER BY f.show_key, f.title""", (WANT,)).fetchall()
    rows = [r for r in rows if _matches(only, r["show_title"], r["title"], r["path"])]
    shows = {}
    for r in rows:
        shows.setdefault(r["show_key"], []).append(r)
    typical, every = {}, []
    for key, eps in shows.items():
        if len(eps) < min(5, n):
            continue
        sample = [eps[int(i * len(eps) / per_show)] for i in range(per_show)]
        got = [x for x in (size(r["path"]) for r in sample) if x]
        if got:
            typical[key] = statistics.median(got)
            every += got
    if not typical:
        return None
    median = statistics.median(every)
    key = min(typical, key=lambda k: abs(typical[k] - median))
    eps = shows[key]
    step = len(eps) / n
    chosen = [eps[int(i * step)] for i in range(n)] if len(eps) > n else eps
    chosen = [r for r in chosen if exists(r["path"])]
    if not chosen:
        return None
    return {"show": eps[0]["show_title"] or "?",
            "files": [{"path": r["path"], "rk": r["rating_key"], "title": r["title"]} for r in chosen],
            "why": (f"indexed from text tracks only; a typical episode {mb(typical[key])}, nearest the library's "
                    f"median ({mb(median)}, from {len(every)} episodes of {len(typical)} shows looked at)")}


def _image_codecs(path):
    info = _probe_streams(path)
    subs = {s.get("codec_name") for s in info.get("streams", []) if s.get("codec_type") == "subtitle"}
    return {"pgs": "hdmv_pgs_subtitle" in subs, "vobsub": bool(subs & {"dvd_subtitle", "dvdsub"}),
            "duration": float(info.get("format", {}).get("duration") or 0)}


def _ocr_rows(con, only, kinds):
    rows = con.execute(f"""
        SELECT f.path, f.rating_key, f.kind, f.title, f.show_title, f.ocr_seconds, f.bytes
        FROM files f
        WHERE f.state = 'indexed' AND f.language = ? AND f.ocr_seconds > 0 AND f.rating_key IS NOT NULL
          AND f.kind IN ({",".join("?" * len(kinds))})
          AND EXISTS (SELECT 1 FROM media m WHERE m.path = f.path AND m.source = 'ocr')
        ORDER BY f.ocr_seconds DESC""", (WANT, *kinds)).fetchall()
    return [r for r in rows if _matches(only, r["title"], r["show_title"], r["path"])]


def pick_ocr_pgs(con, exists, budget_s, only=None, probe=_image_codecs, tries=12):
    """The movie with the most stored OCR time whose PGS read should fit
    the budget at these limits (its time × OCR_SLOWDOWN)."""
    rows = _ocr_rows(con, only, ("movie",))
    fits = [r for r in rows if r["ocr_seconds"] * OCR_SLOWDOWN <= budget_s] or list(reversed(rows))
    for r in fits[:tries]:
        if not exists(r["path"]):
            continue
        info = probe(r["path"])
        if info.get("pgs"):
            return {"path": r["path"], "rk": r["rating_key"], "title": r["title"], "ocr_seconds": r["ocr_seconds"],
                    "why": (f"PGS subtitles, its dialogue indexed by OCR; {r['ocr_seconds'] / 60:.1f} min of OCR on the live app, "
                            f"the most of {len(rows)} OCR'd movies that fits {budget_s / 60:.0f} min here "
                            f"(×{OCR_SLOWDOWN:.0f} for 1 OCR thread instead of 3)")}
    return None


def pick_ocr_vobsub(con, exists, only=None, probe=_image_codecs, tries=30, minutes=VOBSUB_MINUTES):
    """A VobSub-only title, if one is cheap: the quickest OCR'd files are
    looked at first."""
    rows = _ocr_rows(con, only, ("movie", "episode"))
    rows = [r for r in reversed(rows) if r["ocr_seconds"] * OCR_SLOWDOWN <= minutes * 60]
    for r in rows[:tries]:
        if not exists(r["path"]):
            continue
        info = probe(r["path"])
        if info.get("vobsub") and not info.get("pgs"):
            title = f"{r['show_title']} {r['title']}" if r["kind"] == "episode" and r["show_title"] else r["title"]
            return {"path": r["path"], "rk": r["rating_key"], "title": title, "ocr_seconds": r["ocr_seconds"],
                    "why": f"VobSub (DVD) subtitles, no PGS, its dialogue indexed by OCR; {r['ocr_seconds'] / 60:.1f} min of OCR on the live app"}
    return None


def pick_listen(con, exists, only=None, n=2):
    """Titles the live app has listened to with a verdict: a paired one
    (a dub's script found) and a translation one, when there are both."""
    try:
        rows = con.execute("""
            SELECT r.path, r.verdict, r.scope,
                   (SELECT title FROM files f WHERE f.path = r.path LIMIT 1) AS title,
                   (SELECT show_title FROM files f WHERE f.path = r.path LIMIT 1) AS show_title
            FROM match_runs r WHERE r.verdict IN ('paired', 'translation') AND r.path IS NOT NULL
              AND EXISTS (SELECT 1 FROM media m WHERE m.path = r.path AND m.language = 'eng'
                          AND m.script IN ('translation', 'dub', 'original'))
            ORDER BY r.run_at DESC""").fetchall()
    except sqlite3.Error:
        return None
    out, kinds = [], set()
    for r in rows:
        if r["verdict"] in kinds or not _matches(only, r["title"], r["show_title"], r["path"]):
            continue
        if not exists(r["path"]):
            continue
        kinds.add(r["verdict"])
        title = " ".join(x for x in (r["show_title"], r["title"]) if x) or os.path.basename(r["path"])
        out.append({"path": r["path"], "title": title, "verdict": r["verdict"]})
        if len(out) >= n:
            break
    if not out:
        return None
    return {"files": out, "why": "listened to by the live app with a verdict (" +
            ", ".join(f"{x['verdict']}" for x in out) + ")"}


def pick_export(con, exists, only=None, probe=_probe_streams, tries=40, seed=1):
    """A 1080p SDR movie with an English text track (for burn-in)."""
    rows = con.execute("""
        SELECT f.path, f.rating_key, f.title, f.bytes,
               (SELECT m.stream_id FROM media m WHERE m.path = f.path AND m.source = 'text' AND m.language = 'eng'
                  AND (m.script IS NULL OR m.script != 'commentary') ORDER BY m.id LIMIT 1) AS sub_id
        FROM files f
        WHERE f.kind = 'movie' AND f.state = 'indexed' AND f.language = ? AND f.rating_key IS NOT NULL
        ORDER BY f.path""", (WANT,)).fetchall()
    rows = [r for r in rows if r["sub_id"] and _matches(only, r["title"], r["path"])]
    random.Random(seed).shuffle(rows)
    for r in rows[:tries]:
        if not exists(r["path"]):
            continue
        info = probe(r["path"])
        v = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
        dur = float(info.get("format", {}).get("duration") or 0)
        if not v or not 1000 <= (v.get("height") or 0) <= 1100 or dur < 600:
            continue
        if (v.get("color_transfer") or "") in ("smpte2084", "arib-std-b67"):
            continue
        return {"path": r["path"], "rk": r["rating_key"], "title": r["title"], "sub_id": str(r["sub_id"]),
                "codec": v.get("codec_name"), "duration": dur,
                "why": f"1080p SDR {v.get('codec_name')}, with an English text track for burn-in"}
    return None


def make_picks(paths, args):
    con = ro(paths.live)
    exists = os.path.exists
    budget = args.ocr_minutes * 60
    picks = {"text": pick_text(con, exists, args.only),
             "ocr-pgs": pick_ocr_pgs(con, exists, budget, args.only),
             "ocr-vobsub": pick_ocr_vobsub(con, exists, args.only),
             "listen": pick_listen(con, exists, args.only),
             "export": pick_export(con, exists, args.only)}
    picks["phrases"] = search_phrases(con)
    con.close()
    picks["made_at"] = time.time()
    return picks


def search_phrases(con, n=5, seed=7):
    """Three-word phrases from real lines of the index, and one two-word
    search: what people type."""
    try:
        top = con.execute("SELECT MAX(id) FROM lines").fetchone()[0] or 0
    except sqlite3.Error:
        return []
    rnd, out, tries = random.Random(seed), [], 0
    while top and len(out) < n and tries < 400:
        tries += 1
        row = con.execute("SELECT text FROM lines WHERE id >= ? LIMIT 1", (rnd.randint(1, top),)).fetchone()
        words = re.findall(r"[A-Za-z']+", (row[0] if row else "") or "")
        if len(words) < 4:
            continue
        i = rnd.randint(0, len(words) - 3)
        q = " ".join(words[i:i + (2 if len(out) == n - 1 else 3)]).lower()
        if q not in out:
            out.append(q)
    return out


# ---------- the jobs (each runs in its own process: --job NAME) ----------

LIVE_RAW = os.environ.get("NAS_LIVE_RAW", "/live-raw")   # the live raw-track folder, read-only (nas_test.sh)


def live_marks(X, live, item):
    """What the live worker passes for this file: /admin's skipped tracks
    and roles, labels and listening's matches (read from the copy)."""
    return dict(skip=X.skipped_ids(live, item.src), roles=X.role_marks(live, item.src),
                tlabels=X.track_labels(live, item))


def ingest(X, con, live, item, ocr):
    X.forget_raw(item.src)            # a real read every run: the scratch copy goes first
    res = X.ingest_item(item, WANT, ocr=ocr, **live_marks(X, live, item))
    return res, X.write_index(con, item, res)


def job_text(picks, paths):
    import clipper as c
    import index_db as IX
    import indexer as X
    con, live = IX.open_index(), ro(paths.live)
    files = []
    try:
        for f in picks["text"]["files"]:
            t0 = time.monotonic()
            try:
                item = c.index_item(f["rk"])
                res, n = ingest(X, con, live, item, ocr=False)
                files.append({"title": f["title"], "secs": round(time.monotonic() - t0, 1), "lines": n,
                              "read_seconds": res.read_seconds, "bytes": res.bytes, "duration": item.duration})
            except Exception as e:
                files.append({"title": f["title"], "secs": round(time.monotonic() - t0, 1), "error": _err(e)})
    finally:
        con.close()
        live.close()
    errs = [x for x in files if x.get("error")]
    return {"files": files, "error": f"{len(errs)} of {len(files)} failed: {errs[0]['error']}" if errs else None}


def job_ocr(pick, paths):
    import clipper as c
    import index_db as IX
    import indexer as X
    if not X.ocr_ready(WANT):
        return {"error": "Tesseract or its English model isn't available in the image"}
    con, live = IX.open_index(), ro(paths.live)
    try:
        t0 = time.monotonic()
        item = c.index_item(pick["rk"])
        res, n = ingest(X, con, live, item, ocr=True)
    finally:
        con.close()
        live.close()
    out = {"files": [{"title": pick["title"], "secs": round(time.monotonic() - t0, 1), "lines": n,
                      "ocr_seconds": res.ocr_seconds, "duration": item.duration,
                      "live_ocr_seconds": pick.get("ocr_seconds")}]}
    if not res.ocr_seconds:
        out["error"] = f"no OCR happened ({res.ocr_note or 'the rules found text dialogue'})"
    elif not n:
        out["error"] = "OCR read nothing usable"
    return out


def job_listen(picks, paths):
    import clipper as c
    import listen as L
    root = os.environ.get("WHISPER_MODELS", "/models")
    snap = L._snap(root)
    if not L.model_on_disk(root):
        f = os.path.join(snap, "model.bin")
        why = (f"the model file at {f} is a broken link here" if os.path.lexists(f) else
               f"no Whisper model at {root} (the live app downloads it when Match subtitles to audio is switched on)")
        return {"error": why + "; listening not tested", "skipped": True}

    def local_only(root=root, model=L.MODEL, on_fetch=None):
        return L.verify_model(snap)            # never downloads: read-only, checked as the app checks it
    L.fetch_model = local_only
    t0 = time.monotonic()
    ear = L.Ear(root=root)
    load = round(time.monotonic() - t0, 1)
    con = ro(paths.live, rows=False)
    files = []
    try:
        for f in picks["listen"]["files"]:
            t1, a0 = time.monotonic(), ear.audio_s
            try:
                res = L.check_file(ear, con, f["path"], readable=c.audio_readable)
                row = {"title": f["title"], "secs": round(time.monotonic() - t1, 1),
                       "heard_s": round(ear.audio_s - a0), "live_verdict": f["verdict"]}
                if "skip" in res:
                    row["error"] = f"skipped: {res['skip']}"
                else:
                    row["best"] = {str(a): round(max(r.values(), default=0), 2) for a, r in res["matrix"].items()}
                files.append(row)
            except L.EarGone as e:
                files.append({"title": f["title"], "secs": round(time.monotonic() - t1, 1), "error": _err(e)})
                break
            except Exception as e:
                files.append({"title": f["title"], "secs": round(time.monotonic() - t1, 1), "error": _err(e)})
    finally:
        ear.close()
        con.close()
    errs = [x for x in files if x.get("error")]
    return {"files": files, "model_load_s": load, "threads": L.THREADS,
            "error": f"{len(errs)} of {len(files)}: {errs[0]['error']}" if errs else None}


def seed_raw(X, src):
    """The live app burns subtitles in from its stored copy of the track:
    that file's stored raw tracks, copied from the live folder (read-only)
    into the scratch one. True when there was one to copy."""
    key, _ = X.file_key(src)
    for mine in (X._raw_path(key), X._old_raw_path(key)):
        theirs = os.path.join(LIVE_RAW, os.path.relpath(mine, X.RAW_DIR))
        if os.path.isfile(theirs):
            os.makedirs(os.path.dirname(mine), exist_ok=True)
            shutil.copyfile(theirs, mine)
            return True
    return False


def _export_spot(pick, length):
    return round(max(0.0, min(pick["duration"] * 0.4, pick["duration"] - length - 5)), 1)


def job_export(pick, paths, name):
    import clipper as c
    import indexer as X
    item = c.inspect_library(pick["rk"])
    stored = seed_raw(X, item.src) if name == "export-burn" else None
    work = os.path.join(paths.work, "exports")
    os.makedirs(work, exist_ok=True)
    if name == "gif":
        start = _export_spot(pick, GIF_SECONDS)
        p = c.plan(item, start, start + GIF_SECONDS, dest="share", fmt="gif", caption=None, check_limit=False)
        target = os.path.join(work, "clip.gif")
    else:
        start = _export_spot(pick, EXPORT_SECONDS)
        kw = {"sub_id": pick["sub_id"]} if name == "export-burn" else {"subs": False}
        p = c.plan(item, start, start + EXPORT_SECONDS, dest="share", height=720, check_limit=False, **kw)
        target = os.path.join(work, f"{name}.mp4")
    p.target, p.staging = target, os.path.join(work, "staging")
    t0 = time.monotonic()
    c.encode(p)
    secs = round(time.monotonic() - t0, 1)
    size = os.path.getsize(target) if os.path.exists(target) else 0
    length = GIF_SECONDS if name == "gif" else EXPORT_SECONDS
    row = {"title": pick["title"], "secs": secs, "out_mb": round(size / 1e6, 1),
           "speed": round(length / secs, 2) if secs else None}
    if stored is not None:
        row["stored_track"] = stored
    return {"files": [row], "error": None if size else "no output file"}


def _err(e):
    return f"{type(e).__name__}: {e}"[:400]


def run_job(name, paths):
    """In the job's own process: the job, its result to jobs/NAME.json."""
    picks = json.load(open(paths.picks))
    if name == "text":
        out = job_text(picks, paths)
    elif name in ("ocr-pgs", "ocr-vobsub"):
        out = job_ocr(picks[name], paths)
    elif name == "listen":
        out = job_listen(picks, paths)
    elif name in ("export-plain", "export-burn", "gif"):
        out = job_export(picks["export"], paths, name)
    elif name == "probe-idle":
        out = {"files": []}
        probe_loop(paths, "idle", rounds=IDLE_ROUNDS)
    else:
        raise SystemExit(f"unknown job {name}")
    save_json(os.path.join(paths.jobs, f"{name}.json"), out)


# ---------- page requests (their own process, beside a job) ----------

def app_search(paths, phase):
    """The search route's own dialogue search (web.dialogue._find: close
    phrases, typo fixing from the library's word list) on the copy of the
    full index, the word list built from it first (it stays in memory, as
    in the app). Falls back to the search itself if the web code can't
    load here. Returns (search(con, q) -> hits, what it is)."""
    import search as SR
    try:
        import vocab as VOC
        from web import dialogue as DL
    except Exception as e:
        write_probe(paths, phase, "setup", None, f"web search not loaded ({_err(e)}): search.find only")
        return (lambda con, q: SR.group(SR.find(con, q, lang=WANT))), "core"
    t0 = time.monotonic()
    VOC.VOCAB.start(lambda: sqlite3.connect(f"file:{paths.live}?mode=ro", uri=True, timeout=30))
    while not VOC.VOCAB.ready and time.monotonic() - t0 < 900:
        time.sleep(0.2)
    write_probe(paths, phase, "word list", time.monotonic() - t0, None if VOC.VOCAB.ready else "not ready")
    base = {"lang": WANT, "kinds": {"movie", "episode"}, "show_key": None, "season": None, "commentary": False}
    return (lambda con, q: DL._find(con, q, base, {})[0]), "app"


def probe_loop(paths, phase, rounds=None):
    """Rounds of a dialogue search on the copied full index and a 6 s
    preview render, timed, until stopped (or `rounds` done)."""
    import clipper as c
    picks = json.load(open(paths.picks))
    phrases = picks.get("phrases") or []
    ex = picks.get("export")
    stop = {"now": False}
    signal.signal(signal.SIGTERM, lambda *_: stop.update(now=True))
    search, how = app_search(paths, phase) if phrases else (None, None)
    con = ro(paths.live, rows=False)
    item = None
    if ex:
        try:
            item = c.inspect_library(ex["rk"])
        except Exception as e:
            write_probe(paths, phase, "preview", None, _err(e))
    work = os.path.join(paths.work, f"previews-{phase}")
    os.makedirs(work, exist_ok=True)
    n = 0
    while not stop["now"] and (rounds is None or n < rounds):
        if search:
            q = phrases[n % len(phrases)]
            t0 = time.monotonic()
            try:
                hits = search(con, q)
                write_probe(paths, phase, "search", time.monotonic() - t0, None, q=q, hits=len(hits), how=how)
            except Exception as e:
                write_probe(paths, phase, "search", time.monotonic() - t0, _err(e), q=q, how=how)
        if item is not None and not stop["now"]:
            start = round(ex["duration"] * (0.2 + 0.1 * (n % 5)), 1)
            t0 = time.monotonic()
            try:
                p = c.plan(item, start, start + PREVIEW_SECONDS, subs=False, dest="share", height=480,
                           check_limit=False)
                p.height, p.gif_preview = c.PREVIEW_HEIGHT, False
                c.render_preview(p, os.path.join(work, "preview.mp4"))
                write_probe(paths, phase, "preview", time.monotonic() - t0, None)
            except Exception as e:
                write_probe(paths, phase, "preview", time.monotonic() - t0, _err(e))
        n += 1
        end = time.monotonic() + PROBE_GAP
        while not stop["now"] and time.monotonic() < end and (rounds is None or n < rounds):
            time.sleep(0.2)
    con.close()


def write_probe(paths, phase, kind, secs, error, **extra):
    row = {"phase": phase, "kind": kind, "secs": None if secs is None else round(secs, 2), "error": error,
           "at": time.time(), **extra}
    with open(paths.probes, "a") as f:
        f.write(json.dumps(row) + "\n")


# ---------- the parent: one job at a time, measured ----------

IN_CONTAINER = os.environ.get("NAS_IN_CONTAINER") == "1"    # set by nas_test.sh: the throwaway container


def _child_setup():
    os.setsid()
    try:                       # the jobs, not this driver, are what an out-of-memory kill takes
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("1000")
    except OSError:
        pass


def spawn(args, log_path, tmp):
    """A job (or page-request) process with its own temp folder."""
    os.makedirs(tmp, exist_ok=True)
    with open(log_path, "ab") as out:
        return subprocess.Popen([sys.executable, os.path.abspath(__file__), *args], stdout=out,
                                stderr=subprocess.STDOUT, preexec_fn=_child_setup, env=dict(os.environ, TMPDIR=tmp))


def kill(p):
    if p and p.poll() is None:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass
        p.wait()


def sweep_leftovers(tmps):
    """After a job: its temp folders gone (a killed job leaves them, and
    /tmp is RAM here), and in the container any process still running but
    this driver and the init process (an ffmpeg of a killed job, started in
    its own session, outlives its group). Returns how many were killed."""
    for t in tmps:
        shutil.rmtree(t, ignore_errors=True)
    if not IN_CONTAINER:
        return 0
    me, n = os.getpid(), 0
    for pid in os.listdir("/proc"):
        if pid.isdigit() and int(pid) not in (1, me):
            try:
                os.kill(int(pid), signal.SIGKILL)
                n += 1
            except OSError:
                pass
    return n


def loadavg():
    try:
        return float(open("/proc/loadavg").read().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def measure(cg, name, cmd_args, paths, limit, with_probe, stopping):
    """Runs one job's process (and the page-request process beside it),
    sampling the container's memory. Returns the result row."""
    before_oom = cg.oom_kills() if cg.ok else None
    before = cg.sample() if cg.ok else {}
    res_path = os.path.join(paths.jobs, f"{name}.json")
    if os.path.exists(res_path):
        os.remove(res_path)
    log_path = os.path.join(paths.jobs, f"{name}.log")
    tmps = [f"/tmp/nas-job-{name}", f"/tmp/nas-probe-{name}"]
    load = [loadavg()]
    p = spawn(cmd_args, log_path, tmps[0])
    probe = spawn(["--scratch", paths.root, "--probe", name], os.path.join(paths.jobs, f"probe-{name}.log"),
                  tmps[1]) if with_probe else None
    peak = {"current": 0, "anon": 0, "shmem": 0, "anon_shmem": 0} if cg.ok else \
        {"current": None, "anon": None, "shmem": None, "anon_shmem": None}
    t0, last_load = time.monotonic(), 0.0
    stopped = None
    while p.poll() is None:
        if cg.ok:
            s = cg.sample()
            for k in ("current", "anon", "shmem"):
                if s.get(k) is not None:
                    peak[k] = max(peak[k], s[k])
            peak["anon_shmem"] = max(peak["anon_shmem"], (s.get("anon") or 0) + (s.get("shmem") or 0))
        if time.monotonic() - last_load > 30:
            load.append(loadavg())
            last_load = time.monotonic()
        if limit and time.monotonic() - t0 > limit:
            stopped = "timeout"
            kill(p)
            break
        if stopping["now"]:
            break
        time.sleep(SAMPLE_EVERY)
    secs = round(time.monotonic() - t0, 1)
    probe_rc = None
    if probe is not None:
        probe.terminate()            # it ends after the request under way
        try:
            probe.wait(timeout=5 if stopping["now"] else 60)
        except subprocess.TimeoutExpired:
            kill(probe)
        probe_rc = probe.returncode
    if stopping["now"]:
        kill(p)
        sweep_leftovers(tmps)
        return None
    rc = p.returncode
    after_oom = cg.oom_kills() if cg.ok else None
    ooms = (after_oom - before_oom) if after_oom is not None and before_oom is not None else None
    leftovers = sweep_leftovers(tmps)
    out = None
    try:
        out = json.load(open(res_path))
    except (OSError, ValueError):
        pass
    loads = [x for x in load if x is not None]
    row = {"job": name, "secs": secs, "rc": rc, "stopped": stopped, "oom_kills": ooms,
           "peak": peak, "shmem_before": before.get("shmem"), "cgroup_peak": cg.peak() if cg.ok else None,
           "probe_rc": probe_rc, "load": max(loads) if loads else None, "leftovers": leftovers, "at": time.time()}
    if out is not None:
        row.update(files=out.get("files"), error=out.get("error"), skipped=out.get("skipped"),
                   extra={k: v for k, v in out.items() if k not in ("files", "error", "skipped")})
    if stopped == "timeout":
        row["killed"] = "timeout"
    elif rc != 0:
        if ooms:
            row["killed"] = "memory"
        if not row.get("error"):
            row["error"] = f"exited with code {rc}: " + tail(log_path)
    elif ooms:
        row["oom_note"] = f"{ooms} out-of-memory kill(s) of a helper process during the job"
    if probe_rc not in (None, 0):
        row["probe_note"] = (f"the page-request process beside it ended with code {probe_rc}"
                             + (" (an out-of-memory kill)" if probe_rc == -9 and ooms else ""))
    return row


def tail(path, n=3):
    try:
        lines = [l.strip() for l in open(path, errors="replace").read().splitlines() if l.strip()]
        return " | ".join(lines[-n:])[:400]
    except OSError:
        return ""


def load_results(paths):
    done = {}
    try:
        for line in open(paths.results):
            try:
                r = json.loads(line)
                done[r["job"]] = r
            except (ValueError, KeyError):
                continue
    except OSError:
        pass
    return done


def limits_key(setup):
    lim = setup.get("limits") or {}
    return {"cpus": setup.get("cpus"), "memory": lim.get("memory"), "swap": lim.get("swap"), "tmp": setup.get("tmp")}


def main_run(args):
    paths = Paths(args.scratch)
    rl = paths.run_log
    if args.fresh:
        for p in (paths.picks, paths.results, paths.probes, paths.report, paths.stop, paths.setup):
            if os.path.exists(p):
                os.remove(p)
        shutil.rmtree(paths.work, ignore_errors=True)
    paths.env()
    app_imports()
    if args.report_only:           # the run's own setup stays as it was
        write_report(paths)
        return
    if os.path.exists(paths.stop):
        os.remove(paths.stop)
    cg = Cgroup()
    setup = {"started": time.time(), "cpus": cpu_limit(), "limits": cg.limits() if cg.ok else {},
             "cgroup": cg.root if cg.ok else None, "v2": cg.v2, "tmp": tmp_size(), "cpu": cpu_model(),
             "ocr_threads": os.environ.get("INDEX_OCR_THREADS"), "whisper_threads": os.environ.get("WHISPER_THREADS"),
             "raw_bytes": _int_env("NAS_RAW_BYTES"), "image": os.environ.get("NAS_IMAGE"),
             "live_mem": os.environ.get("NAS_LIVE_MEM"), "version": app_version()}
    prev = _load(paths.setup)
    setup["earlier"] = (prev or {}).get("earlier", 0)
    if prev and os.path.exists(paths.results) and limits_key(prev) != limits_key(setup):
        # New limits (MEMORY=3g after a run that ran out): every job again,
        # same picks; the earlier results are kept beside, not mixed in.
        tag = f"{(limits_key(prev).get('memory') or 0) >> 20}mb-{time.strftime('%Y%m%d-%H%M%S')}"
        for p in (paths.results, paths.probes, paths.report):
            if os.path.exists(p):
                base, ext = os.path.splitext(p)
                os.replace(p, f"{base}-{tag}{ext}")
        setup["earlier"] += 1
        log(f"limits changed since the last run: every job runs again (earlier results kept as *-{tag}.*)", rl)
    elif prev and os.path.exists(paths.results):
        setup["started"] = prev.get("started", setup["started"])
        setup["earlier"] = prev.get("earlier", 0)
    save_json(paths.setup, setup)
    prepare_live(paths.live)
    if not os.path.exists(paths.picks):
        log("picking files from the copy of the live index…", rl)
        save_json(paths.picks, make_picks(paths, args))
    picks = json.load(open(paths.picks))
    for k in ("text", "ocr-pgs", "ocr-vobsub", "listen", "export"):
        log(f"pick {k}: " + (pick_label(picks.get(k)) if picks.get(k) else "nothing suitable"), rl)
    if args.pick_only:
        return
    stopping = {"now": False}

    def on_term(*_):
        stopping["now"] = True
    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)
    done = load_results(paths)
    for name, what, limit, with_probe in JOBS:
        if name in done:
            continue
        need = "export" if name in ("export-plain", "export-burn", "gif") else name
        if name != "probe-idle" and not picks.get(need):
            append(paths, {"job": name, "skipped": True, "error": "nothing suitable to pick", "at": time.time(),
                           "limits": limits_key(setup)})
            continue
        if os.path.exists(paths.stop) or stopping["now"]:
            log("stopped (STOP): run nas_test.sh again to carry on", rl)
            break
        if limit is None:          # OCR: its budget, with room
            limit = max(1800, args.ocr_minutes * 60 * 2)
        log(f"{name}: {what}…", rl)
        row = measure(Cgroup(), name, ["--scratch", paths.root, "--job", name], paths, limit, with_probe, stopping)
        if row is None:
            log(f"{name}: stopped part way; it runs again next time", rl)
            break
        row["limits"] = limits_key(setup)
        append(paths, row)
        log(f"{name}: {summary(row)}", rl)
    write_report(paths)
    log(f"report: {paths.report}", rl)


def _int_env(k):
    try:
        return int(os.environ[k])
    except (KeyError, ValueError):
        return None


def append(paths, row):
    with open(paths.results, "a") as f:
        f.write(json.dumps(row) + "\n")


def pick_label(p):
    if "files" in p:
        head = p.get("show") or ", ".join(f["title"] for f in p["files"][:2])
        return f"{head} ({len(p['files'])} files)"
    return p.get("title") or os.path.basename(p.get("path", ""))


def summary(row):
    if row.get("skipped"):
        return f"skipped: {row.get('error')}"
    bits = [f"{row['secs']:.0f} s", f"peak {mb(row['peak']['anon_shmem'])}"]
    if row.get("killed"):
        bits.insert(0, f"KILLED ({row['killed']})")
    elif row.get("error"):
        bits.insert(0, f"ERROR {row['error']}")
    return ", ".join(bits)


# ---------- the report ----------

def mb(n):
    if n is None:
        return "?"
    return f"{n / 1024 ** 3:.2f} GB" if n >= 1024 ** 3 else f"{n / 1024 ** 2:.0f} MB"


def mins(s):
    if s is None:
        return "?"
    return f"{s / 60:.1f} min" if s >= 90 else f"{s:.0f} s"


def probe_stats(rows):
    """{(phase, kind): (n, median, worst, errors, slow)}."""
    out = {}
    for r in rows:
        k = (r["phase"], r["kind"])
        out.setdefault(k, []).append(r)
    stats = {}
    for k, rs in out.items():
        t = [r["secs"] for r in rs if r.get("secs") is not None and not r.get("error")]
        stats[k] = (len(rs), statistics.median(t) if t else None, max(t) if t else None,
                    sum(1 for r in rs if r.get("error")), sum(1 for x in t if x > SLOW_REQUEST))
    return stats


def read_probes(paths):
    rows = []
    try:
        for line in open(paths.probes):
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    except OSError:
        pass
    return rows


def write_report(paths):
    open(paths.report, "w").write(render_report(paths))


def render_report(paths):
    setup = _load(paths.setup) or {}
    picks = _load(paths.picks) or {}
    done = load_results(paths)
    probes = read_probes(paths)
    lim = setup.get("limits") or {}
    L = []
    L.append("# NAS-sized test: report")
    L.append("")
    L.append(f"{datetime.fromtimestamp(setup.get('started') or time.time()):%Y-%m-%d %H:%M} · limits: "
             f"{_cpus(setup.get('cpus'))}, memory {mb(lim.get('memory')) if lim.get('memory') else 'no limit'}, "
             f"swap {'none' if lim.get('swap') == 0 else mb(lim.get('swap')) if lim.get('swap') else 'not limited'}, "
             f"/tmp {mb(setup.get('tmp'))}; OCR threads {setup.get('ocr_threads') or 'default'}, "
             f"Whisper threads {setup.get('whisper_threads') or 'default'} · CPU: {setup.get('cpu')} · "
             f"Media Clips {setup.get('version') or '?'}, image {(setup.get('image') or '?').replace('sha256:', '')[:12]}")
    missing = [n for n, *_ in JOBS if n not in done]
    if missing:
        L.append("")
        L.append(f"**Not finished:** {', '.join(missing)} (run nas_test.sh again to carry on).")

    # problems first
    probs = []
    for name, *_ in JOBS:
        r = done.get(name)
        if not r:
            continue
        if r.get("killed") == "memory":
            probs.append(f"**{name}: killed for memory** after {mins(r.get('secs'))} "
                         f"(last sampled {mb(r['peak']['anon_shmem'])} before the kill)")
        elif r.get("killed") == "timeout":
            probs.append(f"**{name}: stopped after {mins(r.get('secs'))}** (its time limit)")
        elif r.get("skipped"):
            probs.append(f"{name}: not run: {r.get('error')}")
        elif r.get("error"):
            probs.append(f"**{name}: {r['error']}**")
        if r.get("oom_note"):
            probs.append(f"**{name}: {r['oom_note']}**")
        if r.get("probe_note"):
            probs.append(f"**{name}: {r['probe_note']}**")
    st = probe_stats([r for r in probes if r["kind"] in ("search", "preview")])
    for (phase, kind), (n, med, worst, errs, slow) in sorted(st.items()):
        if slow:
            probs.append(f"**{kind} under {phase}: {slow} of {n} took over {SLOW_REQUEST:.0f} s** (worst {worst:.1f} s)")
        if errs:
            err = next((r["error"] for r in probes if r["phase"] == phase and r["kind"] == kind and r.get("error")), "")
            probs.append(f"**{kind} under {phase}: {errs} of {n} failed**: {err}")
    L += ["", "## Problems", ""]
    L += [f"- {p}" for p in probs] if probs else ["- None: nothing was killed, timed out or failed, and every page "
                                                  f"request finished within {SLOW_REQUEST:.0f} s."]

    # picks
    L += ["", "## What it picked", ""]
    for k, label in (("text", "Text reads"), ("ocr-pgs", "OCR, PGS"), ("ocr-vobsub", "OCR, VobSub"),
                     ("listen", "Listening"), ("export", "Exports")):
        p = picks.get(k)
        L.append(f"- **{label}:** " + (f"{pick_label(p)}: {p.get('why')}" if p else "nothing suitable in the index"))
    if picks.get("phrases"):
        L.append("- **Searches:** " + ", ".join(f"“{q}”" for q in picks["phrases"]))

    # jobs
    L += ["", "## Jobs", "",
          "| job | files | time | peak memory | of it /tmp | OOM kills | host load | rate |",
          "|---|---|---|---|---|---|---|---|"]
    for name, what, *_ in JOBS:
        r = done.get(name)
        if not r or r.get("skipped") or name == "probe-idle":
            continue
        files = r.get("files") or []
        peak = r["peak"]
        L.append(f"| {what} | {len(files)} | {mins(r.get('secs'))} | {mb(peak['anon_shmem'])} | "
                 f"{mb(peak['shmem'])} | {r.get('oom_kills') if r.get('oom_kills') is not None else '?'} | "
                 f"{r['load'] if r.get('load') is not None else '?'} | {rate_text(name, r)} |")
    L.append("")
    L.append("Exports and previews ran on the CPU (no GPU is passed in): the slowest case. A box with "
             "Quick Sync or another supported GPU exports faster.")
    burn = next((f for f in (done.get("export-burn") or {}).get("files") or []), None)
    if burn and "stored_track" in burn:
        L.append("")
        L.append("Burn-in used the dialogue index's stored copy of the subtitle track, as the app does for an "
                 "indexed file." if burn["stored_track"] else
                 "Burn-in read the subtitle track from the file (no stored copy was found): slower than the app "
                 "is for an indexed file.")
    L.append("")
    L.append("Host load is the whole server's load average while the job ran (the live app, Plex and the rest "
             "share the disks and CPU with this test): a high figure means the times are pessimistic.")
    if setup.get("earlier"):
        L.append("")
        L.append("Not the first run on this folder: the text reads may partly come from the server's memory "
                 "cache, so their times and MB/s are optimistic.")
    overall = max((r.get("cgroup_peak") or 0 for r in done.values()), default=0)
    worst_job = max((r for r in done.values() if r.get("job") != "probe-idle" and r.get("peak")
                     and r["peak"].get("anon_shmem") is not None),
                    key=lambda r: r["peak"]["anon_shmem"], default=None)
    L.append("")
    L.append("Peak memory: the container's own memory (the app's code, its helper programs and the "
             "page-request process beside OCR and listening) plus /tmp in RAM, sampled 4 times a second, "
             "so a spike shorter than that can be missed (an out-of-memory kill never is: it's counted). "
             f"The container's high-water mark over the whole run (page cache included, which the "
             f"kernel can reclaim): {mb(overall) if overall else 'not kept by this kernel'}.")
    L.append("")
    L.append("Not in these figures: the app's web server itself (its loaded code, caches and threads), which "
             "runs all the time beside this work"
             + (f"; the live container used {setup['live_mem']} when the test started (whatever it was doing "
                "then): add roughly that to the peaks for the whole app." if setup.get("live_mem") else "."))

    # page requests
    if st:
        L += ["", "## Page requests while background work runs", "",
              "| request | " + " | ".join(ph for ph in _phases(st)) + " |",
              "|---|" + "---|" * len(_phases(st))]
        for kind in ("search", "preview"):
            cells = []
            for ph in _phases(st):
                s = st.get((ph, kind))
                cells.append("–" if not s or s[1] is None else f"{s[1]:.2f} s median, {s[2]:.2f} s worst ({s[0]})")
            L.append(f"| {'dialogue search' if kind == 'search' else f'{PREVIEW_SECONDS:.0f} s preview'} | "
                     + " | ".join(cells) + " |")
        L.append("")
        how = {r.get("how") for r in probes if r["kind"] == "search"}
        wl = [r["secs"] for r in probes if r["kind"] == "word list" and r.get("secs") is not None]
        L.append(("Search is the search page's own dialogue search (close phrases and typo fixing, with the "
                  "library's word list built from the copy and held in memory as in the app) on a copy of the "
                  "full index; access and spoiler rules aren't applied. " if how == {"app"} else
                  "Search is the search itself on a copy of the full index (the web code couldn't load: no typo "
                  "fixing, access or spoiler rules). " if how else "")
                 + "The preview is the Clip screen's render. Each column is one job; nothing else of the test "
                 "ran at the same time."
                 + (f" Building the word list took {mins(max(wl))} (the app does it once at start-up)." if wl else ""))

    # per 1,000 files
    L += ["", "## Time per 1,000 files at these limits", ""]
    L += per_thousand(done) or ["- Not enough finished to work these out."]
    L.append("")
    L.append(f"Caveat: `--cpus 2` gives two CPUs' worth of time on this machine's CPU ({setup.get('cpu')}), "
             "whose cores stay fast. A NAS Celeron or Atom is several times slower per core, so read the "
             "background times as a best case for such a box; memory and the page requests carry over better.")

    # storage
    L += ["", "## Storage (from the live index)", ""]
    L += storage(paths, setup)

    # draft
    L += ["", "## Draft Requirements lines (edit before they go in the README)", ""]
    L += draft(done, st, setup, worst_job)
    return "\n".join(L) + "\n"


def parse_size(text):
    """Bytes from docker stats' "812.4MiB / 7.6GiB" (the first figure), or None."""
    m = re.match(r"\s*([\d.]+)\s*([KMGT]?i?B)", text or "")
    if not m:
        return None
    unit = {"B": 1, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12,
            "KiB": 1024, "MiB": 1024 ** 2, "GiB": 1024 ** 3, "TiB": 1024 ** 4}.get(m.group(2))
    return int(float(m.group(1)) * unit) if unit else None


def _phases(st):
    order = ["idle", "ocr-pgs", "ocr-vobsub", "listen"]
    have = {ph for ph, _ in st}
    return [p for p in order if p in have] + sorted(have - set(order))


def _cpus(n):
    return f"{n:g} CPUs" if n else "CPUs not limited"


def _load(p):
    try:
        return json.load(open(p))
    except (OSError, ValueError):
        return None


def rate_text(name, r):
    files = [f for f in (r.get("files") or []) if not f.get("error")]
    if not files:
        return "–"
    if name == "text":
        b = sum(f.get("bytes") or 0 for f in files)
        s = sum(f.get("read_seconds") or 0 for f in files)
        avg = statistics.mean(f["secs"] for f in files)
        return f"{avg:.0f} s per episode" + (f", {b / 1e6 / s:.0f} MB/s" if b and s else "")
    if name.startswith("ocr"):
        f = files[0]
        if f.get("ocr_seconds") and f.get("duration"):
            ratio = f["ocr_seconds"] / f["duration"] * 3600
            live = f", live app {f['live_ocr_seconds'] / 60:.1f} min" if f.get("live_ocr_seconds") else ""
            return f"{mins(f['ocr_seconds'])} OCR, {ratio / 60:.1f} min per hour of video{live}"
        return "–"
    if name == "listen":
        return f"{statistics.mean(f['secs'] for f in files):.0f} s per title" + \
            (f" (model load {r['extra'].get('model_load_s')} s)" if r.get("extra", {}).get("model_load_s") else "")
    f = files[0]
    return f"{f.get('speed')}× real time, {f.get('out_mb')} MB" if f.get("speed") else "–"


def per_thousand(done):
    out = []
    t = done.get("text")
    good = [f for f in (t or {}).get("files") or [] if not f.get("error")] if t else []
    if good:
        avg = statistics.mean(f["secs"] for f in good)
        out.append(f"- **Text reads:** about {avg * 1000 / 3600:.1f} h per 1,000 episodes ({avg:.0f} s each; "
                   "mostly reading the file from disk, so a NAS's disks set this more than its CPU).")
    for name, label in (("ocr-pgs", "OCR (PGS)"), ("ocr-vobsub", "OCR (VobSub)")):
        r = done.get(name)
        f = next((f for f in (r or {}).get("files") or [] if not f.get("error") and f.get("ocr_seconds")), None)
        if f and f.get("duration"):
            per_h = f["ocr_seconds"] / f["duration"] * 3600
            out.append(f"- **{label}:** {per_h / 60:.1f} min per hour of video → about "
                       f"{per_h * 2 * 1000 / 3600:.0f} h per 1,000 two-hour films that have only image subtitles.")
    r = done.get("listen")
    good = [f for f in (r or {}).get("files") or [] if not f.get("error")]
    if good:
        avg = statistics.mean(f["secs"] for f in good)
        out.append(f"- **Listening:** {avg:.0f} s per title → about {avg * 1000 / 3600:.1f} h per 1,000 titles "
                   "(once per show and track layout, not per episode).")
    return out


def storage(paths, setup):
    out = []
    try:
        size = os.path.getsize(paths.live)
        con = ro(paths.live)
        n = con.execute("SELECT COUNT(*) FROM files WHERE state = 'indexed'").fetchone()[0]
        total = con.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        con.close()
    except (OSError, sqlite3.Error):
        return ["- The copy of the live index couldn't be read."]
    if n:
        out.append(f"- **Dialogue index:** {mb(size)} for {n:,} indexed files ({total:,} looked at) → about "
                   f"{size / n * 1000 / 1024 ** 2:.0f} MB per 1,000 indexed files.")
    raw = setup.get("raw_bytes")
    if raw and n:
        out.append(f"- **Stored raw tracks** (for re-cleaning without re-reading): {mb(raw)} → about "
                   f"{raw / n * 1000 / 1024 ** 2:.0f} MB per 1,000 indexed files.")
    out.append("- **Whisper model** (only with Match subtitles to audio on): about 480 MB.")
    return out


def draft(done, st, setup, worst_job):
    """Draft lines, from what actually ran and passed, saying what wasn't tested."""
    lim = (setup.get("limits") or {}).get("memory")
    swap = (setup.get("limits") or {}).get("swap")
    work = [n for n, *_ in JOBS if n != "probe-idle"]
    label = {"text": "text reads", "ocr-pgs": "OCR (PGS)", "ocr-vobsub": "OCR (VobSub)", "listen": "listening",
             "export-plain": "exports", "export-burn": "burn-in", "gif": "GIFs"}
    ran = {n: done[n] for n in work if n in done and not done[n].get("skipped")}
    if not ran:
        return ["- Nothing ran yet."]
    killed = [n for n, r in ran.items() if r.get("killed") or r.get("oom_note") or r.get("probe_note")]
    failed = [n for n, r in ran.items() if n not in killed and r.get("error")]
    passed = [n for n, r in ran.items() if n not in killed and n not in failed]
    untested = [n for n in work if n not in ran]
    box = f"{mb(lim)}" if lim else "the test's memory (no limit set)"
    swap_t = " with no swap" if swap == 0 else ""
    out = []
    if killed:
        out.append(f"- **Memory:** {box}{swap_t} is not enough: " + ", ".join(label[n] for n in killed)
                   + " ran out or lost a process. Run it again with more (`MEMORY=3g tools/nas_test.sh`) to find "
                   "the minimum.")
    elif passed:
        peak = worst_job["peak"]["anon_shmem"] if worst_job else None
        web = parse_size(setup.get("live_mem"))
        whole = (peak or 0) + (web or 0)
        rec = max(lim or 0, -(-whole * 1.25 // 1024 ** 3) * 1024 ** 3) if peak else lim
        out.append(f"- **Memory:** {box}{swap_t} was enough for " + ", ".join(label[n] for n in passed)
                   + (f" (peak {mb(peak)} in {label.get(worst_job['job'], worst_job['job'])}" if peak else "")
                   + ((f", plus the live container's {mb(web)} at the start for the web server" if web else
                       ", the web server not included") + ")" if peak else "")
                   + (f"; {mb(rec)} recommended (that, plus a quarter, in whole GB, never under the tested "
                      "limit)." if rec else "."))
    if failed:
        out.append("- **Failed (fix or explain before writing Requirements):** "
                   + ", ".join(label[n] for n in failed) + ".")
    if untested:
        out.append("- **Not tested in this run:** " + ", ".join(label[n] for n in untested) + ".")
    loaded = {(ph, k): v for (ph, k), v in st.items() if ph != "idle" and k in ("search", "preview")}
    cpus = setup.get("cpus")
    line = f"- **CPU:** x86-64, {cpus:g} cores or more. " if cpus else "- **CPU:** x86-64. "
    idle_slow = [k for (ph, k), v in st.items() if ph == "idle" and v[4]]
    if idle_slow:
        line += (", ".join(idle_slow) + f" took over {SLOW_REQUEST:.0f} s even with nothing else running "
                 "(on the CPU, no GPU). ")
    if not loaded:
        line += "The page's response under background work wasn't measured."
    elif any(v[4] or v[3] for v in loaded.values()):
        line += ("On this budget the page slowed or failed while background work ran ("
                 + ", ".join(f"{k} under {ph}" for (ph, k), v in sorted(loaded.items()) if v[4] or v[3]) + ").")
    else:
        line += ("Background reading and listening only go slower on a small CPU: every search and preview "
                 f"timed under them finished within {SLOW_REQUEST:.0f} s.")
    out.append(line)
    out.append("- **Storage:** see Storage above for the dialogue index (off by default) per 1,000 files; "
               "the Whisper model adds about 480 MB when listening is on.")
    return out


# ---------- entry ----------

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scratch", default="/scratch")
    ap.add_argument("--only")
    ap.add_argument("--ocr-minutes", type=float, default=20)
    ap.add_argument("--fresh", action="store_true")
    ap.add_argument("--pick-only", action="store_true")
    ap.add_argument("--report-only", action="store_true")
    ap.add_argument("--job", help=argparse.SUPPRESS)
    ap.add_argument("--probe", help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.job or args.probe:
        paths = Paths(args.scratch)
        paths.env()
        app_imports()
        if args.job:
            run_job(args.job, paths)
        else:
            probe_loop(paths, args.probe)
        return
    try:
        main_run(args)
    except SystemExit as e:
        if isinstance(e.code, str):
            log(f"stopped: {e.code}", Paths(args.scratch).run_log)
        raise
    except Exception as e:
        log(f"failed: {_err(e)}", Paths(args.scratch).run_log)
        raise


if __name__ == "__main__":
    main()
