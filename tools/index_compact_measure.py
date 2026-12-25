#!/usr/bin/env python3
"""Measure what tidying and compacting the dialogue index would save, on a COPY.

The live index is never touched.

  docker exec media-clips python3 /app/tools/index_compact_measure.py

What it does, in order:
  1. Checks the work folder (default /config/compact-test) has room: about
     3x the index's size (the copy, VACUUM's temp copy, and its WAL).
  2. Copies the index with SQLite's backup API in one step (consistent, WAL
     included). The worker can keep running: a WAL reader doesn't block it.
  3. Picks sample searches from the copy's own words and records their results.
  4. FTS5 'optimize': time, and the search index's size before/after.
  5. VACUUM with its temp files in the work folder: time, the file's
     size before/after, and the peak extra space it needed.
  6. Runs the same searches again: they must give identical results.
  7. gzip vs xz on a sample of the stored raw tracks.
  8. Prints a summary and writes it to <work>/result.json, then deletes the
     copy (--keep leaves it).

Options: --db PATH  --work DIR  --raw DIR  --samples N  --raw-samples N  --keep
"""
import argparse
import gzip
import json
import lzma
import os
import random
import shutil
import signal
import sys
import threading
import time

p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
p.add_argument("--db", default=os.environ.get("INDEX_DB", "/config/dialogue-index.db"))
p.add_argument("--work", default="/config/compact-test")
p.add_argument("--raw", default=os.environ.get("DIALOGUE_RAW_DIR", "/config/dialogue-raw"))
p.add_argument("--samples", type=int, default=60, help="sample searches (default 60)")
p.add_argument("--raw-samples", type=int, default=500, help="raw track files for gzip vs xz (default 500)")
p.add_argument("--keep", action="store_true", help="keep the copy afterwards")
a = p.parse_args()

TMP = os.path.join(a.work, "sqltmp")
os.makedirs(TMP, exist_ok=True)
# SQLite reads its temp folder from the environment once, at its first use:
# set it before sqlite3 opens anything.
os.environ["SQLITE_TMPDIR"] = TMP
import sqlite3  # noqa: E402

COPY = os.path.join(a.work, "idx-copy.db")
MB = 1e6


def say(*x):
    print(*x, flush=True)


def files_size(path):
    return sum(os.path.getsize(path + s) for s in ("", "-wal", "-shm") if os.path.exists(path + s))


def pages(con):
    ps = con.execute("PRAGMA page_size").fetchone()[0]
    pc = con.execute("PRAGMA page_count").fetchone()[0]
    fl = con.execute("PRAGMA freelist_count").fetchone()[0]
    return ps, pc, fl


def fts_bytes(con):
    try:  # dbstat counts whole pages; not every SQLite build has it
        r = con.execute("SELECT sum(pgsize) FROM dbstat WHERE name = 'lines_fts_data'").fetchone()[0]
        if r:
            return r
    except sqlite3.Error:
        pass
    return con.execute("SELECT sum(length(block)) FROM lines_fts_data").fetchone()[0] or 0


def run_searches(con, qs):
    out = []
    for q in qs:
        rows = con.execute("SELECT rowid FROM lines_fts WHERE lines_fts MATCH ? ORDER BY rowid", (q,)).fetchall()
        out.append([r[0] for r in rows])
    return out


class Peak:
    """Polls the work disk's free space while a step runs: the peak extra
    space is the most it went down. (Summing the folder would miss VACUUM's
    temp copy, which SQLite deletes as soon as it opens it: half the real
    figure.)"""
    def __init__(self):
        self.peak = 0
        self._stop = threading.Event()

    def __enter__(self):
        start = shutil.disk_usage(a.work).free

        def loop():
            while not self._stop.is_set():
                self.peak = max(self.peak, start - shutil.disk_usage(a.work).free)
                self._stop.wait(0.1)
        self._t = threading.Thread(target=loop, daemon=True)
        self._t.start()
        return self

    def __exit__(self, *e):
        self._stop.set()
        self._t.join()


if not os.path.exists(a.db):
    sys.exit(f"No index at {a.db}")
if os.path.exists(COPY):
    sys.exit(f"{COPY} already exists: delete it (and its -wal/-shm) or pick another --work")

src_size = files_size(a.db)
free = shutil.disk_usage(a.work).free
say(f"Index: {a.db}, {src_size / MB:,.0f} MB. Free in {a.work}: {free / MB:,.0f} MB")
if free < 3 * src_size:
    sys.exit(f"Not enough room: needs about {3 * src_size / MB:,.0f} MB free in {a.work}")

res = {"db": a.db, "db_mb": round(src_size / MB)}
# A container stop mid-run: clean up the copy too (finally doesn't run on SIGTERM).
signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
try:
    say("1/5 Copying (backup API) ...")
    t = time.time()
    src = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    dst = sqlite3.connect(COPY)
    src.backup(dst)                 # one step: a stepped backup restarts on every write to the live index
    src.close()
    dst.execute("PRAGMA journal_mode = WAL")
    res["copy_s"] = round(time.time() - t, 1)
    con = dst

    ps, pc, fl = pages(con)
    n_lines = con.execute("SELECT max(id) FROM lines").fetchone()[0] or 0
    res["before"] = {"file_mb": round(pc * ps / MB), "free_mb": round(fl * ps / MB),
                     "fts_mb": round(fts_bytes(con) / MB)}
    say(f"   copied in {res['copy_s']} s: {pc * ps / MB:,.0f} MB, {fl * ps / MB:,.0f} MB of it free pages, "
        f"search index {res['before']['fts_mb']:,} MB")

    say("2/5 Picking sample searches ...")
    rnd = random.Random(1)
    qs = []
    tries = 0
    while len(qs) < a.samples and n_lines and tries < a.samples * 20:
        tries += 1
        r = con.execute("SELECT plain FROM lines WHERE id = ?", (rnd.randint(1, n_lines),)).fetchone()
        ws = [w for w in (r[0] or "").split() if w.isalnum()] if r else []
        if len(ws) < 2:
            continue
        kind = len(qs) % 3
        if kind == 0:
            qs.append('"' + ws[rnd.randrange(len(ws))] + '"')                 # one word
        elif kind == 1:
            i = rnd.randrange(len(ws) - 1)
            qs.append('"' + ws[i] + " " + ws[i + 1] + '"')                    # a phrase
        else:
            w = ws[rnd.randrange(len(ws))]
            qs.append('"' + w[:3] + '"*' if len(w) >= 3 else '"' + w + '"')    # a prefix
    before = run_searches(con, qs)
    say(f"   {len(qs)} searches, {sum(map(len, before)):,} hits in all")

    say("3/5 FTS optimize ...")
    t = time.time()
    with Peak() as pk:
        con.execute("INSERT INTO lines_fts (lines_fts) VALUES ('optimize')")
        con.commit()
    res["optimize_s"] = round(time.time() - t, 1)
    res["optimize_peak_extra_mb"] = round(pk.peak / MB)
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    ps, pc, fl = pages(con)
    res["after_optimize"] = {"file_mb": round(pc * ps / MB), "free_mb": round(fl * ps / MB),
                             "fts_mb": round(fts_bytes(con) / MB)}
    say(f"   {res['optimize_s']} s; search index {res['before']['fts_mb']:,} -> "
        f"{res['after_optimize']['fts_mb']:,} MB; free pages now {res['after_optimize']['free_mb']:,} MB")

    say("4/5 VACUUM, temp files in the work folder ...")
    t = time.time()
    with Peak() as pk:
        con.execute("VACUUM")
    res["vacuum_s"] = round(time.time() - t, 1)
    res["vacuum_peak_extra_mb"] = round(pk.peak / MB)
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    ps, pc, fl = pages(con)
    res["after_vacuum"] = {"file_mb": round(files_size(COPY) / MB), "free_mb": round(fl * ps / MB)}
    say(f"   {res['vacuum_s']} s; file {res['before']['file_mb']:,} -> {res['after_vacuum']['file_mb']:,} MB; "
        f"peak extra space {res['vacuum_peak_extra_mb']:,} MB")

    after = run_searches(con, qs)
    same = sum(1 for x, y in zip(before, after) if x == y)
    res["searches_same"] = f"{same} of {len(qs)}"
    say(f"   searches identical after both steps: {same} of {len(qs)}")
    con.close()

    say("5/5 gzip vs xz on stored raw tracks ...")
    fs = []
    for root, _, names in os.walk(a.raw):
        fs += [os.path.join(root, n) for n in names if n.endswith(".json.gz")]   # gzip copies (before xz)
    if fs:
        sample = rnd.sample(fs, min(a.raw_samples, len(fs)))
        gz = xz = 0
        t = time.time()
        for f in sample:
            with open(f, "rb") as fh:
                blob = fh.read()
            gz += len(blob)
            xz += len(lzma.compress(gzip.decompress(blob), preset=6))
        k = len(sample)
        all_gz = sum(os.path.getsize(f) for f in fs)
        res["raw"] = {"files": len(fs), "all_mb": round(all_gz / MB), "sampled": k,
                      "gzip_kb_per_file": round(gz / k / 1e3, 1), "xz_kb_per_file": round(xz / k / 1e3, 1),
                      "xz_saves": f"{1 - xz / gz:.0%}", "xz_s_per_file": round((time.time() - t) / k, 3),
                      "est_saved_mb": round(all_gz * (1 - xz / gz) / MB)}
        r = res["raw"]
        say(f"   {len(fs):,} files, {r['all_mb']:,} MB; gzip {r['gzip_kb_per_file']} KB/file, "
            f"xz {r['xz_kb_per_file']} KB/file ({r['xz_saves']} less, about {r['est_saved_mb']:,} MB in all)")
    else:
        say(f"   no raw track files under {a.raw}")
finally:
    if not a.keep:
        for s in ("", "-wal", "-shm", "-journal"):
            if os.path.exists(COPY + s):
                os.remove(COPY + s)
        shutil.rmtree(TMP, ignore_errors=True)

with open(os.path.join(a.work, "result.json"), "w") as fh:
    json.dump(res, fh, indent=1)
say(f"\nSaved {os.path.join(a.work, 'result.json')}")
say(json.dumps(res, indent=1))
