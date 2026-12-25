#!/usr/bin/env python3
"""Speed and size numbers from the real library.

Read-only: the live index is opened read-only, nothing is written to it,
no copy is made. Safe while the app and its worker run.

  docker exec media-clips python3 /app/tools/library_measure.py

What it measures:
  1. Search time: 2-letter, common-word and phrase searches, each run twice
     (first and repeat), and how many lines a 2-letter prefix touches.
  2. Word list behind typo fixes (vocab): how many words, how long the scan
     takes, how long one typo suggestion takes.
  3. Audio probe per Clip open: ffprobe on the library's biggest file, twice.
  4. Whether the reverse proxy compresses the page files, when PUBLIC_URL is
     set. Prints the curl to run on the host if it can't reach it.
  5. Storage for the README: index and stored-track sizes against the
     library's size, and stored-track files with no index row.
  6. Stored subtitle copies holding a control character (a NUL from the
     track's header can make burn-in draw nothing). Reads every stored
     copy, a few minutes on a big library.

Prints as it goes and saves everything to /config/library-measure.json.
Options: --db PATH  --raw DIR  --out PATH  --skip-vocab (the scan reads every line)
--steps 3,5 (only those steps)
"""
import argparse
import gzip
import hashlib
import json
import lzma
import re
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.request

sys.path.insert(0, "/app")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
p.add_argument("--db", default=os.environ.get("INDEX_DB", "/config/dialogue-index.db"))
p.add_argument("--raw", default=os.environ.get("DIALOGUE_RAW_DIR", "/config/dialogue-raw"))
p.add_argument("--out", default="/config/library-measure.json")
p.add_argument("--skip-vocab", action="store_true")
p.add_argument("--steps", default="1,2,3,4,5,6", help="which steps to run, e.g. 3,5")
a = p.parse_args()
STEPS = {x.strip() for x in a.steps.split(",")}

MB = 1e6
res = {"when": time.strftime("%Y-%m-%d %H:%M")}


def say(*x):
    print(*x, flush=True)


def save():
    try:
        with open(a.out, "w") as f:
            json.dump(res, f, indent=1)
    except OSError as e:
        say(f"   (couldn't save {a.out}: {e})")


def ro():
    """The live index, read-only (no migration, no writes)."""
    return sqlite3.connect(f"file:{a.db}?mode=ro", uri=True, timeout=10, check_same_thread=False)


def dir_size(path):
    n = 0
    for root, _, names in os.walk(path):
        for x in names:
            try:
                n += os.path.getsize(os.path.join(root, x))
            except OSError:
                pass
    return n


def step(name, fn):
    """One measurement; a failure is reported and the rest still runs."""
    if name.split("/")[0] not in STEPS:
        return
    say(f"\n{name}")
    try:
        fn()
    except Exception as e:
        res.setdefault("errors", {})[name] = f"{type(e).__name__}: {e}"
        say(f"   failed: {type(e).__name__}: {e}")
    save()


# ---- 1. search time ---------------------------------------------------------
def search_time():
    import search as SR
    con = ro()
    out = {}
    for q in ["th", "yo", "the", "you know", "i have no idea", "somthing"]:
        times = []
        for _ in range(2):
            t = time.perf_counter()
            hits = SR.find(con, q)
            times.append(round((time.perf_counter() - t) * 1000))
        out[q] = {"first_ms": times[0], "repeat_ms": times[1], "hits": len(hits)}
        say(f"   {q!r:22} first {times[0]:>6,} ms, repeat {times[1]:>6,} ms, {len(hits):,} results")
    n = con.execute("SELECT count(*) FROM lines_fts WHERE lines_fts MATCH '\"th\" *'").fetchone()[0]
    total = con.execute("SELECT count(*) FROM lines").fetchone()[0]
    out["th_prefix_lines"], out["all_lines"] = n, total
    say(f"   'th' prefix touches {n:,} of {total:,} lines ({n / max(total, 1):.0%})")
    con.close()
    res["search"] = out


# ---- 2. word list -------------------------------------------------------------
def word_list():
    import vocab
    v = vocab.Vocab()
    v.open_index = ro
    t = time.time()
    v._scan()
    scan_s = round(time.time() - t)
    sugg = {}
    for w in ["somthing", "becuase", "probly", "wierd"]:
        t = time.perf_counter()
        s = v.suggest(w)
        sugg[w] = {"ms": round((time.perf_counter() - t) * 1000), "to": s}
    res["vocab"] = {"words": len(v.counts), "scan_s": scan_s, "suggest": sugg}
    say(f"   {len(v.counts):,} words, scanned in {scan_s} s (more than about 1,000,000 makes typo fixes slow)")
    for w, r in sugg.items():
        say(f"   suggest({w!r}) -> {r['to']!r} in {r['ms']} ms")


# ---- 3. audio probe -----------------------------------------------------------
_SIZES = {}


def sizes():
    """{path: bytes on disk} for every indexed file (the index's own bytes
    column is only filled for a few files, so the disk is asked)."""
    if not _SIZES:
        con = ro()
        for (pth,) in con.execute("SELECT DISTINCT path FROM files"):
            try:
                _SIZES[pth] = os.path.getsize(pth)
            except OSError:
                pass
        con.close()
    return _SIZES


def probe_time():
    sz = sizes()
    path = max(sz, key=sz.get) if sz else None
    if not path:
        say("   no indexed file found on disk")
        return
    times = []
    for _ in range(2):
        t = time.perf_counter()
        subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                        "stream=index,codec_name,channels", "-of", "json", path],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300)
        times.append(round((time.perf_counter() - t) * 1000))
    size = os.path.getsize(path)
    res["probe"] = {"file": os.path.basename(path), "gb": round(size / 1e9, 1),
                    "first_ms": times[0], "repeat_ms": times[1]}
    say(f"   {os.path.basename(path)} ({size / 1e9:.1f} GB): first {times[0]:,} ms, repeat {times[1]:,} ms "
        "(each Clip open probes twice)")


# ---- 4. proxy compression -----------------------------------------------------
def proxy_gzip():
    base = os.environ.get("PUBLIC_URL", "").rstrip("/")
    curl = "curl -s -o /dev/null -w '%{size_download}\\n' -H 'Accept-Encoding: gzip' https://<your host>/app.css"
    if not base:
        say(f"   PUBLIC_URL isn't set. On the host: {curl}")
        res["proxy"] = {"skipped": "no PUBLIC_URL"}
        return
    local = os.path.getsize("/app/static/app.css") if os.path.exists("/app/static/app.css") else None
    req = urllib.request.Request(base + "/app.css", headers={"Accept-Encoding": "gzip"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            body, enc = r.read(), r.headers.get("Content-Encoding") or "none"
    except Exception as e:
        say(f"   couldn't reach {base} from inside the container ({e}). On the host: {curl.replace('https://<your host>', base)}")
        res["proxy"] = {"error": str(e)}
        return
    res["proxy"] = {"encoding": enc, "bytes_sent": len(body), "file_bytes": local}
    verdict = "compressed" if enc != "none" else "NOT compressed"
    say(f"   app.css: {len(body):,} bytes sent of {f'{local:,}' if local else '?'} on disk, Content-Encoding {enc}: {verdict}")


# ---- 5. storage ---------------------------------------------------------------
def storage():
    con = ro()
    lib = (sum(sizes().values()), len(sizes()))
    states = dict(con.execute("SELECT state, count(DISTINCT path) FROM files GROUP BY state").fetchall())
    lines = con.execute("SELECT count(*) FROM lines").fetchone()[0]
    keys = {hashlib.sha1(f"{pth}\0{m}".encode()).hexdigest() for pth, m in
            con.execute("SELECT DISTINCT path, mtime_ns FROM files")}
    con.close()
    idx = sum(os.path.getsize(a.db + s) for s in ("", "-wal") if os.path.exists(a.db + s))
    raw_files = []
    for root, _, names in os.walk(a.raw):
        raw_files += [os.path.join(root, n) for n in names if n.endswith((".json.xz", ".json.gz"))]
    raw = sum(os.path.getsize(f) for f in raw_files)
    orph = [f for f in raw_files if os.path.basename(f)[:40] not in keys]
    lib_bytes, lib_files = lib[0] or 0, lib[1] or 0
    tb = lib_bytes / 1e12
    free = shutil.disk_usage(os.path.dirname(a.db)).free
    res["storage"] = {
        "library_tb": round(tb, 2), "library_files": lib_files, "files_by_state": states, "lines": lines,
        "index_mb": round(idx / MB), "raw_mb": round(raw / MB), "raw_files": len(raw_files),
        "orphans": len(orph), "orphans_mb": round(sum(os.path.getsize(f) for f in orph) / MB),
        "mb_per_tb": round((idx + raw) / MB / tb) if tb else None,
        "config_free_gb": round(free / 1e9, 1),
    }
    s = res["storage"]
    say(f"   library: {s['library_tb']} TB in {lib_files:,} files ({states}), {lines:,} lines")
    say(f"   index {s['index_mb']:,} MB + stored tracks {s['raw_mb']:,} MB ({len(raw_files):,} files)")
    if tb:
        say(f"   README ratio: about {s['mb_per_tb']:,} MB of /config per TB of library "
            f"({(idx + raw) / lib_bytes:.2%})")
    say(f"   stored-track files with no index row: {s['orphans']:,} ({s['orphans_mb']:,} MB)"
        + ("  <- nearly all: the keys differ in form, not real orphans" if raw_files and len(orph) > 0.9 * len(raw_files) else ""))
    say(f"   free beside /config: {s['config_free_gb']} GB")


# ---- 6. stored copies with a control character -------------------------------
def junk_copies():
    junk = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
    files = tracks = bad_files = bad_tracks = unreadable = 0
    shows, examples = {}, []
    for root, _, names in os.walk(a.raw):
        for n in names:
            opener = lzma.open if n.endswith(".json.xz") else gzip.open if n.endswith(".json.gz") else None
            if not opener:
                continue
            try:
                with opener(os.path.join(root, n), "rt", encoding="utf-8") as f:
                    rec = json.load(f)
            except Exception:
                unreadable += 1
                continue
            files += 1
            hit = [k for k, v in (rec.get("tracks") or {}).items() if isinstance(v, str) and junk.search(v)]
            tracks += len(rec.get("tracks") or {})
            if hit:
                bad_files += 1
                bad_tracks += len(hit)
                src = rec.get("src") or n
                top = os.path.basename(os.path.dirname(os.path.dirname(src))) or os.path.basename(src)
                shows[top] = shows.get(top, 0) + 1
                if len(examples) < 5:
                    examples.append(os.path.basename(src))
            if files % 5000 == 0:
                say(f"   ... {files:,} copies read")
    top = sorted(shows.items(), key=lambda kv: -kv[1])[:15]
    res["junk_copies"] = {"files": files, "tracks": tracks, "bad_files": bad_files, "bad_tracks": bad_tracks,
                          "unreadable": unreadable, "by_folder": top, "examples": examples}
    say(f"   {bad_files:,} of {files:,} files ({bad_tracks:,} of {tracks:,} tracks) hold a control character"
        + (f"; {unreadable} copies unreadable" if unreadable else ""))
    for name, k in top:
        say(f"   {k:>5}  {name}")
    if examples:
        say("   e.g. " + "; ".join(examples))


if not os.path.exists(a.db):
    sys.exit(f"No index at {a.db}")
say(f"Index {a.db} (read-only). Results also go to {a.out}")
step("1/6 Search time", search_time)
if a.skip_vocab or "2" not in STEPS:
    say("\n2/6 Word list: skipped")
else:
    step("2/6 Word list behind typo fixes (scans every line, a minute or two)", word_list)
step("3/6 Audio probe on the biggest file", probe_time)
step("4/6 Proxy compression", proxy_gzip)
step("5/6 Storage for the README, and orphaned stored tracks", storage)
step("6/6 Stored subtitle copies with a control character (reads every copy)", junk_copies)
say(f"\nDone. Saved {a.out}.")
