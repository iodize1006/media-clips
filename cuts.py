"""cuts.py - shot cuts in the source.

Three users, all reading the same cached scan (window), so they can't
disagree: the Clip screen's Refine bar snaps a dragged edge to nearby cuts
(GET /api/cuts; spec/clip-screen.md -> Snap points), a GIF's Preview loops
between the edges the export will use, and the GIF export moves an edge
that sits just past a cut onto it (gif.snap_edges).

ffmpeg's scdet filter scores how much each frame differs from the one
before; a score over SCENE_THRESHOLD is a cut, reported at the new shot's
first frame. Frames are shrunk to 160 px first: the score needs no detail.

Scans are kept: in memory for the moment, and in media-clips.db (table
cut_chunks) for good, a CHUNK of one file per row, keyed by
the file's path, size and modified time, so a stretch anyone has opened is
never read again, even after a rebuild. A new rip is a new file (size or
time differ): its old rows are dropped and it's scanned fresh, since a
different rip can sit at different times. Rows for files that are gone are
pruned once a day in the background (not when their folder or most files
look gone: a pool not mounted yet). SCAN_VERSION in the key: changing how cuts are found
(threshold, size) starts over.

Scans decode on the GPU (VA-API, as previews and stills) when
clipper.hw_decode_why_not allows, shrinking there (at most 8x, the rest on
the CPU); a failure tries once more on the CPU and keeps that file's scans
on the CPU (only its scans: previews and exports keep the GPU).

Times are on the app's clock, the one Start, End and ffmpeg's -ss use:
seconds from the file's start time (a file whose timestamps begin at
2.8 s has its first frame at 0). After `-ss ss` timestamps restart at 0,
so ss is added back (origin). Not the file's raw timestamps: adding its
start time puts every cut and preview frame 2.8 s late on such a file (the
GIF loop wraps early, snaps land on nothing).
"""
import functools
import json
import logging
import os
import sqlite3
import subprocess
import threading
import time
from collections import OrderedDict

SCENE_THRESHOLD = 10    # scdet's score (0-100) for a cut; its default
CHUNK = 10.0            # the Refine bar's scans are cached in chunks of this many seconds
LEAD = 0.2              # each read starts this early: its first frame has nothing to compare with
MAX_SPAN = 40.0         # one request scans at most this much
CACHE_CHUNKS = 3000     # in memory, in front of the database: several films' worth
SCAN_VERSION = f"scdet{SCENE_THRESHOLD}@160"   # stored with each row; a change starts over
TS_EXTS = (".ts", ".m2ts", ".mts")


def _version(src):
    """SCAN_VERSION for this file. TS files have their own version: rows
    stored for them under the plain one were read without the keyframe lead
    and miss cuts at each read's start, so they are never used and the file
    is scanned again; every other file keeps its scans."""
    return SCAN_VERSION + ("+ts2" if own_clock(src) else "")
PRUNE_EVERY = 86400     # seconds between sweeps for rows of files that are gone
GPU_SHRINK = 8          # the most the GPU shrinks a scan in one step
GPU_TIMEOUT = 20        # a 10 s chunk at 160 px takes a second or two; a hung GPU mustn't hold the queue

log = logging.getLogger("uvicorn.error")
_cache = OrderedDict()      # (path, (size, mtime), chunk index) -> [cut times]
_cache_lock = threading.Lock()
_scan = threading.Semaphore(1)   # one scan at a time on the whole server: it's a full decode


@functools.lru_cache(maxsize=512)
def _starts_cached(path, mtime):
    def probe(entries, sel=()):
        r = subprocess.run(["ffprobe", "-v", "error", *sel, "-show_entries", entries,
                            "-of", "default=nw=1:nk=1", path], capture_output=True, text=True, errors="replace", timeout=30)
        if r.returncode != 0:
            raise subprocess.SubprocessError(r.stderr.strip()[-200:])
        v = (r.stdout.strip().splitlines() or ["0"])[0]
        return float(v) if v not in ("", "N/A") else 0.0
    return probe("format=start_time"), probe("stream=start_time", ["-select_streams", "V:0"])


def _starts(path, mtime):
    """(the file's start time, its first video stream's), seconds. A failed
    probe (a drive spinning up) isn't cached: the next call tries again."""
    try:
        return _starts_cached(path, mtime)
    except (OSError, subprocess.SubprocessError, ValueError):
        return 0.0, 0.0


def _mtime(src):
    try:
        return os.path.getmtime(src)
    except OSError:
        return 0


def origin(src, ss):
    """What to add to timestamps after `-ss ss -i src` to get the app's clock."""
    return ss


def video_start(src):
    """The first video frame's time on the app's clock (its own start less
    the file's): frame k is at video_start + k / fps, which the GIF's frame
    picking counts from (gif.grid_chain). Without it, 48 kHz AAC starting
    21 ms before the video puts every frame on the rounding edge of the
    count and the picks come out 1-2-4 frames apart."""
    f, v = _starts(src, _mtime(src))
    return v - f


@functools.lru_cache(maxsize=512)
def _format_cached(path, mtime):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=format_name", "-of", "default=nw=1:nk=1",
                        path], capture_output=True, text=True, errors="replace", timeout=30)
    if r.returncode != 0:
        raise subprocess.SubprocessError(r.stderr.strip()[-200:])
    out = r.stdout if isinstance(r.stdout, str) else ""      # (a mocked run in tests)
    return set((out.strip() or "").split(","))


def _formats(src):
    """The file's container names (ffprobe's format_name), set(); a failed
    probe isn't cached."""
    try:
        return _format_cached(src, _mtime(src))
    except (OSError, subprocess.SubprocessError):
        return set()


def own_clock(src):
    """True for MPEG-TS / M2TS files: their picture-only reads keep the
    file's own timestamps (read_args) and shift converts from those.
    ffmpeg's timestamps after `-ss ss` on a TS read that maps only the
    video come out start_time seconds off (1.46 s on a test file, ffmpeg
    6.1), which would put cuts, GIF frames and GIF previews that far off;
    with -copyts the times are the file's own, whatever the ffmpeg version
    does with the seek. By container, not file name: a TS can be named
    .mpg, and the keyframe lead goes by container too. MPEG program streams
    count as well (0.42 s off the same way)."""
    return bool(_formats(src) & {"mpegts", "mpeg"}) or str(src).lower().endswith(TS_EXTS)


def read_args(src):
    """Input options a read using shift needs (["-copyts"] on TS)."""
    return ["-copyts"] if own_clock(src) else []


def shift(src, ss):
    """The filter that puts a read seeked to ss back on the app's clock.
    On TS (own_clock) the read keeps the file's timestamps, so the file's
    start time comes off instead."""
    if own_clock(src):
        return f"setpts=PTS-{_starts(src, _mtime(src))[0]:.4f}/TB"
    return f"setpts=PTS+{origin(src, ss):.4f}/TB"


def scene_filters(src, ss, out="-", small=True):
    """Filters that print each cut's source time (lavfi.scd.time) to out, for
    a read of src seeked to ss; the timestamps stay in source seconds after
    them. small: shrink first; the GIF preview passes its own 360p frames."""
    return ([shift(src, ss)] + (["scale=160:-2"] if small else [])
            + [f"scdet=threshold={SCENE_THRESHOLD}", f"metadata=mode=print:key=lavfi.scd.time:file={out}"])


# ---------- from detections to boundaries ----------
# scdet fires on any sudden whole-picture change. Two kinds aren't edits:
# a flash or impact frame (two detections a frame or two apart: into it and
# out of it), and full-frame limited animation (some anime: a new drawing
# every 3-4 frames, each one a detection, evenly spaced). Real fast
# cutting (0.2-0.5 s shots) is uneven and stays. Stored scans
# keep the raw detections; this runs on the way out, so tuning it never
# means scanning again. Check a file with tools/cut_gaps.py.
BURST = 0.15            # detections this close are one boundary (a flash, an impact frame)
BURST_SPAN = 0.3        # ...up to this long; past it, a new boundary starts
RUN_GAP = (0.09, 0.23)  # spacing of drawings on 3s-5s at 24-30 fps
RUN_EVEN = 1.5          # the run's gaps within this ratio of each other: steady, not edited
RUN_MIN = 4             # this many evenly spaced detections in a row are animation timing


def steady_runs(ts):
    """[(i, j), ...]: index ranges of sorted detections that are a steady
    run (RUN_MIN or more in a row, spaced RUN_GAP, gaps even within RUN_EVEN)."""
    runs, i = [], 0
    while i < len(ts):
        j, lo, hi = i, None, None
        while j + 1 < len(ts):
            g = ts[j + 1] - ts[j]
            nlo, nhi = min(lo or g, g), max(hi or g, g)
            if not (RUN_GAP[0] <= g <= RUN_GAP[1] and nhi <= RUN_EVEN * nlo):
                break
            j, lo, hi = j + 1, nlo, nhi
        if j - i + 1 >= RUN_MIN:
            runs.append((i, j))
            i = j + 1
        else:
            i += 1
    return runs


def boundaries(cuts):
    """[(first, last), ...] from sorted detections: a steady run (RUN_MIN or
    more, spaced RUN_GAP, even within RUN_EVEN) keeps only its first and
    last; then detections within BURST of each other merge into one
    boundary (End stops before its first, Start comes in after its last)."""
    ts = sorted(cuts)
    keep, i = [], 0
    for a, b in steady_runs(ts) + [(len(ts), len(ts))]:
        keep += ts[i:a]
        if a < len(ts):
            keep += [ts[a], ts[b]]
        i = b + 1
    out = []
    for t in keep:
        if out and t - out[-1][1] < BURST and t - out[-1][0] <= BURST_SPAN:
            out[-1] = (out[-1][0], t)
        else:
            out.append((t, t))
    return out


def parse_cuts(text):
    """Cut times from scene_filters' output, sorted."""
    out = []
    for line in (text or "").splitlines():
        k, _, v = line.strip().partition("=")
        if k == "lavfi.scd.time":
            try:
                out.append(round(float(v), 3))
            except ValueError:
                pass
    return sorted(set(out))


def _gpu_why_not(item):
    """'' when this scan should decode on the GPU, else why not."""
    try:
        import clipper as c
        return c.hw_decode_why_not(item)
    except Exception as e:          # a test's bare item, settings unavailable: the CPU
        return str(e) or "unavailable"


def _scan_cmd(item, a, b, prefix, hw):
    dv_strip = (["-bsf:v", "filter_units=remove_types=62|63"]
                if item.dovi and str(item.dovi.get("dv_profile")) == "7" else [])
    # A TS source: read from the keyframe before a (clipper.keyframe_lead),
    # else the read's first frame may already be the next shot and a cut
    # there isn't found; scene_filters keeps the times on the app's
    # clock and _run_scan keeps only cuts from a on.
    import clipper as c
    a_in = a - c.keyframe_lead(item, a)
    vf = scene_filters(item.src, a_in)
    hw_in = []
    if hw:
        import clipper as c
        sw, sh = item.size
        # Shrunk on the GPU at most 8x (4K -> 480 px; 24x in one step may be
        # past what the driver takes), downloaded, then to 160 px on
        # the CPU, cheap at that size.
        gw = max(160, -(-sw // GPU_SHRINK) + 1) // 2 * 2
        gh = max(2, int(round(gw * sh / sw / 2)) * 2)
        hw_in = c.hw_input_args()
        head, *rest = scene_filters(item.src, a_in)
        vf = [head, *c.hw_scale(item, gw, gh), "format=yuv420p", *rest]
    return [*prefix, "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-nostats", *dv_strip, *hw_in,
            *read_args(item.src), "-ss", f"{a_in:.3f}", "-t", f"{b - a_in:.3f}", "-i", item.src,
            "-map", "0:V:0", "-vf", ",".join(vf), "-an", "-sn", "-f", "null", "-"]


def find_cuts(item, a, b, timeout=60, prefix=(), on_proc=None):
    """Shot cuts between source times a and b (seconds); None on any
    trouble (so a failed scan isn't cached as "no cuts").
    The first frame read has nothing to compare against, so a cut right at
    a isn't seen; callers start early (LEAD)."""
    a = max(0.0, a)
    if b <= a:
        return []
    if not _gpu_why_not(item) and not getattr(item, "scan_gpu_failed", False):
        got = _run_scan(item, a, b, min(timeout, GPU_TIMEOUT), _scan_cmd(item, a, b, prefix, hw=True), on_proc)
        if isinstance(got, list):
            return got
        if got == "killed":
            return None          # stopped from outside (Cancel, a newer ask): no CPU retry
        # This file's scans go to the CPU from now on; previews, exports and
        # stills keep the GPU (a scan's small scale isn't proof the GPU fails
        # them).
        item.scan_gpu_failed = True
        log.warning("cuts: GPU scan of %s failed, retrying on the CPU", os.path.basename(item.src))
    got = _run_scan(item, a, b, timeout, _scan_cmd(item, a, b, prefix, hw=False), on_proc)
    return got if isinstance(got, list) else None


def _run_scan(item, a, b, timeout, cmd, on_proc):
    """The cuts, or None on failure, or "killed" when stopped from outside."""
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace",
                                start_new_session=True)
        if on_proc:
            on_proc(proc)        # so Cancel export can stop it
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
        if proc.returncode != 0:
            import clipper as c
            if proc.returncode < 0 and not c.crashed(proc.returncode):
                return "killed"
            raise subprocess.SubprocessError((err or "").strip()[-200:] or f"exit {proc.returncode}")
        return [t for t in parse_cuts(out) if a <= t <= b]
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("cuts: scan %.1f-%.1f of %s failed: %s", a, b, os.path.basename(item.src), e)
        return None


_db_ready = False
_db_broken = False             # set after a failure: cuts still work, from memory, with one warning
_last_prune = time.time()      # the first sweep a day after start, not at every rebuild (mounts may lag)
_prune_lock = threading.Lock()


def _db_failed(what, e):
    global _db_broken
    if not _db_broken:
        log.warning("cuts: %s failed, keeping scans in memory only until restart: %s", what, e)
    _db_broken = True


def _connect():
    global _db_ready
    import settings as S
    if _db_broken:
        raise sqlite3.OperationalError("saved scans off after an earlier failure")
    con = sqlite3.connect(S.DB_PATH, timeout=5)
    if not _db_ready:
        con.execute("""CREATE TABLE IF NOT EXISTS cut_chunks (
            path    TEXT NOT NULL,
            chunk   INTEGER NOT NULL,
            size    INTEGER NOT NULL,
            mtime   REAL NOT NULL,
            version TEXT NOT NULL,
            cuts    TEXT NOT NULL,
            scanned REAL NOT NULL,
            PRIMARY KEY (path, chunk))""")
        con.commit()
        _db_ready = True
    return con


def _file_key(src):
    """(size, mtime) of the file as it is now, or None if it can't be read."""
    try:
        st = os.stat(src)
        return st.st_size, round(st.st_mtime, 3)
    except OSError:
        return None


def _stored(src, fk, ks):
    """{chunk: [cuts]} saved for this version of the file, among chunks ks."""
    if not fk or not ks:
        return {}
    try:
        con = _connect()
        try:
            rows = con.execute(f"SELECT chunk, cuts FROM cut_chunks WHERE path = ? AND size = ? AND mtime = ?"
                               f" AND version = ? AND chunk IN ({','.join('?' * len(ks))})",
                               (src, fk[0], fk[1], _version(src), *ks)).fetchall()
        finally:
            con.close()
        return {k: json.loads(v) for k, v in rows}
    except (sqlite3.Error, ValueError) as e:
        _db_failed("reading saved scans", e)
        return {}


def _store(src, fk, k, found):
    """Save a chunk's cuts; drop rows from an older version of the file."""
    global _last_prune
    if not fk:
        return
    try:
        con = _connect()
        try:
            con.execute("DELETE FROM cut_chunks WHERE path = ? AND (size != ? OR mtime != ? OR version != ?)",
                        (src, fk[0], fk[1], _version(src)))
            con.execute("INSERT OR REPLACE INTO cut_chunks VALUES (?,?,?,?,?,?,?)",
                        (src, k, fk[0], fk[1], _version(src), json.dumps(found), time.time()))
            con.commit()
        finally:
            con.close()
    except sqlite3.Error as e:
        _db_failed("saving a scan", e)
        return
    if time.time() - _last_prune > PRUNE_EVERY and _prune_lock.acquire(blocking=False):
        _last_prune = time.time()
        threading.Thread(target=_prune, name="cuts-prune", daemon=True).start()


def _prune():
    """Drop saved scans of files that are gone, and rows no lookup can use
    any more: an older SCAN_VERSION, or an older rip of a file still on
    disk (_store drops those only when that file is opened again). In the
    background, with no database connection open while files are checked
    (an open read holds a lock other modules' writes time out on).
    A path counts as gone only when its folder is still there (the file
    went, not the disk), and no gone file is dropped when most paths look
    gone (a pool not mounted yet)."""
    try:
        con = _connect()
        try:
            keys = con.execute("SELECT DISTINCT path, size, mtime FROM cut_chunks").fetchall()
            paths = sorted({p for p, _, _ in keys})
            # The GIF's saved film bars (gif.py) go with them.
            bars = con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'gif_film_bars'").fetchone()
            if bars:
                paths = sorted(set(paths) | {p for (p,) in con.execute("SELECT path FROM gif_film_bars").fetchall()})
        finally:
            con.close()
        gone = [p for p in paths if not os.path.exists(p) and os.path.isdir(os.path.dirname(p))]
        now = {}
        for p, size, mtime in keys:
            if p not in now:
                now[p] = _file_key(p)
        old_rips = sorted({(p, now[p][0], now[p][1]) for p, size, mtime in keys
                           if now[p] and (size, mtime) != now[p]})
        drop_gone = bool(gone) and len(gone) <= len(paths) / 2
        if gone and not drop_gone:
            log.warning("cuts: %d of %d saved files look gone; not pruning them (a mount missing?)", len(gone), len(paths))
        con = _connect()
        try:
            stale = con.execute("DELETE FROM cut_chunks WHERE version NOT IN (?, ?)",
                                (SCAN_VERSION, SCAN_VERSION + "+ts2")).rowcount
            con.executemany("DELETE FROM cut_chunks WHERE path = ? AND (size != ? OR mtime != ?)", old_rips)
            if drop_gone:
                con.executemany("DELETE FROM cut_chunks WHERE path = ?", [(p,) for p in gone])
                if bars:
                    con.executemany("DELETE FROM gif_film_bars WHERE path = ?", [(p,) for p in gone])
            con.commit()
        finally:
            con.close()
        if drop_gone:
            log.info("cuts: dropped saved scans of %d file(s) no longer there", len(gone))
        if stale or old_rips:
            log.info("cuts: dropped %d row(s) of an older scan version and the older rips of %d file(s)",
                     stale, len({p for p, _, _ in old_rips}))
    except sqlite3.Error as e:
        log.warning("cuts: pruning saved scans failed: %s", e)
    finally:
        _prune_lock.release()


def _remember(key, hit):
    with _cache_lock:
        _cache[key] = hit
        _cache.move_to_end(key)
        while len(_cache) > CACHE_CHUNKS:
            _cache.popitem(last=False)


def window(item, start, end, prefix=(), on_proc=None, cancelled=None, wait=None):
    """(start, covered end, cuts) between start and end (at most MAX_SPAN),
    scanned a CHUNK at a time and kept (memory, then the database), so
    asking again (an edge moved, someone else opens the same scene, after
    a rebuild) reads nothing new. One scan at a time
    across the server; wait: give up on the queue after that many seconds
    and answer what's covered so far (the page asks again later).
    cancelled(): stop before the next chunk (a newer ask came in)."""
    start = max(0.0, start)
    end = min(float(item.duration or end), end, start + MAX_SPAN)
    fk = _file_key(item.src)
    ks = list(range(int(start // CHUNK), int(max(start, end - 1e-6) // CHUNK) + 1))
    with _cache_lock:
        mem = {k: _cache.get((item.src, fk, k)) for k in ks}
    saved = _stored(item.src, fk, [k for k in ks if mem[k] is None])
    out, covered = [], end
    for k in ks:
        key = (item.src, fk, k)
        hit = mem[k] if mem[k] is not None else saved.get(k)
        if hit is not None:
            _remember(key, hit)
        else:
            a = k * CHUNK
            # wait=None waits its turn (the GIF export); timeout=-1 would mean
            # "don't wait at all", and an export would skip its scan while
            # another ran.
            if (cancelled and cancelled()) or not (_scan.acquire() if wait is None else _scan.acquire(timeout=wait)):
                covered = max(start, a)
                break
            try:
                # Another ask may have scanned it while this one waited.
                with _cache_lock:
                    got = _cache.get(key)
                if got is None:
                    got = find_cuts(item, a - LEAD, a + CHUNK, prefix=prefix, on_proc=on_proc)
                    if got is not None:
                        got = [t for t in got if a <= t < a + CHUNK]
                        _store(item.src, fk, k, got)
            finally:
                _scan.release()
            hit = got or []
            if got is not None:
                _remember(key, hit)
        out += hit
    return start, covered, [t for t in out if start <= t <= covered]
