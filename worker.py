"""worker.py - the dialogue index's background lane.

    w = Worker(PlexSource(plex_json, clipper.tautulli))
    w.start()                       # one daemon thread; picks up the saved scope
    w.estimate("all")               # items, GB to read, hours (runs in its own thread)
    w.set_scope("all")              # Background index On (no estimate needed)
    w.stop()                        # scope Off once the current file is done
    w.view()                        # everything /admin shows

One thread reads library files into the index (indexer.ingest_item, then
write_index), one file at a time, in the scope chosen on /admin:

    off      the default: nothing in the background; opened Clip screens
             are still read (the interactive lane, web/readopen.py)
    show     one show's episodes, in episode order
    folder   one library folder (a location of a Plex movie or show library)
    all      every movie and episode, oldest added first

The scope is kept in the index database's meta table, so a restart picks
up where it was. Rules:

- A file is never cut off mid-read. Stop, or a scope change, takes effect
  after the current file; Stop sets the scope to Off.
- Resume: the files table says what's done (path + mtime + ingest version
  per language). A pass skips current rows; a changed file (new mtime) is
  read again; a row from older rules is re-cleaned from the stored raw
  tracks without a read when they're there.
- Errors are recorded (files.state = 'error') and skipped by later passes
  until "Retry errors" on /admin clears them. A file whose read kills the
  process (OOM: no exception, the container restarts) is counted in the
  attempts table; after MAX_TRIES such deaths it becomes an error row too.
- Pauses while anyone has a session on the media server (Tautulli
  activity), checked before each file; also when Tautulli can't be
  reached, since playback can't be ruled out then.
- After a pass the scope stays on and is checked again every 30 minutes,
  so new and upgraded files are read as they arrive.
- An estimate (Test runs on /admin; not needed to start anything):
  items, the GB of files with an embedded text track in a wanted language
  (PGS-only and sidecar-only files cost no whole-file read), and hours at
  the MB/s measured from earlier reads (DEFAULT_MBPS until there are some).

Re-clean (/admin): every row from older rules, in any scope, re-cleaned
from stored raw tracks; rows whose raw tracks are missing or whose file
changed are left for a read (counted as "need a read").

Show screens jump the queue (bump): opening one reads that show's unread
episodes after the current file, while a scope is on. There is no
night-only schedule (start Everything at night by hand).
"""
import json
import logging
import os
import shutil
import re
import threading
import time

import clipper as c
import index_db as IX
import indexer as X
import ingest as I
import listen as L

log = logging.getLogger("uvicorn.error")   # lands in `docker logs` (the app's logger)

SCOPES = ("off", "show", "folder", "all")
WANT = I.lang_norm(os.environ.get("INDEX_LANG", "eng")) or "eng"
RESCAN_SECONDS = 1800        # a finished scope is checked again for new and changed files
STREAM_POLL = 30             # seconds between activity checks while paused
PLAYING_TTL = 15             # /admin's "Pauses after this title": streams asked at most this often
# Before this server has read anything, a typical home server, erring long:
# figures from a fast disk pool and CPU (1,100 MB/s, 5 s of OCR per file)
# give estimates several times too short for one hard disk or a gigabit NAS
# (~110-250 MB/s) and a 4-core box OCRing on one thread.
DEFAULT_MBPS = 120           # a gigabit NAS, or the slow end of one hard disk
DEFAULT_STARTUP = 0.5        # seconds per file read (ffmpeg opening it), before read_model() has a fit
PER_ITEM_SECONDS = 0.3       # metadata call and bookkeeping per file, read or not
OCR_RATE_KEY = "ocr_per_runtime"   # plan()'s measured OCR seconds per runtime second (whole read included)
PER_PICTURE_KEY = "ocr_per_picture"  # OCR seconds per subtitle picture, learnt from reads (ReadClock)
PICTURES_KEY = "ocr_pictures_per_runtime"   # subtitle pictures per second of runtime, learnt from reads
LISTEN_KEY = "listen_seconds_per_layout"   # meta: a listening pass's seconds per track layout, kept for the next pass
LISTEN_PRIOR = 10           # the stored figure counts as this many layouts in the next pass's average
LISTEN_MIN = 5              # layouts a first-ever pass times before it shows a time left
COPY_KEY = "ocr_copy_mbps"   # MB/s of an OCR read's copy pass (image tracks out of the whole file), learnt
SAMPLES_KEY = "ocr_samples"  # OCR reads that taught those figures (one file isn't "measured")
OCR_RATE_MIN = 20            # OCR'd files before this server's OCR figures count as measured
DEFAULT_PER_PICTURE = 0.05   # OCR seconds per picture (a fast server ~0.01 on 4 threads; one thread ~0.04)
DEFAULT_PICTURES = 0.4       # pictures per runtime second (a remux ~0.9, an episode ~0.3)
OCR_PER_RUNTIME = DEFAULT_PER_PICTURE * DEFAULT_PICTURES   # ReadClock's guess before any read: 0.02
OCR_SECONDS = 30             # OCR of a file whose runtime isn't known (a 25-min episode at the defaults)
META_KEY = "worker_scope"
OCR_KEY = "worker_ocr"        # the /admin OCR switch; INDEX_OCR=1 is only the first-start default
RUN_KEY = "run_during_playback"        # the /admin Run during playback switch: True = read alongside streams (default False)
BUMPS = 5                    # Show screens remembered for reading first
NEXT_KEY = "worker_next"     # Index next: titles queued by the owner, read first, kept across restarts
NEXT_MAX = 50
OPENED_MAX = 20              # image-subtitle files queued by being opened (read on open)
BUMP_AGAIN = 600             # a show bumped this recently isn't bumped again
PAGE = 500                   # library listing page size
PACE_SECONDS = 600           # time left follows the pass's own pace after this much reading
PACE_FILES = 50              # ... or this many files, whichever comes first
MAX_TRIES = 2                # reads of one file that died with the process (no exception) before it's an error row
NEXT_RETRY = 60               # an Index next title whose listing failed: 60 s, 120 s, ... per try
NEXT_MAX_FAILS = 5            # then it leaves the list (a title gone from the server)
OUTAGE_RETRY = 300            # matching after the media server, Tautulli or a disk was away
MATCH_RETRY = 1800           # a model that couldn't be fetched or loaded is tried again after this
MATCH_POLL = 15              # while matching: seconds between activity checks (pause for streams)


# ---------- the media server ----------

class Outage(Exception):
    """The media server, Tautulli or the library's disk is away for a moment:
    nothing is recorded against the file or show (it would stick); the work
    stops and is tried again later."""


def source_item(source, rating_key, path=None):
    """source.item, with an outage told apart from the item's own trouble:
    any Tautulli error, or "not found" while the media server is down."""
    def down():
        up = getattr(source, "server_up", None)
        try:
            return up is not None and not up()
        except c.TautulliError as te:
            # Unreachable: down. Its own refusal ("failed": a command it
            # doesn't know) says nothing, and must never hold up every
            # genuinely missing file.
            return te.reason != "failed"
        except Exception:
            return True
    try:
        return source.item(rating_key)
    except c.TautulliError as e:
        # Tautulli refusing this one item ("failed": a metadata error for it)
        # while it answers and the media server is connected is the item's
        # own error, recorded as one (if every Tautulli error stopped the
        # pass, one bad item would stall it for good).
        if e.reason == "failed" and not down():
            raise
        raise Outage(str(e)) from e
    except c.RootsUnknown as e:
        # The allowed folders can't be read yet (the media server's library
        # list): nothing is known about this file.
        raise Outage(str(e)) from e
    except c.ClipError as e:
        if getattr(e, "status", None) == 404:
            # "Not found" from a disk that's away (a stale or dropped mount
            # reads as missing) isn't the file's fault either.
            away = L.path_away(path) if path else None
            if away:
                raise Outage(f"{os.path.basename(path)}: the library's disk isn't readable ({away})") from e
            if down():
                raise Outage(f"the media server isn't reachable ({e})") from e
        raise


MIN_FREE = 512 * 2 ** 20      # below this free on the index's disk, reading stops


def low_space(path):
    """A message when the disk holding path is nearly full, else None."""
    try:
        free = shutil.disk_usage(os.path.dirname(os.path.abspath(path)) or ".").free
    except OSError:
        return None
    if free >= MIN_FREE:
        return None
    return (f"{os.path.dirname(os.path.abspath(path))} has only {free // 2 ** 20} MB free; "
            "reading stops until there's room")


class PlexSource:
    """What the worker needs from Plex and Tautulli. Tests pass a fake."""

    def __init__(self, plex_json, tautulli=None):
        self.plex_json = plex_json
        self.tautulli = tautulli or c.tautulli
        self._sections = (0, None)

    def sections(self):
        """Movie and show libraries: [{key, type, title, locations}], cached 10 minutes."""
        at, secs = self._sections
        if secs is not None and time.time() - at < 600:
            return secs
        secs = []
        for d in self.plex_json("/library/sections").get("MediaContainer", {}).get("Directory") or []:
            if d.get("type") in ("movie", "show"):
                secs.append({"key": str(d["key"]), "type": d["type"], "title": d.get("title") or "",
                             "locations": [l["path"].rstrip("/") for l in d.get("Location") or [] if l.get("path")]})
        self._sections = (time.time(), secs)
        return secs

    def folders(self):
        """[{path, label}]: every location of a movie or show library."""
        return [{"path": p, "label": f"{s['title']} · {p}"} for s in self.sections() for p in s["locations"]]

    def entries(self, scope, key=None):
        """Files in a scope: [{rating_key, kind, path, size, added_at, title, duration}].
        scope "item": one movie or episode (Index next)."""
        if scope == "item":
            rows = self.plex_json(f"/library/metadata/{key}").get("MediaContainer", {}).get("Metadata") or []
            return [e for m in rows for e in [entry(m)] if e]
        if scope == "show":
            rows = self._list(f"/library/metadata/{key}/allLeaves")
            return [e for m in rows if m.get("type") == "episode" for e in [entry(m)] if e]
        out = []
        for s in self.sections():
            if scope == "folder" and not any(_under(key, p) or _under(p, key) for p in s["locations"]):
                continue
            kind = 1 if s["type"] == "movie" else 4
            out += [e for m in self._list(f"/library/sections/{s['key']}/all?type={kind}") for e in [entry(m)] if e]
        if scope == "folder":
            out = [e for e in out if _under(e["path"], key)]
        out.sort(key=lambda e: e["added_at"])
        return out

    def _list(self, path):
        out, start = [], 0
        sep = "&" if "?" in path else "?"
        while True:
            mc = self.plex_json(f"{path}{sep}X-Plex-Container-Start={start}"
                                f"&X-Plex-Container-Size={PAGE}").get("MediaContainer", {})
            rows = mc.get("Metadata") or []
            out += rows
            total = int(mc.get("totalSize") or 0)
            start += len(rows)
            if not rows or len(rows) < PAGE or (total and start >= total):
                return out

    def streams(self, keys):
        """{rating key: Plex streams of its first file} for many items, 50 per call."""
        out, keys = {}, [str(k) for k in keys]
        for i in range(0, len(keys), 50):
            try:
                rows = self.plex_json("/library/metadata/" + ",".join(keys[i:i + 50]))
            except c.ClipError as e:
                log.warning("index estimate: metadata: %s", e)
                continue
            for m in rows.get("MediaContainer", {}).get("Metadata") or []:
                try:
                    out[str(m["ratingKey"])] = m["Media"][0]["Part"][0].get("Stream") or []
                except (KeyError, IndexError, TypeError):
                    out[str(m.get("ratingKey"))] = []
        return out

    def item(self, rating_key):
        return c.index_item(rating_key)

    def server_up(self):
        """Is the media server connected to Tautulli? ("not found" from a
        server that's down isn't the item's fault.)"""
        return bool((self.tautulli("server_status") or {}).get("connected"))

    def sessions(self):
        """How many sessions the media server has now (any user, any media)."""
        d = self.tautulli("get_activity")
        return int(d.get("stream_count") or len(d.get("sessions") or []))


def entry(m):
    try:
        part = m["Media"][0]["Part"][0]
    except (KeyError, IndexError, TypeError):
        return None
    if not part.get("file"):
        return None
    if m.get("type") == "episode":
        title = (f"{m.get('grandparentTitle') or ''} S{int(m.get('parentIndex') or 0):02d}"
                 f"E{int(m.get('index') or 0):02d}")
    else:
        title = f"{m.get('title') or ''} ({m['year']})" if m.get("year") else (m.get("title") or "")
    return {"rating_key": str(m["ratingKey"]), "kind": m.get("type"), "path": part["file"],
            "size": int(part.get("size") or 0), "added_at": int(m.get("addedAt") or 0), "title": title,
            "duration": int(m.get("duration") or 0) / 1000,     # seconds (OCR is priced by runtime)
            "labels": X.labels_plex(m)}


def _under(path, folder):
    folder = (folder or "").rstrip("/")
    return bool(folder) and (path == folder or path.startswith(folder + "/"))


# ---------- rows for deleted files ----------

LIB_FILES_KEY = "library_files"   # {n, at}: distinct files Plex lists, from the last Everything listing


def live_roots(source):
    """Library locations that are mounted (a directory with something in it).
    A row is only taken for a deleted file under one of these, so an
    unmounted drive never reads as every file on it deleted."""
    out = []
    try:
        locs = [l for s in source.sections() for l in s["locations"]]
    except Exception as e:
        log.warning("index: library locations: %s", e)
        return out
    for l in locs:
        try:
            if os.path.isdir(l) and os.listdir(l):
                out.append(os.path.realpath(l))
        except OSError:
            pass
    return out


def unmounted_roots(source):
    """Library locations that aren't mounted: missing, or an empty folder (a
    drive that isn't there). [] when the media server can't be read. A file
    missing under one of these says nothing about the file."""
    try:
        locs = {os.path.realpath(l) for s in source.sections() for l in s["locations"]}
    except Exception as e:
        log.warning("index: library locations: %s", e)
        return []
    return sorted(locs - set(live_roots(source)))


def file_away(path, roots):
    """The file can't be seen because its library location (one of roots,
    unmounted_roots) isn't mounted."""
    return bool(roots) and any(_under(path, r) for r in roots) and not os.path.exists(path)


def file_gone(path, roots):
    """The file is deleted: not on disk, under a library location that is mounted."""
    return not os.path.exists(path) and any(_under(path, r) for r in roots)


def drop_row(con, path, want):
    """A deleted file's files row and its dialogue (lines go with media)."""
    con.execute("BEGIN IMMEDIATE")
    try:
        con.execute("DELETE FROM media WHERE path = ? AND language = ?", (path, want))
        con.execute("DELETE FROM files WHERE path = ? AND language = ?", (path, want))
        con.execute("COMMIT")
    except Exception:
        if con.in_transaction:          # a full disk can end it first
            con.execute("ROLLBACK")
        raise


def prune_gone(con, listed, roots, want=WANT):
    """Rows for files Plex no longer lists and that are deleted from disk
    (an item removed in Plex, e.g. a duplicate copy). Nothing else
    removes them: left in, they count as read, and a row from older rules fails
    every Re-clean (the media server no longer knows its item). listed: the
    real paths of an Everything listing. Returns the paths dropped."""
    gone = [p for (p,) in con.execute("SELECT path FROM files WHERE language = ?", (want,))
            if p not in listed and file_gone(p, roots)]
    for p in gone:
        drop_row(con, p, want)
        log.info("index: %s is deleted and no longer in the library; its row dropped", os.path.basename(p))
    return gone


# ---------- what a scope costs ----------

def cost(streams, want=WANT):
    """'read' (an embedded text track in a wanted language: the whole file
    is read), 'sidecar' (only external text tracks: a download), or
    'no_text'. The same candidates as indexer.candidates, from Plex's own
    stream fields; Plex's selected track counts whatever its language."""
    audio = {I.lang_norm(s.get("languageCode")) for s in streams if _int(s.get("streamType")) == 2}
    langs = {I.lang_norm(want), "", "und"} | audio
    kinds = set()
    for s in streams:
        if _int(s.get("streamType")) != 3:
            continue
        codec = (s.get("codec") or "").lower()
        if codec not in c.TEXT_SUBS:
            continue
        if I.lang_norm(s.get("languageCode")) not in langs and s.get("selected") not in (True, 1, "1"):
            continue
        external = bool(s.get("key")) and s.get("index") is None
        if external and codec not in c.SUB_EXT:
            continue
        kinds.add("sidecar" if external else "read")
    if not kinds and X.OCR_ENABLED and _image_track(streams, langs):
        return "ocr"
    # Dialogue only from sidecars: the indexer also reads the whole file and
    # OCRs its image tracks in that language, for the release's own timing
    # (indexer side_c). Priced as an OCR, not a download.
    if kinds == {"sidecar"} and X.OCR_ENABLED and _image_track(streams, {I.lang_norm(want), "", "und"}, inside=True):
        return "ocr"
    return "read" if "read" in kinds else "sidecar" if kinds else "no_text"


def _image_track(streams, langs, inside=False):
    """An image subtitle track the indexer would OCR (indexer.ocr_candidates),
    in one of langs; inside: only one inside the file, not a sidecar."""
    for s in streams:
        codec = (s.get("codec") or "").lower()
        if (_int(s.get("streamType")) == 3 and codec in X.OCR_CODECS
                and (s.get("index") is not None or (codec in X.VOBSUB_CODECS and not inside)) and not _forced(s)
                and not I._COMMENTARY_TITLE.search(s.get("title") or s.get("displayTitle") or "")
                and I.lang_norm(s.get("languageCode")) in langs):
            return True
    return False


def _forced(s):
    return s.get("forced") in (True, 1, "1") or bool(re.search(r"forced|foreign", s.get("title") or "", re.I))


PLAN_FEW = 50   # plan() up to this many entries reads only their rows


def plan(entries, con, want=WANT, streams=None, progress=None):
    """Split a scope's files into the queue and what's already done.
    Returns (queue, summary). streams: PlexSource.streams, to cost the
    queue (the estimate); without it nothing is costed (a worker pass).
    A done file whose sidecar subtitles changed (files.sidecars)
    is queued again with sidecar_changed, which re-fetches only the
    external tracks; rows from before the fingerprint existed get it
    filled in here, without a read."""
    cols = "SELECT path, mtime_ns, ingest_version, state, note, sidecars, ocr_seconds FROM files WHERE language = ?"
    if len(entries) <= PLAN_FEW:
        # One file (a bump, Index next, an opened title) or a few: their own
        # rows, not the whole table (30 ms a file on a big library,
        # for every file left in a pass once anything jumped the queue).
        paths = sorted({os.path.realpath(e["path"]) for e in entries})
        rows = {r[0]: r[1:] for r in con.execute(
            cols + f" AND path IN ({','.join('?' * len(paths))})", (want, *paths))} if paths else {}
    else:
        rows = {r[0]: r[1:] for r in con.execute(cols, (want,))}
    queue = []
    s = {"items": len(entries), "done": 0, "errors": 0, "missing": 0, "queued": 0,
         "reclean": 0, "read": 0, "read_bytes": 0, "sidecar": 0, "no_text": 0, "unknown": 0,
         "ocr": 0, "ocr_bytes": 0, "sidecar_changed": 0, "ocr_runtime": 0.0, "ocr_no_runtime": 0,
         "ocr_rate": None}
    rate_s = rate_rt = rate_n = 0
    need, listings = [], {}

    def sidecars(path):
        folder = os.path.dirname(path)
        if folder not in listings:
            try:
                listings[folder] = os.listdir(folder)
            except OSError:
                listings[folder] = []
        return X.sidecar_print(path, listings[folder])

    for e in entries:
        path = os.path.realpath(e["path"])
        try:
            mtime = os.stat(path).st_mtime_ns
        except OSError:
            mtime = 0
        row = rows.get(path)
        changed = False
        if row and row[5] and row[5] > 0 and e.get("duration"):
            rate_s, rate_rt, rate_n = rate_s + row[5], rate_rt + e["duration"], rate_n + 1
        if row and row[0] == mtime:
            if row[2] == "error":
                s["errors"] += 1
                continue
            if row[1] == I.INGEST_VERSION and not ocr_pending(row[:4]):
                if not X.sidecar_settled(row[4], sidecars(path)):
                    changed = True
                if not changed:
                    s["done"] += 1
                    continue
        e = dict(e, real=path, mtime=mtime, cheap=False, cost=None,
                 ocr_pending=bool(row) and ocr_pending(row[:4]), sidecar_changed=changed)
        queue.append(e)
        if not mtime:
            s["missing"] += 1
            e["cheap"] = True
        elif changed and X.has_raw(path, mtime):
            s["sidecar_changed"] += 1
            e["cheap"] = True
            e["cost"] = "sidecar"
        elif row and row[0] == mtime and X.has_raw(path, mtime) and not ocr_pending(row[:4]):
            s["reclean"] += 1
            e["cheap"] = True
        else:
            need.append(e)
    s["queued"] = len(queue)
    if streams is not None:
        got = {}
        for i in range(0, len(need), 50):
            got.update(streams([e["rating_key"] for e in need[i:i + 50]]))
            if progress:
                progress(min(len(need), i + 50), len(need))
        for e in need:
            st = got.get(e["rating_key"])
            kind = "read" if st is None else cost(st, want)
            if e.get("ocr_pending") and X.OCR_ENABLED:
                kind = "ocr"          # image tracks to OCR (a dub's, or inside a sidecar-only file)
            if st is None:
                s["unknown"] += 1
            s[kind] += 1
            e["cost"] = kind
            if kind in ("read", "ocr"):
                s["read_bytes"] += e["size"]
            if kind == "ocr":
                s["ocr_bytes"] += e["size"]
                if e.get("duration"):
                    s["ocr_runtime"] += e["duration"]
                else:
                    s["ocr_no_runtime"] += 1
    if rate_n >= OCR_RATE_MIN and rate_rt > 0:
        s["ocr_rate"] = rate_s / rate_rt
    return queue, s


def ocr_pending(row):
    """A no-text row worth one more look with OCR on: written before OCR
    was turned on (rows written with OCR on say "OCR:" in their note)."""
    _mtime, _ver, state, note = row
    note = note or ""
    if not X.OCR_ENABLED or not X.ocr_ready(WANT):
        return False                       # Tesseract missing: waits, not queued as OCR work each pass
    if state == "indexed":
        # A dub file whose likely dub image tracks weren't read: one look
        # with OCR, then the note goes.
        return X.DUB_OCR_PENDING in note or X.SIDECAR_OCR_PENDING in note
    if state != "no_text":
        return False
    return "OCR:" not in note


def read_model(con):
    """(startup seconds per file, MB/s) fitted to the index's own reads:
    read time = startup + bytes / speed, least squares over every recorded
    whole-file read. A flat MB/s isn't enough: TV episodes are small, so the
    per-file start (ffmpeg opening the file, seeking the index) weighs more,
    and on one measured library the overall average (761 MB/s) was well
    under the movies' (1,013 MB/s). None until there are enough reads of
    different sizes to fit."""
    rows = con.execute("SELECT bytes, read_seconds FROM files WHERE read_seconds > 0 AND bytes > 0"
                       " ORDER BY done_at DESC LIMIT 20000").fetchall()
    if len(rows) < 20:
        return None
    n = len(rows)
    mx = sum(b for b, _ in rows) / n
    my = sum(t for _, t in rows) / n
    sxx = sum((b - mx) ** 2 for b, _ in rows)
    if sxx <= 0:
        return None
    k = sum((b - mx) * (t - my) for b, t in rows) / sxx        # seconds per byte
    a = my - k * mx
    if k <= 0:
        return None
    mbps = 1 / k / 1e6
    if not 20 <= mbps <= 10000:
        return None
    return round(min(10.0, max(0.0, a)), 2), round(mbps)


def ocr_figures(con):
    """(OCR seconds per picture, pictures per runtime second, measured):
    this server's figures, learnt from its OCR reads (ReadClock), else the
    defaults. measured once OCR_RATE_MIN files have been OCR'd and both are
    stored. The estimate prices a file's OCR by its runtime with these, on
    top of its read priced by size (a mean OCR time with the read folded in
    would cost a 25 GB remux the same as a 2 GB DVD rip of the film, 4-6x
    off either way)."""
    pp = stored_ocr_rate(con, PER_PICTURE_KEY)
    pr = stored_ocr_rate(con, PICTURES_KEY)
    n = stored_ocr_rate(con, SAMPLES_KEY) or 0
    # The copy pass reads the whole file but not at a text read's speed
    # (measured on one server: ~305 MB/s against 1,013 for text reads): its
    # own speed once learnt, else None (priced as a text read).
    copy = stored_ocr_rate(con, COPY_KEY)
    return pp or DEFAULT_PER_PICTURE, pr or DEFAULT_PICTURES, bool(pp and pr and n >= OCR_RATE_MIN), copy


def ocr_seconds(s, ocr):
    """OCR time of a plan() summary's files to OCR, under ocr_figures()."""
    pp, pr = ocr[0], ocr[1]
    return s.get("ocr_runtime", 0) * pr * pp + s.get("ocr_no_runtime", 0) * OCR_SECONDS


class ReadClock:
    """Time left for one image-subtitle read, which runs in two steps: the
    copy pass (the image tracks copied out of the whole file, a disk read)
    and the OCR. One figure for both misleads: the library's average read
    (mostly episodes) counts down to "1 s" on a film while the copy pass
    reports nothing, and the first rate then counts the copy's time against
    the OCR's first percent, so the time left jumps up and creeps.

    So each step is timed on its own: the copy's time left from its own
    read position (or bytes over the read model's speed before that), the
    OCR's from its own rate (or the runtime times the OCR seconds per
    runtime second this server has shown, before that). Each new figure is
    blended into the last one counted down, so it settles instead of
    swinging. The bar is time done over time done plus time left, so bar
    and estimate always agree; it never goes backwards."""
    BLEND = 0.2                   # how far a new figure moves the shown one per BLEND_S seconds
    BLEND_S = 2.0                 # (time-based, so how often it's asked doesn't matter)
    def __init__(self, duration, nbytes, mbps, ocr_rate, per_picture=None, now=None):
        self.t0 = now if now is not None else time.time()
        self.duration = duration or 0
        self.copy_guess = nbytes / (mbps * 1e6) if nbytes and mbps else None
        self.ocr_rate = ocr_rate
        self.per_picture, self.pictures = per_picture, None
        self.phase, self.f, self.t_ocr = "copy", 0.0, None
        self.shown, self.at, self.p = None, None, 0.0
        self.t_done = None

    def step(self, phase, f, now=None):
        now = now if now is not None else time.time()
        if phase == "count":               # pictures to OCR, known as the copy ends
            self.pictures = f
            return
        if phase == "ocr" and self.phase == "copy":
            self.phase, self.t_ocr, self.f = "ocr", now, 0.0
        if phase == self.phase:
            self.f = max(self.f, f)
        if phase == "ocr" and f >= 1.0 and self.t_done is None:
            self.t_done = now                # the OCR's last picture (the log's "after OCR")

    def ocr_guess(self):
        """The OCR's time before its own rate shows: the pictures to read at
        this server's seconds per picture once both are known (the runtime
        guess is the library's rate, and a talky film has more lines per
        minute, so on its own the time left can double as the OCR begins),
        else runtime at the OCR rate."""
        if self.pictures and self.per_picture:
            return self.pictures * self.per_picture
        return self.ocr_rate * self.duration if self.ocr_rate and self.duration else None

    def raw(self, now):
        """Seconds left from this moment's figures, or None (no basis yet)."""
        if self.phase == "copy":
            took = now - self.t0
            if self.f >= 0.03 and took >= 2:
                copy = took * (1 - self.f) / self.f
            elif self.copy_guess is not None:
                copy = max(0.0, self.copy_guess - took)
            else:
                return None
            ocr = self.ocr_guess()
            return None if ocr is None else copy + ocr
        took = now - self.t_ocr
        if self.f >= 0.05 and took >= 3:
            return took * (1 - self.f) / self.f
        g = self.ocr_guess()
        return None if g is None else max(0.0, g - took)

    def eta(self, now=None):
        """Seconds left, settled (see the class); None when there's no basis."""
        now = now if now is not None else time.time()
        r = self.raw(now)
        if r is None:
            return None
        if self.shown is None:
            self.shown = r
        else:
            dt = max(0.0, now - self.at)
            counted = max(0.0, self.shown - dt)
            w = 1 - (1 - self.BLEND) ** (dt / self.BLEND_S)
            self.shown = counted + w * (r - counted)
        self.at = now
        return self.shown

    def progress(self, now=None):
        """0..0.99: time done over time done plus time left; never back."""
        now = now if now is not None else time.time()
        left = self.eta(now)
        took = now - self.t0
        if left is not None and took + left > 0:
            self.p = max(self.p, min(0.99, took / (took + left)))
        return self.p

    def seconds_per_picture(self, now=None):
        """The finished read's OCR seconds per picture (learning), or None."""
        now = now if now is not None else time.time()
        if self.t_ocr is None or not self.pictures:
            return None
        return (now - self.t_ocr) / self.pictures

    def ocr_seconds_per_runtime(self, now=None):
        """The finished read's OCR seconds per second of runtime (learning), or None."""
        now = now if now is not None else time.time()
        if self.t_ocr is None or not self.duration:
            return None
        return (now - self.t_ocr) / self.duration


def read_seconds(model, nbytes, nfiles):
    """Time to read nfiles files of nbytes in all under a read_model() (or the defaults)."""
    startup, mbps = model or (DEFAULT_STARTUP, DEFAULT_MBPS)
    return nbytes / (mbps * 1e6) + nfiles * startup


def estimate_seconds(s, model, ocr=None):
    """A plan() summary's time: every file to read (a file to OCR too: its
    image tracks are copied out of the whole file) at the read model's speed,
    plus each file to OCR's pictures, from its runtime (ocr_figures(); the
    defaults when None), plus the per-file cost."""
    ocr = ocr or (DEFAULT_PER_PICTURE, DEFAULT_PICTURES, False)
    copy = ocr[3] if len(ocr) > 3 else None
    ob = s.get("ocr_bytes", 0) if copy else 0          # OCR files' bytes at the copy pass's own speed
    return (read_seconds(model, s["read_bytes"] - ob, s["read"] + s["ocr"]) + ob / (copy * 1e6 if copy else 1)
            + ocr_seconds(s, ocr) + s["queued"] * PER_ITEM_SECONDS)


def store_ocr_rate(con, rate, key=None):
    """Keep plan()'s measured OCR seconds per runtime second for the
    read-on-open clock (ReadClock's guess before a read shows its own)."""
    if rate:
        try:
            con.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key or OCR_RATE_KEY, json.dumps(rate)))
        except Exception as ex:
            log.warning("index: couldn't keep the OCR rate: %s", ex)


def stored_ocr_rate(con, key=None):
    try:
        r = con.execute("SELECT value FROM meta WHERE key = ?", (key or OCR_RATE_KEY,)).fetchone()
        return float(json.loads(r[0])) if r else None
    except Exception:
        return None


def measured_mbps(con):
    """MB/s of whole-file reads so far (the index's own reads), or None."""
    b, sec = con.execute("SELECT SUM(bytes), SUM(read_seconds) FROM files"
                         " WHERE read_seconds > 0.5 AND bytes > 0").fetchone()
    if not b or not sec or sec < 5:
        return None
    return round(b / sec / 1e6)


# ---------- /admin numbers ----------

def counts(con, want=WANT):
    by = dict(con.execute("SELECT state, COUNT(*) FROM files WHERE language = ? GROUP BY state", (want,)).fetchall())
    stale = con.execute("SELECT COUNT(*) FROM files WHERE language = ? AND state != 'error'"
                        " AND ingest_version < ?", (want, I.INGEST_VERSION)).fetchone()[0]
    lines, last = con.execute("SELECT (SELECT COUNT(*) FROM lines), (SELECT MAX(done_at) FROM files"
                              " WHERE language = ?)", (want,)).fetchone()
    read_b, read_s = con.execute("SELECT SUM(bytes), SUM(read_seconds) FROM files WHERE language = ?"
                                 " AND read_seconds IS NOT NULL", (want,)).fetchone()
    lib = con.execute("SELECT value FROM meta WHERE key = ?", (LIB_FILES_KEY,)).fetchone()
    try:
        lib_files = int(json.loads(lib[0])["n"]) if lib else None
    except (ValueError, KeyError, TypeError):
        lib_files = None
    return {"language": want, "indexed": by.get("indexed", 0), "no_text": by.get("no_text", 0),
            "error": by.get("error", 0), "stale": stale, "lines": lines, "last": last,
            "library_files": lib_files,
            "read_bytes": read_b or 0, "read_seconds": round(read_s or 0, 1),
            "mbps": measured_mbps(con), "ingest_version": I.INGEST_VERSION}


# ---------- /admin's gaps: grouped by show, reasons, search ----------

# Why a file has no text, from its state and note (indexer notes are free
# text, so the reason is read at query time and follows the rules' wording).
REASONS = [("none", "No subtitles"), ("pgs", "PGS"), ("vobsub", "VobSub"), ("ocr", "OCR found no dialogue"),
           ("language", "Other language"),
           ("forced", "Signs or forced only"), ("commentary", "Commentary only"), ("empty", "Empty track"),
           ("error", "Errors"), ("other", "Other")]
REASON_LABEL = dict(REASONS)
_VOBSUB = re.compile(r"vobsub|dvd_?sub", re.I)


def gap_reason(state, note):
    if state == "error":
        return "error"
    n = (note or "").lower()
    if n.startswith("no subtitles"):
        return "none"
    if n.startswith("image subtitles only"):
        return "vobsub" if _VOBSUB.search(n.split(";")[0]) else "pgs"
    if n.startswith("text subtitles only in"):
        return "language"
    tracks = [p.strip() for p in n.split(";") if p.strip().startswith("track ")]
    if tracks:
        if all("commentary" in t for t in tracks):
            return "commentary"
        if any("forced" in t or "signs or songs" in t for t in tracks):
            return "forced"
        if all("empty subtitle track" in t or "no text (labelled)" in t for t in tracks):
            return "empty"
        if "ocr: no dialogue" in n:
            return "ocr"
    return "other"


def _sort_key(title):
    t = (title or "").casefold()
    return t[4:] if t.startswith("the ") else t


def gap_rows(con, want=WANT):
    """Every no_text and error row with its reason (a few ms for ~12k rows)."""
    rows = con.execute("SELECT path, rating_key, state, note, done_at, kind, show_key, show_title, title"
                       " FROM files WHERE language = ? AND state IN ('no_text', 'error')", (want,)).fetchall()
    return [{"file": os.path.basename(p), "rating_key": rk, "state": st, "note": note, "at": at,
             "kind": kind, "show_key": sk, "show_title": stt, "title": t, "reason": gap_reason(st, note)}
            for p, rk, st, note, at, kind, sk, stt, t in rows]


def _matches(r, q):
    return any(q in (v or "").casefold() for v in (r["show_title"], r["title"], r["file"]))


GAP_TYPES = ("movie", "show")    # /admin Gaps: All · Movies · Shows


def _gap_type(r):
    return "movie" if r["kind"] == "movie" else "show" if r["kind"] == "episode" else None


def _entries(rows):
    """Entries a list would show: one per show, one per other file."""
    return len({r["show_key"] for r in rows if r["kind"] == "episode" and r["show_key"]}) \
        + sum(1 for r in rows if not (r["kind"] == "episode" and r["show_key"]))


def gaps(con, want=WANT, reason=None, q=None, show=None, offset=0, limit=50, type=None):
    """Files with no indexed text.

    Without show: shows as one entry each (episode count, counts per
    reason) and movies and anything else as their own entry, sorted by
    title, `limit` at a time; `reasons` counts every reason under the
    search (so the chips show what each would leave). With show (a show
    key): that show's episodes in order. q matches show, item or file
    names; reason narrows to one reason; type ("movie" or "show") to
    movies or episodes. `types` counts entries (shows, movies) of each type
    under the search and reason; `reasons` counts files under the search
    and type, so each row of chips shows what the other leaves."""
    q = (q or "").strip().casefold()
    rows = gap_rows(con, want)
    if q:
        rows = [r for r in rows if _matches(r, q)]
    by_reason = [r for r in rows if r["reason"] == reason] if reason else rows
    types = {"all": _entries(by_reason)}
    for t in GAP_TYPES:
        types[t] = _entries([r for r in by_reason if _gap_type(r) == t])
    if type:
        rows = [r for r in rows if _gap_type(r) == type]
    reasons = {}
    for r in rows:
        reasons[r["reason"]] = reasons.get(r["reason"], 0) + 1
    if reason:
        rows = [r for r in rows if r["reason"] == reason]
    pending = sum(1 for r in rows if r["kind"] is None and r["rating_key"])
    if show is not None:
        eps = sorted((r for r in rows if r["show_key"] == str(show)), key=lambda r: (r["title"] or "", r["file"]))
        return {"total": len(eps), "rows": eps[offset:offset + limit], "reasons": reasons, "types": types}
    groups, single = {}, []
    for r in rows:
        if r["kind"] == "episode" and r["show_key"]:
            g = groups.setdefault(r["show_key"], {"type": "show", "show_key": r["show_key"],
                                                  "title": r["show_title"], "count": 0, "reasons": {}})
            g["count"] += 1
            g["reasons"][r["reason"]] = g["reasons"].get(r["reason"], 0) + 1
        else:
            single.append(dict(r, type="item"))
    entries = sorted(list(groups.values()) + single,
                     key=lambda e: (_sort_key(e["title"] or e.get("file")), e.get("file") or ""))
    return {"total": len(entries), "files": len(rows), "rows": entries[offset:offset + limit],
            "reasons": reasons, "types": types, "labelling": pending}


def backfill_labels(con, fetch, want=WANT, batch=50, gaps_only=False):
    """Name rows written before schema 9 (kind NULL), once. fetch(keys) ->
    the media server's metadata list for those rating keys; raises on a
    failed call, which leaves that batch for the next try. A key the
    server answered without is marked gone. Gap rows first: they're what
    /admin lists. Returns how many rows were named."""
    done = 0
    for gap_first in ((True,) if gaps_only else (True, False)):
        cond = "state IN ('no_text', 'error')" if gap_first else "state = 'indexed'"
        while True:
            rows = con.execute(f"SELECT DISTINCT rating_key FROM files WHERE language = ? AND kind IS NULL"
                               f" AND rating_key IS NOT NULL AND {cond} LIMIT ?", (want, batch)).fetchall()
            if not rows:
                break
            keys = [str(k) for (k,) in rows]
            got = {str(m.get("ratingKey")): m for m in fetch(keys) or []}
            con.execute("BEGIN IMMEDIATE")
            try:
                for k in keys:
                    lab = X.labels_plex(got[k]) if k in got else X.GONE
                    if lab["kind"] is None:      # a type this app doesn't index (a clip, a trailer)
                        lab = X.GONE
                    done += con.execute("UPDATE files SET kind = ?, show_key = ?, show_title = ?, title = ?"
                                        " WHERE rating_key = ? AND language = ? AND kind IS NULL",
                                        (lab["kind"], lab["show_key"], lab["show_title"], lab["title"],
                                         k, want)).rowcount
                con.execute("COMMIT")
            except Exception:
                if con.in_transaction:          # a full disk can end it first
                    con.execute("ROLLBACK")
                raise
    return done


def retry_errors(con, want=WANT):
    """Clears error rows so the next pass in scope reads those files again
    (and their crash counts, so a poisoned file gets MAX_TRIES fresh tries)."""
    con.execute("DELETE FROM attempts WHERE language = ?", (want,))
    return con.execute("DELETE FROM files WHERE language = ? AND state = 'error'", (want,)).rowcount


# ---------- poison-pill guard ----------

def attempt_begin(con, path, want, mtime):
    """Count a read of path before it starts. Returns the reads of this
    file version that never finished (the process died mid-read: an OOM
    kill raises nothing, so no error row gets written). At MAX_TRIES or
    more nothing is counted and the caller records an error instead."""
    row = con.execute("SELECT tries, mtime_ns FROM attempts WHERE path = ? AND language = ?",
                      (path, want)).fetchone()
    died = row[0] if row and row[1] == (mtime or 0) else 0
    if died >= MAX_TRIES:
        return died
    con.execute("INSERT OR REPLACE INTO attempts (path, language, mtime_ns, tries, started_at)"
                " VALUES (?,?,?,?,?)", (path, want, mtime or 0, died + 1, time.time()))
    return died


def attempt_end(con, path, want):
    """The read finished (indexed, no text, or a caught error)."""
    con.execute("DELETE FROM attempts WHERE path = ? AND language = ?", (path, want))


def crash_note(n):
    return f"Worker stopped mid-read {n} times (likely out of memory); skipped"


# ---------- the worker ----------

class ScopeError(ValueError):
    pass


class Worker:
    def __init__(self, source, open_index=IX.open_index, want=WANT):
        self.source = source
        self.open_index = open_index
        self.want = want
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._gen = 0                       # bumped on every scope change; a pass checks it per file
        self._scope = {"scope": "off", "key": None, "label": None}
        self._status = {"state": "off", "current": None, "paused": None, "queue": 0, "pass_done": 0,
                        "pass_items": 0, "pass_bytes": 0, "next_check": None, "error": None,
                        "pass_files": 0, "pass_handled": 0, "pass_total": 0, "pass_done_bytes": 0,
                        "mbps": DEFAULT_MBPS, "startup": 0.0, "pass_reads": 0,
                        "pass_ocr": 0, "pass_ocr_bytes": 0, "ocr_file_seconds": None, "pass_active": 0.0,
                        "pass_active_ocr": 0.0, "copy_mbps": None,
                        "pass_reads_done": 0, "pass_ocr_done": 0, "pass_ocr_done_bytes": 0,
                        "started": None}
        self._est = None
        self._reclean_req = False
        self._reread = []                  # [(path, rating key)] queued by Read again
        self._reading = None               # path of the file being read now (shutdown takes its attempt back)
        self._scope_epoch = 0              # bumped only by set_scope (a reread batch stops for that, not for more rereads)
        self._run_anyway = False           # Run anyway: don't pause for streams until the scope changes
        self._run_during_playback = False  # Run during playback (saved): True = always read alongside streams
        self._bumps = []                   # show keys opened on a Show screen: read first (max BUMPS)
        self._next = []                    # Index next: [{"key", "kind", "title"}], read first, any scope (even Off)
        self._model_busy = False           # the speech model is being fetched or loaded (Remove model waits)
        self._next_waits = {}              # Index next key -> (failed listings, not before time.time())
        self._next_save = threading.Lock()
        # Read on open: image-subtitle files someone opened on the Clip
        # screen, read before anything else, in any scope (Off too), and
        # without waiting for playback to end (someone is waiting for them).
        # Newest first; not kept across restarts.
        self._opened = []
        self._clock = None           # (real path, ReadClock) of the file being read
        self._ocr_rate = None        # OCR seconds per runtime second, learnt from this run's reads
        self._per_picture = None     # OCR seconds per subtitle picture, learnt (and kept in meta)
        self._bumped = {}                  # show key -> when last bumped
        self._reclean = None
        self._thread = None
        self._did_extra = False            # this pass: Index next or a bump has run (re-check each file before reading)
        # Whisper Identify (listen.py): Off by default.
        self._match_on = False
        self._ear = None                   # the loaded model, kept while there is something to match
        self._match = {"state": "off", "current": None, "error": None, "retry_at": 0.0, "paused": None}
        self._sessions_at = (0.0, None)    # (when, why to wait): the activity check, at most every MATCH_POLL
        self.on_relabel = None             # app: forget a file's remembered results after a match changed it

    # ----- control -----

    def start(self):
        try:
            con = self.open_index()
            try:
                X.carry_no_tracks(con, self.want)      # rules changed: files with no tracks need nothing
            finally:
                con.close()
        except Exception as e:
            log.warning("index worker: couldn't carry track-less files to the new rules: %s", e)
        try:
            con = self.open_index()
            try:
                row = con.execute("SELECT value FROM meta WHERE key = ?", (META_KEY,)).fetchone()
            finally:
                con.close()
            if row:
                sc = json.loads(row[0])
                if sc.get("scope") in SCOPES:
                    self._scope = {"scope": sc["scope"], "key": sc.get("key"), "label": sc.get("label")}
        except Exception as e:
            log.warning("index worker: saved scope unreadable (%s); starting Off", e)
        try:
            con = self.open_index()
            try:
                row = con.execute("SELECT value FROM meta WHERE key = ?", (OCR_KEY,)).fetchone()
            finally:
                con.close()
            if row:
                X.OCR_ENABLED = bool(json.loads(row[0]))
        except Exception as e:
            log.warning("index worker: saved OCR switch unreadable (%s); OCR %s", e, "on" if X.OCR_ENABLED else "off")
        try:
            con = self.open_index()
            try:
                row = con.execute("SELECT value FROM meta WHERE key = ?", (RUN_KEY,)).fetchone()
            finally:
                con.close()
            if row:
                self._run_during_playback = bool(json.loads(row[0]))
        except Exception as e:
            log.warning("index worker: saved Run during playback switch unreadable (%s); pausing for streams", e)
        try:
            con = self.open_index()
            try:
                row = con.execute("SELECT value FROM meta WHERE key = ?", (NEXT_KEY,)).fetchone()
            finally:
                con.close()
            if row:
                self._next = [x for x in json.loads(row[0]) if isinstance(x, dict) and str(x.get("key", "")).isdigit()][:NEXT_MAX]
        except Exception as e:
            log.warning("index worker: saved Index next list unreadable (%s); starting empty", e)
        try:
            con = self.open_index()
            try:
                self._match_on = L.is_on(con)
            finally:
                con.close()
        except Exception as e:
            log.warning("index worker: saved Match subtitles to audio switch unreadable (%s); Off", e)
        if self._match_on:
            self._match["state"] = "idle"
        if self._scope["scope"] != "off":
            log.info("index worker: resuming scope %s %s", self._scope["scope"], self._scope["label"] or "")
        self._thread = threading.Thread(target=self._run, name="index-worker", daemon=True)
        self._thread.start()

    def set_scope(self, scope, key=None, label=None):
        if scope not in SCOPES:
            raise ScopeError(f"unknown scope {scope}")
        key = None if scope in ("off", "all") else str(key or "").strip()
        if scope == "show" and not key.isdigit():
            raise ScopeError("pick a show")
        if scope == "folder":
            folders = {f["path"]: f["label"] for f in self.source.folders()}
            if key.rstrip("/") not in folders:
                raise ScopeError("pick one of the library folders")
            key = key.rstrip("/")
            label = folders[key]
        if scope == "all":
            # No estimate first: switching Background index on is the
            # opt-in, and the status card gives time left as it runs.
            # Estimates are under Test runs.
            label = "Everything"
        new = {"scope": scope, "key": key, "label": label if scope != "off" else None}
        self._save(new)
        with self._lock:
            self._scope = new
            self._gen += 1
            self._scope_epoch += 1
            self._bumps = []
            self._run_anyway = False       # Run anyway lasts for one run of one scope
            if scope == "off":
                self._reread = []
        log.info("index worker: scope %s %s", scope, new["label"] or "")
        self._wake.set()

    def shutdown(self):
        """The app is stopping on purpose (docker compose up -d, a restart):
        a file being read right now isn't a crash, so its attempt is taken
        back. Counted as deaths, two deploys during one long read (a Blu-ray
        remux) would make it an error row: "Worker stopped mid-read 2 times
        (likely out of memory)". An OOM kill never gets here, so it still
        counts."""
        path = self._reading
        if not path:
            return
        try:
            con = self.open_index()
            try:
                attempt_end(con, path, self.want)
            finally:
                con.close()
            log.info("index worker: stopping mid-read of %s; not counted as a crash", os.path.basename(path))
        except Exception as e:
            log.warning("index worker: couldn't take back the attempt on %s: %s", os.path.basename(path), e)

    def stop(self):
        """Scope Off; a file being read is finished first."""
        self.set_scope("off")

    def request_reclean(self):
        with self._lock:
            if self._reclean and self._reclean.get("state") == "running":
                return
            self._reclean_req = True
            self._reclean = {"state": "queued"}
        self._wake.set()

    def set_run_during_playback(self, on):
        """The /admin Run during playback switch: Off (the default, for
        low-powered servers: pause while anything streams) or On (keep
        reading), every run, across restarts. Saved beside the scope. Run
        anyway is the one-run version of On."""
        on = bool(on)
        con = self.open_index()
        try:
            con.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (RUN_KEY, json.dumps(on)))
        finally:
            con.close()
        with self._lock:
            self._run_during_playback = on
        log.info("index worker: %s", "reading alongside streams (saved)" if on else "pausing for streams")
        self._wake.set()

    def _no_pause(self):
        return self._run_anyway or self._run_during_playback

    def _playing_now(self):
        """Anything playing on the media server, for /admin's card while a
        read runs: asked at most every PLAYING_TTL seconds (the card polls
        every 2 s), False when it can't be asked."""
        now = time.time()
        at, n = self.__dict__.get("_playing", (0.0, 0))
        if now - at >= PLAYING_TTL:
            try:
                n = self.source.sessions()
            except Exception:
                n = 0
            self.__dict__["_playing"] = (now, n)
        return n > 0

    def run_anyway(self, on=True):
        """Don't pause for streams for the rest of this scope's run (Stop or
        another scope ends it; a restart forgets it)."""
        with self._lock:
            self._run_anyway = bool(on)
        log.info("index worker: %s", "not pausing for streams this run" if on else "pausing for streams again")
        self._wake.set()

    def request_reread(self):
        """Read again the rows the last re-clean couldn't do without a read
        (no stored tracks, or the file changed), whatever the scope."""
        with self._lock:
            rc = self._reclean or {}
            need = list(rc.get("need") or [])
            if not need or rc.get("state") != "done":
                return 0
            self._reread = need
            rc.update(need=[], need_read=0, reread=len(need))
            self._gen += 1
        self._wake.set()
        return len(need)

    def queue_reread(self, path, rating_key):
        """Read one file again, whatever the scope (Report wrong dialogue on /admin).
        Doesn't bump _gen: a reread batch already running keeps going, and a
        running scope pass reads it after its current file and carries on
        (_serve_rereads); with no pass running, _tick reads it."""
        with self._lock:
            if (path, rating_key) not in self._reread:
                self._reread.append((path, rating_key))
        # The list lives in memory only: mark the row stale now (what
        # _one_fresh does at read time), so a restart or Stop before the read
        # leaves it for the next pass instead of "current" with its tracks
        # gone.
        try:
            con = self.open_index()
            try:
                con.execute("UPDATE files SET ingest_version = 0 WHERE path = ? AND language = ?", (path, self.want))
            finally:
                con.close()
        except Exception as e:
            log.warning("index worker: %s not marked for a read: %s", os.path.basename(path), e)
        self._wake.set()

    def bump(self, show_key):
        """A Show screen was opened: read that show's unread episodes before
        the rest of the scope (after the current file). Only while a scope
        is on: Off means nothing reads in the background."""
        show_key = str(show_key or "")
        if not show_key.isdigit():
            return False
        now = time.time()
        with self._lock:
            if self._scope["scope"] == "off" or show_key in self._bumps:
                return False
            if now - self._bumped.get(show_key, 0) < BUMP_AGAIN:
                return False                   # flipping through its seasons: once is enough
            self._bumped[show_key] = now
            if len(self._bumped) > 500:
                self._bumped.clear()
            self._bumps.append(show_key)
            del self._bumps[:-BUMPS]
        self._wake.set()
        return True

    # ----- Read on open -----

    def open_read(self, rating_key, path, title=""):
        """An image-subtitle file was opened on the Clip screen: read it
        (OCR) before everything else, unless it's done already. Returns its
        read_state(), or None when there's nothing to do (done, or an error
        row). A file already queued keeps its place (leaving the screen and
        coming back doesn't move it back); a new one goes to the front.
        The plan check runs outside the lock (file stats, the index)."""
        real = os.path.realpath(path)

        def queued():
            cur = self._status.get("current")
            return any(e["real"] == real for e in self._opened) or bool(cur and cur.get("path") == real)

        with self._lock:
            have = queued()
        if not have:
            try:
                size = os.path.getsize(real)
            except OSError:
                size = 0
            e = {"rating_key": str(rating_key), "kind": None, "path": path, "size": size, "added_at": 0,
                 "title": str(title or os.path.basename(path))[:200]}
            con = self.open_index()
            try:
                queue, _ = plan([e], con, self.want)
            finally:
                con.close()
            if not queue:
                return None
            # cost "ocr": a whole-file read with OCR (the status card's % and label).
            q = dict(queue[0], opened=True, cost="ocr")
            with self._lock:
                if not queued():
                    self._opened.insert(0, q)
                    # Over the cap: the oldest waiting ones go, never the one being read.
                    reading = self._status.get("current") and self._status["current"].get("path")
                    while len(self._opened) > OPENED_MAX:
                        drop = next((x for x in reversed(self._opened) if x["real"] != reading), None)
                        if drop is None:
                            break
                        self._opened.remove(drop)
                    log.info("index worker: opened %s: read first", q["title"])
        self._wake.set()
        return self.read_state(path)

    def read_state(self, path):
        """Where an opened file stands: {"state": "queued", "ahead": n},
        {"state": "reading", "progress", "eta"}, or None (not queued: done,
        or never asked for)."""
        real = os.path.realpath(path)
        with self._lock:
            cur = self._status.get("current")
            if cur and cur.get("path") == real:
                clock = self._clock[1] if self._clock and self._clock[0] == real else None
                left = clock.eta() if clock else None
                p = clock.progress() if clock else cur.get("progress") or 0.0
                return {"state": "reading", "progress": round(p, 3),
                        "eta": None if left is None else max(1, round(left))}
            for i, e in enumerate(self._opened):
                if e["real"] == real:
                    return {"state": "queued", "ahead": i + (1 if cur else 0)}
        return None

    def _serve_opened(self):
        """Read every opened file now (no wait for playback). True when any
        was read. Called between files and from inside the waits."""
        if not self._opened:
            return False
        con = self.open_index()
        try:
            while True:
                with self._lock:
                    if not self._opened:
                        break
                    e = item = self._opened[0]
                try:
                    # Done meanwhile (the scope pass got to it): skip the read.
                    if not plan([e], con, self.want)[0]:
                        e = None
                except Exception as ex:
                    log.warning("index worker: re-checking %s: %s", e.get("title"), ex)
                if e is not None:
                    self._one(con, e, count=False, why="opened")
                    with self._lock:
                        cur = self._status.get("current")
                        if cur and cur.get("path") == e["real"]:
                            self._status["current"] = None     # read_state: not "reading" any more
                    if self.on_relabel:
                        self.on_relabel(e["real"])     # the app's remembered result predates the OCR
                with self._lock:
                    # By identity: a file opened meanwhile went to the front
                    # (pop(0) would drop it instead).
                    self._opened = [x for x in self._opened if x is not item]
        finally:
            con.close()
        self._did_extra = True
        return True

    # ----- Index next -----

    def queue_next(self, key, kind, title):
        """The owner's Index next: a movie or show read before the rest,
        whatever the scope (Off too), OCR as usual. A title already queued
        stays where it is. Kept across restarts. Returns the list."""
        key = str(key or "")
        if not key.isdigit() or kind not in ("movie", "show"):
            raise ScopeError("pick a movie or show")
        with self._lock:
            if not any(x["key"] == key for x in self._next):
                if len(self._next) >= NEXT_MAX:
                    raise ScopeError(f"{NEXT_MAX} titles queued already")
                self._next.append({"key": key, "kind": kind, "title": str(title or "")[:200]})
            nxt = [dict(x) for x in self._next]
        self._save_next()
        log.info("index worker: index next: %s", title or key)
        self._wake.set()
        return nxt

    def next_queued(self, key):
        """On Index next's list now (waiting or being read)."""
        key = str(key or "")
        with self._lock:
            return any(x["key"] == key for x in self._next)

    def drop_next(self, key):
        """Take a title off Index next (the file being read now is finished)."""
        key = str(key or "")
        with self._lock:
            self._next = [x for x in self._next if x["key"] != key]
            self._next_waits.pop(key, None)
            nxt = [dict(x) for x in self._next]
        self._save_next()
        self._wake.set()                   # a wait for streams on this title ends
        return nxt

    def _save_next(self):
        """The list as it is now, saved in order (a save lock: the API and
        the worker thread both change it)."""
        with self._next_save:
            with self._lock:
                nxt = [dict(x) for x in self._next]
            self._write_next(nxt)

    def _write_next(self, nxt):
        try:
            con = self.open_index()
            try:
                con.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (NEXT_KEY, json.dumps(nxt)))
            finally:
                con.close()
        except Exception as e:
            log.warning("index worker: Index next list not saved: %s", e)

    def _do_next(self, con):
        """The queued titles in order, each one's files that aren't done
        (plan: unread, older rules, or OCR still owed). A title leaves the
        list once its files are done; dropped meanwhile, it stops after the
        current file. Doesn't touch the scope pass's progress numbers."""
        while True:
            with self._lock:
                ready = self._next_ready()
                if not ready or self._reclean_req:
                    return
                item = dict(ready[0])
            try:
                entries = self.source.entries("item" if item["kind"] == "movie" else "show", item["key"])
            except Exception as e:
                # The title stays queued (it isn't done) and waits on its
                # own, the titles behind it going first; after
                # NEXT_MAX_FAILS tries it leaves the list.
                self._next_failed(item, e)
                continue
            with self._lock:
                self._next_waits.pop(item["key"], None)
            queue, _ = plan(entries, con, self.want)
            if queue:
                log.info("index worker: index next: %s, %d file(s)", item["title"] or item["key"], len(queue))
            for e in queue:
                with self._lock:
                    if not any(x["key"] == item["key"] for x in self._next):
                        break                      # dropped
                self._serve_opened()
                if not e["cheap"] and not self._quiet_next(item["key"]):
                    break                          # dropped (or a re-clean asked) while waiting for a stream to end
                self._one(con, e, count=False, why="next")
            else:
                with self._lock:
                    self._next = [x for x in self._next if x["key"] != item["key"]]
                self._save_next()

    def _next_ready(self):
        """Index next's titles not waiting after a failed listing (under the lock)."""
        now = time.time()
        return [x for x in self._next if self._next_waits.get(x["key"], (0, 0))[1] <= now]

    def _next_sleep(self):
        """Seconds until a waiting Index next title can be tried, else None."""
        with self._lock:
            waits = [self._next_waits.get(x["key"], (0, 0))[1] for x in self._next]
        return max(1.0, min(waits) - time.time()) if waits else None

    def _next_failed(self, item, e):
        name = item["title"] or item["key"]
        with self._lock:
            fails = self._next_waits.get(item["key"], (0, 0))[0] + 1
            if fails >= NEXT_MAX_FAILS:
                self._next = [x for x in self._next if x["key"] != item["key"]]
                self._next_waits.pop(item["key"], None)
            else:
                self._next_waits[item["key"]] = (fails, time.time() + NEXT_RETRY * fails)
        if fails >= NEXT_MAX_FAILS:
            log.warning("index worker: index next %s: %s; taken off the list after %d tries", name, e, fails)
            self._save_next()
        else:
            log.warning("index worker: index next %s: %s; trying again in %d s", name, e, NEXT_RETRY * fails)

    def _quiet_next(self, key):
        """_quiet for Index next: waits while anyone streams; False when the
        title was taken off the list (✕) or a re-clean was asked for."""
        while True:
            with self._lock:
                if not any(x["key"] == key for x in self._next) or self._reclean_req:
                    return False           # taken off (not "not first": a waiting title can be ahead)
            if self._no_pause():
                self._set(paused=None)
                return True
            try:
                n = self.source.sessions()
                why = None if n == 0 else f"{n} stream{'' if n == 1 else 's'} playing"
            except Exception as e:
                why = f"activity unknown ({e})"
            if why is None:
                self._set(paused=None)
                return True
            self._set(state="paused", paused=why, current=None)
            if self._wake.wait(STREAM_POLL):
                self._wake.clear()
            if self._serve_opened():
                self._set(state="paused", paused=why, current=None)

    def set_ocr(self, on):
        """The /admin switch for OCR of image subtitles. Saved beside the
        scope; turning it on wakes the worker, so a finished pass checks the
        no-text files again (ocr_pending). A file being read is finished
        first either way. Lines OCR already stored stay in the index."""
        on = bool(on)
        con = self.open_index()
        try:
            con.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (OCR_KEY, json.dumps(on)))
        finally:
            con.close()
        with self._lock:
            changed = X.OCR_ENABLED != on
            X.OCR_ENABLED = on
            if not on:
                self._opened = []          # nothing to OCR them with: no wasted whole-file reads
            if changed:
                self._gen += 1
        log.info("index worker: OCR %s", "on" if on else "off")
        if changed:
            self._wake.set()

    def nudge(self):
        """Something changed (errors cleared): check the scope again now."""
        with self._lock:
            self._gen += 1
        self._wake.set()

    def _save(self, sc):
        con = self.open_index()
        try:
            con.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (META_KEY, json.dumps(sc)))
        finally:
            con.close()

    # ----- estimate -----

    def estimate(self, scope, key=None, label=None):
        """Starts costing a scope in its own thread (no file is read: Plex
        metadata and the files table). The result is in view()["estimate"]."""
        if scope not in ("show", "folder", "all"):
            raise ScopeError("nothing to estimate for Off")
        if scope == "show" and not str(key or "").isdigit():
            raise ScopeError("pick a show")
        if scope == "folder":
            key = str(key or "").rstrip("/")
            folders = {f["path"]: f["label"] for f in self.source.folders()}
            if key not in folders:
                raise ScopeError("pick one of the library folders")
            label = folders[key]
        if scope == "all":
            key, label = None, "Everything"
        with self._lock:
            if self._est and self._est["state"] == "running":
                raise ScopeError("an estimate is already running")
            est = self._est = {"scope": scope, "key": key, "label": label, "state": "running",
                               "progress": None, "at": None, "error": None}

        def run():
            con = None
            t0 = time.time()
            try:
                # Inside the try: an open that fails (busy, full disk) ends
                # the estimate as an error, not "running" for good.
                con = self.open_index()
                est["progress"] = "listing"
                entries = self.source.entries(scope, key)
                _, s = plan(entries, con, self.want, self.source.streams,
                            lambda n, total: est.update(progress=f"{n} of {total}"))
                model = read_model(con)
                fitted = model is not None
                mbps = model[1] if model else measured_mbps(con)
                if model is None and mbps:
                    model = (0.0, mbps)        # measured MB/s already has each file's start in it
                ocr = ocr_figures(con)
                store_ocr_rate(con, s["ocr_rate"])
                # measured: the read speed is this server's (fitted from 20+
                # reads); ocr_measured: so are the OCR figures. Until then
                # /admin says the estimate is rough.
                est.update(s, mbps=mbps or DEFAULT_MBPS, measured=fitted, mbps_measured=bool(mbps),
                           startup=model[0] if model else DEFAULT_STARTUP,
                           per_picture=round(ocr[0], 4), pictures=round(ocr[1], 3), ocr_measured=ocr[2],
                           hours=round(estimate_seconds(s, model, ocr) / 3600, 2),
                           state="done", progress=None, at=time.time())
                # How long the estimate itself took (its track lists, 50 a
                # request), so real libraries give real numbers.
                log.info("index estimate: %s, %d items, took %.1f s", label, len(entries), time.time() - t0)
            except Exception as e:
                log.warning("index estimate: %s", e)
                est.update(state="error", error=str(e), at=time.time())
            finally:
                if con is not None:
                    con.close()

        threading.Thread(target=run, name="index-estimate", daemon=True).start()

    # ----- view -----

    def view(self):
        with self._lock:
            st = dict(self._status)
            st["current"] = dict(st["current"]) if st["current"] else None
            sc = dict(self._scope)
            now_epoch = self._scope_epoch
            est = dict(self._est) if self._est else None
            rc = dict(self._reclean) if self._reclean else None
            if rc:
                rc.pop("need", None)
                rc["queued_reads"] = len(self._reread)
        # "Stopping" only when the scope went Off after this file began (Stop
        # now mid-file). A read that began with the scope already Off (an
        # opened file, Read again) is just reading.
        cur = st["current"]
        epoch = cur.pop("epoch", None) if cur else None
        if st["state"] == "reading" and sc["scope"] == "off" and not self._next \
                and cur and epoch != now_epoch:
            st["state"] = "stopping"
        # Index next (or a bumped show) reading outside a pass, or with Scope
        # Off: no pass bar built from an old pass's numbers.
        cur_extra = bool(st["current"] and st["current"].get("count") is False)
        st["pass"] = None if cur_extra and (sc["scope"] == "off" or not st.get("pass_files")) else _pass_view(st)
        st["run_anyway"] = self._run_anyway
        # Playback is checked before each file, so a read under way finishes
        # first; the card says so while something plays (after Wait again,
        # or a stream started mid-read). Not for a re-clean from saved
        # subtitles (those don't wait for playback); with Scope Off only
        # when more reads wait (Index next, Read again).
        st["pauses_after"] = bool(st["state"] == "reading" and not self._no_pause()
                                  and not (cur and cur.get("read") is False)
                                  and (sc["scope"] != "off" or self._next or self._reread) and self._playing_now())
        with self._lock:
            nxt = [dict(x) for x in self._next]
            # Read ahead of everything else: titles opened on a Clip screen
            # (read on open) and Read again, listed on Up next above Index
            # next, in the order they're read, so /admin shows what a Clip
            # screen's "Dialogue queued · 1 ahead" is waiting for.
            first = [{"title": e.get("title") or os.path.basename(e.get("real") or ""), "why": "opened"} for e in self._opened]
            first += [{"title": os.path.basename(path), "why": "reread"} for path, _ in self._reread]
        with self._lock:
            mt = dict(self._match)
        mt["on"] = self._match_on
        return {"scope": sc, "status": st, "estimate": est, "reclean": rc, "ocr": X.OCR_ENABLED,
                "run_during_playback": self._run_during_playback, "next": nxt, "first": first, "match": mt}

    def _set(self, **kw):
        with self._lock:
            self._status.update(kw)

    # ----- the thread -----

    def _run(self):
        while True:
            try:
                self._tick()
            except Outage as e:
                # Expected while something is away: one line, the plain words.
                log.warning("index worker: waiting a minute: %s", e)
                self._set(state="error", error=str(e), current=None)
                self._wake.wait(60)
                self._wake.clear()
            except Exception as e:
                log.exception("index worker: %s", e)
                self._set(state="error", error=f"{type(e).__name__}: {e}", current=None)
                self._wake.wait(60)
                self._wake.clear()

    def _tick(self):
        if not self._match_on:
            self._release_ear()            # switched Off while a backlog was part done
        else:
            self._ensure_model()
        self._serve_opened()
        if self._reclean_req:
            self._do_reclean()
        if self._reread:
            self._do_reread()
        if self._next:
            con = self.open_index()
            try:
                self._do_next(con)
            finally:
                con.close()
        if self._bumps:
            con = self.open_index()
            try:
                self._do_bump(con)
            finally:
                con.close()
        with self._lock:
            sc, gen = dict(self._scope), self._gen
        if sc["scope"] == "off":
            self._set(state="off", current=None, paused=None, queue=0, next_check=None, error=None)
            self._compact(gen)               # read on open and re-cleans write the index too
            if self._owed() or self._gen != gen:
                return
            if self._match_on:
                # Matching runs while its switch is on, whatever the scope:
                # the switch is its own opt-in. It yields to any index work.
                self._do_match(gen, None)
                if self._owed() or self._gen != gen:
                    return
                if self._wake.wait(min(RESCAN_SECONDS, self._next_sleep() or RESCAN_SECONDS)):
                    self._wake.clear()
                return
            # With Index next waiting on a failed listing, woken to try again.
            self._wake.wait(self._next_sleep())
            self._wake.clear()
            return
        self._set(state="scanning", current=None, paused=None, next_check=None, error=None,
                  pass_done=0, pass_items=0, pass_bytes=0, pass_files=0, pass_handled=0,
                  pass_total=0, pass_done_bytes=0, started=time.time(), pass_active=0.0, pass_active_ocr=0.0, pass_light_s=0.0, pass_light_n=0, pass_planned_seen=0, pass_planned_real=0,
                  pass_reads_done=0, pass_ocr_done=0, pass_ocr_done_bytes=0, planned=None, plan_total=None)
        self._did_extra = False
        entries = self.source.entries(sc["scope"], sc["key"])
        con = self.open_index()
        try:
            if sc["scope"] == "all" and entries:
                # The whole library is listed: rows for deleted files go, and
                # its file count (two episodes in one file are one) becomes
                # /admin's "of N files".
                listed = {os.path.realpath(e["path"]) for e in entries}
                try:
                    prune_gone(con, listed, live_roots(self.source), self.want)
                    con.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                                (LIB_FILES_KEY, json.dumps({"n": len(listed), "at": time.time()})))
                except Exception as ex:
                    log.warning("index: tidying rows for deleted files: %s", ex)
            # Files under a library folder that isn't mounted are left out:
            # their rows and dialogue stay as they are until it's back.
            away = unmounted_roots(self.source)
            if away:
                here = [e for e in entries if not file_away(os.path.realpath(e["path"]), away)]
                if len(here) < len(entries):
                    log.warning("index worker: %d file(s) left as they are: library folder not mounted (%s)",
                                len(entries) - len(here), ", ".join(away))
                    entries = here
            # Costed like an estimate (a few metadata calls, only for files
            # not done yet), so the pass has an overall progress and time left.
            # The track lists for every file left, 50 a call: minutes on a
            # big library, so the card counts them.
            queue, s = plan(entries, con, self.want, self.source.streams,
                            lambda n, total: self._set(planned=n, plan_total=total))
            self._set(planned=None, plan_total=None)
            store_ocr_rate(con, s["ocr_rate"])
            model = read_model(con)
            mbps = model[1] if model else measured_mbps(con)
            ocr = ocr_figures(con)
            self._set(queue=len(queue), pass_items=len(entries), pass_files=len(queue),
                      pass_total=s["read_bytes"], mbps=mbps or DEFAULT_MBPS,
                      startup=model[0] if model else 0.0 if mbps else DEFAULT_STARTUP,
                      pass_reads=s["read"] + s["ocr"], pass_ocr=s["ocr"], pass_ocr_bytes=s["ocr_bytes"],
                      copy_mbps=ocr[3] if len(ocr) > 3 else None,
                      ocr_file_seconds=ocr_seconds(s, ocr) / s["ocr"] if s["ocr"] else None)
            if queue:
                log.info("index worker: %s: %d of %d files to do", sc["label"] or sc["scope"],
                         len(queue), len(entries))
            for i, e in enumerate(queue):
                ran = bool(self._next or self._bumps or self._opened or self._reread)
                self._serve_opened()
                if self._reread and self._gen == gen and not self._reclean_req:
                    if not self._serve_rereads(con):
                        return                 # the scope changed while it waited
                if self._next:
                    self._do_next(con)         # Index next first, then carry on where it was
                if self._bumps:
                    self._do_bump(con)         # then carry on with this pass where it was
                if ran or self._did_extra:
                    # Index next or a bump may have done files still in this
                    # list: skip any that are done now (no second read or OCR).
                    self._did_extra = True
                    try:
                        if not plan([e], con, self.want)[0]:
                            self._set(queue=len(queue) - i - 1)
                            continue
                    except Exception as ex:
                        log.warning("index worker: re-checking %s: %s", e.get("title"), ex)
                if self._gen != gen or self._reclean_req:
                    return
                if not e["cheap"] and not self._quiet(gen):
                    return
                full = low_space(IX.DB_PATH)
                if full:
                    # Every write would fail on a full disk: no point reading
                    # the library for it. Tried again in a minute.
                    raise Outage(full)
                self._one(con, e)
                self._set(queue=len(queue) - i - 1)
        finally:
            con.close()
        if self._gen != gen:
            return
        self._compact(gen)
        if self._gen != gen or self._owed():
            return
        until = time.time() + RESCAN_SECONDS
        self._set(state="idle", current=None, queue=0, next_check=until)
        if self._match_on:
            # Lowest priority: after the pass, until the next check is due.
            self._do_match(gen, until)
            if self._gen != gen or self._owed():
                return
        left = until - time.time()
        if left > 0 and self._wake.wait(left):
            self._wake.clear()

    def _idle_now(self):
        """Nothing playing (or Run during playback on). No waiting."""
        if self._no_pause():
            return True
        try:
            return self.source.sessions() == 0
        except Exception:
            return False

    def _compact(self, gen):
        """Merge the search index and give free pages back to the disk when
        due (index_db's Compaction). Runs between passes
        while nothing plays, in short steps; stops at once for other index
        work, playback (checked every 10 s) or a nearly full disk, and picks
        up where it was next time."""
        try:
            con = self.open_index()
        except Exception as ex:
            log.warning("index worker: compacting: %s", ex)
            return
        prev = self._status.get("state")
        try:
            merge, give = IX.compaction_due(con)
            if not (merge or give) or not self._idle_now() or low_space(IX.DB_PATH):
                return
            size0, t0 = os.path.getsize(IX.DB_PATH), time.time()
            self._set(state="compacting", current=None, paused=None, compact_freed=0)
            log.info("index worker: compacting the index (%s)", ", ".join(
                x for x, on in (("merging the search index", merge), ("giving back free space", give)) if on))
            checked = [time.time()]

            def stop():
                if self._gen != gen or self._owed() or self._reclean_req or self._reread:
                    return True
                if time.time() - checked[0] >= 10:
                    checked[0] = time.time()
                    return not self._idle_now() or bool(low_space(IX.DB_PATH))
                return False

            if merge:
                while IX.merge_step(con):
                    if stop():
                        log.info("index worker: compacting paused (merge), carries on next time")
                        return
                    time.sleep(0.02)           # other writers' turn between steps
                give = IX.compaction_due(con)[1]
            if give and IX.incremental(con):
                while IX.give_back_step(con) > 0:
                    self._set(compact_freed=max(0, size0 - os.path.getsize(IX.DB_PATH)))
                    if stop():
                        log.info("index worker: compacting paused (giving back), carries on next time")
                        return
                    time.sleep(0.02)
                con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            elif give:
                # Made without incremental auto_vacuum: one full VACUUM switches it over.
                tmp = os.environ.get("SQLITE_TMPDIR")
                if tmp:
                    os.makedirs(tmp, exist_ok=True)
                need = IX.vacuum_bytes(con)
                free = shutil.disk_usage(os.path.dirname(os.path.abspath(IX.DB_PATH))).free
                if tmp:
                    free = min(free, shutil.disk_usage(tmp).free)
                if free < need:
                    log.warning("index worker: compacting needs %d MB free beside the index, has %d MB: skipped",
                                need // 2 ** 20, free // 2 ** 20)
                    return
                IX.to_incremental(con)
            log.info("index worker: compacted the index in %.0f s: %d MB -> %d MB", time.time() - t0,
                     size0 // 2 ** 20, os.path.getsize(IX.DB_PATH) // 2 ** 20)
        except Exception as ex:
            log.warning("index worker: compacting: %s", ex)
        finally:
            con.close()
            if self._status.get("state") == "compacting":
                self._set(state=prev, compact_freed=None)

    def _quiet(self, gen):
        """Waits while anyone is streaming. False when the scope changed meanwhile."""
        while True:
            if self._no_pause():
                self._set(paused=None)
                return True
            try:
                n = self.source.sessions()
                why = None if n == 0 else f"{n} stream{'' if n == 1 else 's'} playing"
            except Exception as e:
                why = f"activity unknown ({e})"
            if why is None:
                self._set(paused=None)
                return True
            self._set(state="paused", paused=why, current=None)
            if self._wake.wait(STREAM_POLL):
                self._wake.clear()
            if self._serve_opened():
                self._set(state="paused", paused=why, current=None)
            if self._gen != gen or self._reclean_req:
                return False

    def _one(self, con, e, count=True, why=None):
        """count=False (Index next, a bumped show): not part of the scope
        pass, so its progress numbers are left alone.
        why: what sent a file read outside the pass ("next": Index next,
        "opened", "show": a Show screen opened), for /admin's Now line."""
        cur = {"title": e["title"], "rating_key": e["rating_key"], "file": os.path.basename(e["real"]),
               "bytes": e["size"], "progress": 0.0, "started": time.time(),
               # False: a re-clean from saved subtitles. None: checking (the track list,
               # the saved tracks); True once a read of the media file has started.
               "read": False if e.get("cheap") else None,
               "count": count, "why": why, "cost": e.get("cost"), "path": e["real"], "epoch": self._scope_epoch}
        self._set(state="reading", current=cur)
        try:
            died = attempt_begin(con, e["real"], self.want, e["mtime"])
        except Exception as ex:
            log.warning("index worker: couldn't count the attempt: %s", ex)
            died = 0
        if died >= MAX_TRIES:
            log.warning("index worker: %s: died mid-read %d times; recording an error", cur["file"], died)
            try:
                X.record_error(con, e["real"], self.want, e["mtime"], e["rating_key"], crash_note(died),
                               e.get("labels"))
                attempt_end(con, e["real"], self.want)
            except Exception as ex2:
                log.warning("index worker: couldn't record the error: %s", ex2)
            with self._lock:
                self._count_done(e, cur)
            return
        if died:
            log.warning("index worker: %s: last read died mid-read (try %d of %d)", cur["file"], died + 1, MAX_TRIES)
        self._reading = e["real"]
        try:
            item = source_item(self.source, e["rating_key"], e["real"])
            if X.is_current(con, item, self.want) and not e.get("ocr_pending") and not e.get("sidecar_changed"):
                return
            clock = ReadClock(item.duration, e["size"], self._status.get("mbps") or DEFAULT_MBPS,
                              self._ocr_rate or stored_ocr_rate(con) or OCR_PER_RUNTIME,
                              self._per_picture or stored_ocr_rate(con, PER_PICTURE_KEY))
            with self._lock:
                self._clock = (e["real"], clock)

            def on_progress(f):            # a text read; an OCR read's bar is the clock's (on_phase)
                cur["read"] = True
                if clock.t_ocr is None and not clock.f:
                    cur.update(progress=round(f, 3))

            def on_phase(phase, f):
                with self._lock:
                    cur["read"] = True
                    clock.step(phase, f)
                    cur.update(progress=round(clock.progress(), 3))
            res = X.ingest_item(item, self.want, on_progress=on_progress, on_phase=on_phase,
                                # No OCR in the cheap lane (re-clean from stored tracks, a
                                # changed sidecar): it skips the pause for playback and the
                                # estimate. Such a row gets its OCR note; the next pass
                                # queues it in the normal lane (ocr_pending).
                                ocr=X.OCR_ENABLED and not e.get("cheap"), refresh_external=bool(e.get("sidecar_changed")),
                                skip=X.skipped_ids(con, item.src), roles=X.role_marks(con, item.src),
                                tlabels=X.track_labels(con, item))
            n = X.write_index(con, item, res)
            learnt = clock.ocr_seconds_per_runtime() if res.ocr_seconds else None
            if learnt:                     # the OCR guess for the next file's time left
                self._ocr_rate = learnt if self._ocr_rate is None else 0.7 * self._ocr_rate + 0.3 * learnt
            pp = clock.seconds_per_picture() if res.ocr_seconds else None
            if pp:
                self._per_picture = pp if self._per_picture is None else 0.7 * self._per_picture + 0.3 * pp
                store_ocr_rate(con, self._per_picture, PER_PICTURE_KEY)
            pr = clock.pictures / item.duration if res.ocr_seconds and clock.pictures and item.duration else None
            if pr:                         # the estimate's OCR figures, library means
                self._learn_ocr(con, pr, e["size"] / (clock.t_ocr - clock.t0) / 1e6
                                if clock.t_ocr and clock.t_ocr - clock.t0 > 1 and e.get("size") else None)
            if count:                      # Index next and opened files aren't the pass's
                with self._lock:
                    self._status["pass_done"] += 1
                    if res.read_seconds is not None:
                        self._status["pass_bytes"] += res.bytes or 0
            log.info("index worker: %s: %d lines (%s)", cur["file"], n,
                     (f"read in {res.read_seconds}s" if res.read_seconds is not None else "no read")
                     + (f", OCR {res.ocr_seconds}s" if res.ocr_seconds else ""))
            if clock.t_ocr is not None:    # how the time-left clock's steps really went
                log.info("index worker: %s: copy %.0fs, decode and OCR %.0fs for %s pictures, after OCR %.0fs",
                         cur["file"], clock.t_ocr - clock.t0, clock.t_done - clock.t_ocr if clock.t_done else -1,
                         clock.pictures, time.time() - (clock.t_done or time.time()))
        except Outage as ex:
            # Not the file's error: nothing recorded, the pass stops and the
            # worker tries again in a minute (run's error wait).
            log.warning("index worker: %s: stopped, %s", cur["file"], ex)
            raise
        except Exception as ex:
            msg = str(ex) if isinstance(ex, c.ClipError) else f"{type(ex).__name__}: {ex}"
            log.warning("index worker: %s: %s", cur["file"], msg)
            try:
                # Its library folder isn't mounted (any more): not the file's
                # error, so its row stays as it is for the next pass.
                if not file_away(e["real"], unmounted_roots(self.source)):
                    X.record_error(con, e["real"], self.want, e["mtime"], e["rating_key"], msg, e.get("labels"))
            except Exception as ex2:
                log.warning("index worker: couldn't record the error: %s", ex2)
        finally:
            self._reading = None
            with self._lock:
                self._clock = None
            try:
                attempt_end(con, e["real"], self.want)
            except Exception as ex:
                log.warning("index worker: couldn't clear the attempt: %s", ex)
            with self._lock:
                self._count_done(e, cur)

    def _count_done(self, e, cur):
        """Under self._lock: one file of the pass handled, and the active
        (not paused) time it took, for the pace-based time left."""
        if not cur.get("count", True):
            return
        st = self._status
        st["pass_handled"] += 1
        took = max(0.0, time.time() - cur["started"])
        st["pass_active"] += took
        if e.get("cost") in ("read", "ocr"):
            st["pass_planned_seen"] = st.get("pass_planned_seen", 0) + 1
            st["pass_planned_real"] = st.get("pass_planned_real", 0) + bool(cur["read"])
        if not cur["read"]:
            # No media read: this server's own cost of a title (the media
            # server's track list, the bookkeeping), learnt for the time left.
            st["pass_light_s"] = st.get("pass_light_s", 0.0) + took
            st["pass_light_n"] = st.get("pass_light_n", 0) + 1
            if e.get("cost") in ("read", "ocr"):
                # Priced as a read when the pass was planned, but nothing needed
                # reading (saved tracks, or no text after all): out of what's left.
                st["pass_reads"] = max(0, (st.get("pass_reads") or 0) - 1)
                st["pass_total"] = max(0, (st.get("pass_total") or 0) - (e.get("size") or 0))
                if e.get("cost") == "ocr":
                    st["pass_ocr"] = max(0, (st.get("pass_ocr") or 0) - 1)
                    # Its bytes too: left in, they'd move as
                    # much text into the OCR kind, priced at the copy speed.
                    st["pass_ocr_bytes"] = max(0, (st.get("pass_ocr_bytes") or 0) - (e.get("size") or 0))
        if cur["read"]:
            st["pass_done_bytes"] += e["size"]
            st["pass_reads_done"] += 1
        if e.get("cost") == "ocr" and cur["read"]:    # one that read nothing came off pass_ocr above
            st["pass_ocr_done"] += 1
            st["pass_ocr_done_bytes"] += e["size"]
            st["pass_active_ocr"] = st.get("pass_active_ocr", 0.0) + took   # its own pace

    def _do_reclean(self):
        with self._lock:
            self._reclean_req = False
            rc = self._reclean = {"state": "running", "done": 0, "need_read": 0, "failed": 0, "dropped": 0,
                                  "total": 0, "at": None, "need": [], "files": [], "started": time.time()}
        self._set(state="recleaning", current=None)
        con = None
        try:
            con = self.open_index()        # inside the try: a failed open still ends "running"
            rows = con.execute("SELECT path, rating_key, mtime_ns FROM files WHERE language = ?"
                               " AND state != 'error' AND ingest_version < ?",
                               (self.want, I.INGEST_VERSION)).fetchall()
            rc["total"] = len(rows)
            roots = None
            def need(path, rk, why):
                rc["need_read"] += 1
                rc["need"].append((path, rk))
                if len(rc["files"]) < 20:
                    rc["files"].append({"file": os.path.basename(path), "why": why})
                log.info("index re-clean: %s needs a read (%s)", os.path.basename(path), why)

            for n_row, (path, rk, mtime) in enumerate(rows):
                if n_row % 25 == 24 and self._opened:
                    self._serve_opened()      # someone is waiting on a Clip screen
                try:
                    # No has_raw() shortcut: a file with no text track in a
                    # wanted language (PGS only, no subtitles) never stores
                    # raw tracks, and needs none to be re-cleaned.
                    try:
                        item = self.source.item(rk)
                    except Exception:
                        # The media server no longer knows the item: if its
                        # file is deleted too, the row is all that's left.
                        if roots is None:
                            roots = live_roots(self.source)
                        if file_gone(path, roots):
                            drop_row(con, path, self.want)
                            rc["dropped"] = rc.get("dropped", 0) + 1
                            log.info("index re-clean: %s is deleted; its row dropped", os.path.basename(path))
                            continue
                        raise
                    if item.src != path and X.is_current(con, item, self.want):
                        # Replaced by a new file that's already indexed: the
                        # old path's row is all that's left; drop it.
                        X.drop_replaced(con, item, self.want)
                        rc["done"] += 1
                        log.info("index re-clean: %s was replaced by %s; old row dropped",
                                 os.path.basename(path), os.path.basename(item.src))
                        continue
                    if item.src != path or X.file_key(item.src)[1] != mtime:
                        need(path, rk, "file changed")
                        continue
                    res = X.ingest_item(item, self.want, read=False, skip=X.skipped_ids(con, path), roles=X.role_marks(con, path),
                                        tlabels=X.track_labels(con, item))
                    if res is None:
                        need(path, rk, "no stored tracks")
                        continue
                    X.write_index(con, item, res)
                    rc["done"] += 1
                except Exception as e:
                    rc["failed"] += 1
                    log.warning("index re-clean: %s: %s", os.path.basename(path), e)
            log.info("index re-clean: %d re-cleaned, %d need a read, %d failed",
                     rc["done"], rc["need_read"], rc["failed"])
        finally:
            if con is not None:
                con.close()
            rc.update(state="done", at=time.time())


    def _do_reread(self):
        with self._lock:
            todo, self._reread = self._reread, []
            epoch = self._scope_epoch
        queue = []
        for path, rk in todo:
            try:
                size, mtime = os.path.getsize(path), os.stat(path).st_mtime_ns
            except OSError:
                size, mtime = 0, 0
            queue.append({"rating_key": rk, "title": os.path.basename(path), "real": path, "size": size,
                          "mtime": mtime, "cost": "read", "cheap": False})
        self._set(state="scanning", pass_done=0, pass_items=len(queue), pass_bytes=0, pass_files=len(queue),
                  pass_handled=0, pass_total=sum(e["size"] for e in queue), pass_done_bytes=0,
                  pass_active=0.0, pass_active_ocr=0.0, pass_light_s=0.0, pass_light_n=0, pass_planned_seen=0, pass_planned_real=0, pass_reads_done=0, pass_reads=len(queue), pass_ocr=0, pass_ocr_bytes=0,
                  pass_ocr_done=0, pass_ocr_done_bytes=0,
                  queue=len(queue), started=time.time())
        log.info("index worker: reading %d file(s) again", len(queue))
        con = self.open_index()
        try:
            for i, e in enumerate(queue):
                # A scope change waits for these reads (they go first next
                # time); Stop drops them (set_scope clears the queue). More
                # rereads queued meanwhile don't interrupt this batch.
                if self._scope_epoch != epoch or not self._quiet_reread(epoch):
                    with self._lock:
                        if self._scope["scope"] != "off":
                            self._reread = [(q["real"], q["rating_key"]) for q in queue[i:]] + self._reread
                    return
                self._one_fresh(con, e)
                self._set(queue=len(queue) - i - 1)
                self._serve_opened()
        finally:
            con.close()

    def _serve_rereads(self, con):
        """Read again (a report's or a gap's, queue_reread) inside a running
        pass: read between its files like Index next, so the pass carries on
        with its own count and time left (giving way would re-plan the
        library and count from 0). Waits for playback
        like any read. False when the scope changed while it waited (what's
        left stays queued, for the next pass)."""
        with self._lock:
            epoch = self._scope_epoch
        while True:
            with self._lock:
                if not self._reread:
                    return True
                path, rk = self._reread[0]
            if not self._quiet_reread(epoch):
                return False
            with self._lock:
                if not self._reread or self._reread[0] != (path, rk):
                    continue               # dropped or reordered while it waited
                # Off the list before the read: a Read again of the same file
                # while it's read is queued again, not lost.
                self._reread.pop(0)
            try:
                size, mtime = os.path.getsize(path), os.stat(path).st_mtime_ns
            except OSError:
                size, mtime = 0, 0
            log.info("index worker: reading %s again", os.path.basename(path))
            self._one_fresh(con, {"rating_key": rk, "title": os.path.basename(path), "real": path, "size": size,
                                  "mtime": mtime, "cost": "read", "cheap": False}, count=False)
            self._did_extra = True
            self._serve_opened()

    def _quiet_reread(self, epoch):
        """_quiet for a reread batch: only a scope change (not more rereads) stops the wait."""
        while True:
            if self._no_pause():
                self._set(paused=None)
                return True
            try:
                n = self.source.sessions()
                why = None if n == 0 else f"{n} stream{'' if n == 1 else 's'} playing"
            except Exception as e:
                why = f"activity unknown ({e})"
            if why is None:
                self._set(paused=None)
                return True
            self._set(state="paused", paused=why, current=None)
            if self._wake.wait(STREAM_POLL):
                self._wake.clear()
            if self._serve_opened():
                self._set(state="paused", paused=why, current=None)
            if self._scope_epoch != epoch:
                return False

    def _do_bump(self, con):
        """Bumped shows' unread episodes (only those inside the scope), in
        episode order. Doesn't touch the pass's progress numbers."""
        while True:
            with self._lock:
                if not self._bumps:
                    return
                key = self._bumps.pop()        # the most recently opened show first
                epoch, sc = self._scope_epoch, dict(self._scope)
            if sc["scope"] == "off":
                return
            try:
                entries = self.source.entries("show", key)
            except Exception as e:
                log.warning("index worker: show %s for a bump: %s", key, e)
                continue
            if sc["scope"] == "folder":
                entries = [e for e in entries if _under(os.path.realpath(e["path"]), sc["key"])]
            elif sc["scope"] == "show" and str(sc["key"]) != key:
                entries = []
            queue, _ = plan(entries, con, self.want)
            if queue:
                log.info("index worker: show %s opened: %d episode(s) first", key, len(queue))
            for e in queue:
                if self._scope_epoch != epoch or self._reread or self._reclean_req:
                    return
                self._serve_opened()
                if not e["cheap"] and not self._quiet_reread(epoch):
                    return
                self._one(con, e, count=False, why="show")

    # ----- Whisper Identify (listen.py) -----

    def set_match(self, on):
        """The /admin switch Match subtitles to audio. Saved beside the
        scope. On: the worker listens to every show and movie with an
        English dub or translation script once (the model is fetched first,
        ~480 MB); Off: a listen under way stops at its next stretch, the
        model is let go, and what was found stays in use."""
        on = bool(on)
        con = self.open_index()
        try:
            L.set_on(con, on)
        finally:
            con.close()
        with self._lock:
            self._match_on = on
            self._match.update(state="idle" if on else "off", current=None, paused=None,
                               error=None if on else self._match.get("error"), retry_at=0.0)
        log.info("index worker: Match subtitles to audio %s", "on" if on else "off")
        self._wake.set()

    def _mset(self, **kw):
        with self._lock:
            self._match.update(kw)

    def _owed(self):
        """Index work queued meanwhile (the wait it would have woken may have
        been spent by matching)."""
        # Index next titles waiting after a failed listing aren't owed yet:
        # counted, matching would return at once and the worker would spin
        # (~1,300 ticks a second).
        with self._lock:
            nxt = bool(self._next_ready())
        return bool(self._reclean_req or self._reread or nxt or self._bumps or self._opened)

    def _match_busy(self, gen):
        """Something else is owed first (index work, a scope change), or Off."""
        return not self._match_on or self._gen != gen or self._owed()

    def _streams(self):
        """None when nothing plays, else why to wait (cached MATCH_POLL s)."""
        at, why = self._sessions_at
        if time.time() - at < MATCH_POLL:
            return why
        try:
            n = self.source.sessions()
            why = None if n == 0 else f"{n} stream{'' if n == 1 else 's'} playing"
        except Exception as e:
            why = f"activity unknown ({e})"   # as for the index: don't take the CPU
        self._sessions_at = (time.time(), why)
        return why

    def _match_ok(self, gen, deadline):
        """Before each stretch: True to go on. Waits while anything plays
        unless Run during playback is on (Run anyway is for one index
        run, not for Whisper's CPU). A False for other work re-arms the wake,
        so _tick doesn't sleep through it."""
        while True:
            if self._match_busy(gen):
                self._wake.set()
                return False
            if deadline and time.time() > deadline:
                return False
            why = None if self._run_during_playback else self._streams()
            if why is None:
                self._mset(paused=None)
                return True
            self._mset(state="paused", paused=why)
            t0 = time.time()
            woke = self._wake.wait(MATCH_POLL)
            self.__dict__["_listen_paused"] = self.__dict__.get("_listen_paused", 0.0) + time.time() - t0
            if woke:
                self._wake.clear()
                if self._match_busy(gen):
                    self._wake.set()
                    return False

    def _release_ear(self):
        if self._ear is not None:
            ear, self._ear = self._ear, None
            close = getattr(ear, "close", None)
            if close:
                close()                    # the child process exits: its memory goes back
            import gc
            gc.collect()
            log.info("index worker: matching done; Whisper model released")

    def _do_match(self, gen, deadline):
        """Listen to the scopes not yet matched, one at a time, until done,
        the deadline (the next scope check), or anything else is owed."""
        if not self._match_on or time.time() < self._match.get("retry_at", 0):
            return
        con = self.open_index()
        try:
            added = []
            try:
                L.fill_layouts(con, self.source.streams, stop=lambda: self._match_busy(gen), added=added,
                               on_todo=lambda n: self._mset(state="checking", checking=n, current=None))
            except Exception as e:
                log.warning("index worker: track layouts for matching: %s", e)
            finally:
                with self._lock:
                    if self._match.get("state") == "checking":
                        self._match.update(state="idle", checking=0)
            self._apply_new_layouts(con, added)
            todo = L.pending(con)
            away = unmounted_roots(self.source) if todo else []
            if away:
                # Files under a library folder that isn't mounted wait for it.
                todo = [(s, l, [f for f in fs if not file_away(f[0], away)]) for s, l, fs in todo]
                todo = [t for t in todo if t[2]]
            if not todo:
                self._listen_pass_done(con)
                self._release_ear()
                self._mset(state="idle", current=None, paused=None)
                return
            log.info("index worker: matching subtitles to audio: %d show(s)/movie(s) to listen to", len(todo))
            self._mset(seconds_per=listen_seconds_per(self.__dict__.get("_listen_s", 0.0),
                                                      self.__dict__.get("_listen_n", 0), stored_ocr_rate(con, LISTEN_KEY)))
            for scope, layout, files in todo:
                if not self._match_ok(gen, deadline):
                    break
                if not self._ensure_ear():
                    return
                t0, p0 = time.time(), self.__dict__.get("_listen_paused", 0.0)
                try:
                    self._match_one(con, scope, layout, files, gen, deadline)
                except L.Stop:
                    break
                except L.EarGone as e:
                    # The listening process died (out of memory?): nothing
                    # recorded, the model let go, tried again later.
                    log.warning("index worker: matching paused: %s", e)
                    self._release_ear()
                    self._mset(state="idle", current=None, retry_at=time.time() + MATCH_RETRY)
                    return
                except Outage as e:
                    # The server or disk is away: nothing recorded (it would
                    # count as listened to for good); the backlog waits.
                    log.warning("index worker: matching paused: %s", e)
                    self._mset(state="idle", current=None, retry_at=time.time() + OUTAGE_RETRY)
                    return
                except Exception as e:
                    # One show's failure never stalls the backlog: recorded
                    # as unclear with the error (the rules stand), next one.
                    # A first failure is listened to once more (L.retry_runs).
                    msg = f"{type(e).__name__}: {e}"
                    log.warning("index worker: matching %s: %s", scope, msg)
                    try:
                        L.record(con, scope, layout, "unclear", {}, getattr(self._ear, "model", L.MODEL), None,
                                 L.error_note(con, scope, layout, msg[:300]))
                    except Exception as e2:
                        log.warning("index worker: couldn't record it: %s", e2)
                    continue
                # Timed without any wait for playback: what a layout costs.
                self._listen_timed(con, time.time() - t0 - (self.__dict__.get("_listen_paused", 0.0) - p0))
            else:
                self._listen_pass_done(con)
                self._release_ear()
                self._mset(state="idle", current=None, paused=None)
                return
        finally:
            con.close()
        if self._match_on:
            self._mset(state="idle", current=None)
        if not self._match_on:
            self._release_ear()

    def _ensure_model(self):
        """Match subtitles to audio is on: the model is downloaded now if
        it isn't on disk, even with nothing to listen to yet (otherwise,
        after Remove model, switching on with the library up to date would
        download nothing). Not loaded: that waits for a listen."""
        if self._ear is not None or L.model_on_disk():
            return
        with self._lock:
            if time.time() < self._match.get("retry_at", 0):
                return
        self._model_busy = True             # Remove model waits, whatever the switch says
        try:
            self._mset(state="fetching", current=None, error=None)
            L.fetch_model(on_fetch=lambda: None)
            log.info("index worker: Whisper model downloaded")
            self._mset(state="idle")
        except Exception as e:
            msg = f"{type(e).__name__}: {e}"
            log.warning("index worker: Whisper model download failed: %s", msg)
            self._mset(state="error", error=msg, retry_at=time.time() + MATCH_RETRY, current=None)
        finally:
            self._model_busy = False

    def _ensure_ear(self):
        if self._ear is not None:
            return True
        self._model_busy = True
        try:
            self._mset(state="loading", current=None, error=None)
            self._ear = L.Ear(on_fetch=lambda: self._mset(state="fetching"))
            return True
        except Exception as e:
            msg = f"{type(e).__name__}: {e}"
            log.warning("index worker: Whisper model unavailable: %s", msg)
            self._mset(state="error", error=msg, retry_at=time.time() + MATCH_RETRY, current=None)
            return False
        finally:
            self._model_busy = False

    def _match_one(self, con, scope, layout, files, gen, deadline):
        """One show (or movie) and track layout: its first file that gives a
        verdict, up to L.TRIES files. Recorded either way, so it isn't
        listened to again; a Stop part way records nothing. Rows are keyed by
        the track layout, so they apply to exactly the files laid out the
        same way."""
        ok = lambda: self._match_ok(gen, deadline)
        model = self._ear.model
        tries, why_not, unreadable = 0, None, 0
        clear = []
        title = L.scope_title(con, scope)
        for path, rk in files:
            if tries >= L.TRIES:
                break
            tries += 1
            try:
                item = source_item(self.source, rk, path)
            except Outage:
                raise                      # nothing recorded: tried again later (_do_match)
            except Exception as e:
                if file_away(path, unmounted_roots(self.source)):
                    raise Outage(f"{os.path.basename(path)}: library folder not mounted") from e
                why_not = f"media server: {e}"
                continue
            sigs = X.sig_map(item)
            clear = list(sigs.values())
            self._mset(state="matching", current={"title": title, "file": os.path.basename(path)})
            res = L.check_file(self._ear, con, path, ok=ok, readable=c.audio_readable)
            if res.get("transient"):
                raise Outage(f"{os.path.basename(path)}: {res['skip']}")
            if "skip" in res:
                if res.get("final"):
                    if L.record(con, scope, layout, "skipped", {}, model, path, res["skip"], clear, audio={}):
                        self._apply_matches(con, scope)
                    return
                why_not = res["skip"]
                unreadable += 1 if res.get("unreadable") else 0
                continue
            if not res["heard_any"]:
                why_not = "too little dialogue heard"
                unreadable += 1 if res.get("unreadable") else 0
                continue
            sig_of = {x["id"]: sigs.get(str(x["stream"])) for x in res["scripts"]}
            verdict, rows = L.outcome(res, sig_of)
            note = ", ".join(f"audio {a + 1}: " + ", ".join(f"{v:.2f}" for v in row.values())
                             for a, row in res["matrix"].items())
            if res.get("unreadable"):
                note += f"; unreadable audio {', '.join(str(a + 1) for a in res['unreadable'])}"
            changed = L.record(con, scope, layout, verdict, rows, model, path, note, clear,
                               audio=L.audio_outcome(res))
            log.info("index worker: matched %s: %s (%s)", title, verdict, note)
            if changed:
                self._apply_matches(con, scope)
            return
        changed = L.record(con, scope, layout, "unreadable" if unreadable and unreadable == tries else "unclear", {},
                           model, None, why_not, clear, audio={})   # no old per-audio result outlives it
        if changed:
            self._apply_matches(con, scope)

    def _listen_timed(self, con, seconds):
        """One layout done: into this pass's average, and the card's figure."""
        n = self.__dict__.get("_listen_n", 0) + 1
        s = self.__dict__.get("_listen_s", 0.0) + max(0.0, seconds)
        self._listen_n, self._listen_s = n, s
        self._mset(seconds_per=listen_seconds_per(s, n, stored_ocr_rate(con, LISTEN_KEY)))

    def _listen_pass_done(self, con):
        """The queue is empty: this pass's figure kept for the next one."""
        n, s = self.__dict__.get("_listen_n", 0), self.__dict__.get("_listen_s", 0.0)
        if n:
            per = listen_seconds_per(s, n, stored_ocr_rate(con, LISTEN_KEY))
            if per:
                store_ocr_rate(con, round(per, 2), LISTEN_KEY)
        self._listen_n, self._listen_s = 0, 0.0
        self._mset(seconds_per=None)

    def _apply_new_layouts(self, con, added):
        """Files whose layout was just looked up (new episodes, replaced
        rips) into a layout already listened to: cleaned again now, so they
        get its results (a file reads only its
        own layout's results, unknown until looked up, and pending() never
        listens to a layout twice). A layout not yet listened to waits for
        its run, which cleans its files."""
        if not added:
            return
        runs = L.current_runs(con)
        n = 0
        for path, rk, scope, layout in added:
            if (scope, layout) in runs:
                n += self._apply_file(con, path, rk)
        if n:
            log.info("index worker: %d file(s) cleaned again with their layout's listening results", n)

    def _apply_matches(self, con, scope):
        """A scope's matches changed: its indexed files are cleaned again
        from their stored tracks (milliseconds each, as for a hand label);
        one without stored tracks is queued for a read."""
        rows = con.execute("SELECT DISTINCT path, rating_key FROM media WHERE COALESCE(show_key, rating_key) = ?",
                           (scope,)).fetchall()
        ok = failed = 0
        for path, rk in rows:
            if self._apply_file(con, path, rk):
                ok += 1
            else:
                failed += 1
        return ok, failed

    def _apply_file(self, con, path, rk):
        """One file cleaned again from its stored tracks with today's labels
        and matches (queued for a read without stored tracks). False when it
        couldn't be (logged)."""
        try:
            if self.on_relabel:
                self.on_relabel(path)
            it = self.source.item(rk)
            if it.src != path:
                return True                     # moved on the server: nothing of ours to clean
            res = X.ingest_item(it, self.want, read=False, skip=X.skipped_ids(con, path),
                                roles=X.role_marks(con, path), tlabels=X.track_labels(con, it))
            if res is None:
                self.queue_reread(path, rk)
            else:
                X.write_index(con, it, res)
            return True
        except Exception as e:
            log.warning("index worker: applying matches to %s: %s", os.path.basename(path), e)
            return False

    def _learn_ocr(self, con, pictures, copy_mbps):
        """Blend one OCR read's pictures per runtime second and copy-pass
        MB/s into the stored library means, and count the read."""
        for key, v in ((PICTURES_KEY, pictures), (COPY_KEY, copy_mbps)):
            if v:
                old = stored_ocr_rate(con, key)
                store_ocr_rate(con, v if old is None else 0.9 * old + 0.1 * v, key)
        store_ocr_rate(con, (stored_ocr_rate(con, SAMPLES_KEY) or 0) + 1, SAMPLES_KEY)

    def _one_fresh(self, con, e, count=True):
        """_one, but read even when the files row says current (it isn't: its tracks are gone)."""
        con.execute("UPDATE files SET ingest_version = 0 WHERE path = ? AND language = ?", (e["real"], self.want))
        con.execute("DELETE FROM attempts WHERE path = ? AND language = ?", (e["real"], self.want))
        self._one(con, e, count)


def listen_seconds_per(pass_s, pass_n, stored):
    """Seconds per track layout for the listening card's time left: the
    whole pass's average so far (quick skips and full listens alike, so it
    learns the mix), with the last pass's figure
    standing in at the start (weighted as LISTEN_PRIOR layouts, so it fades
    as this pass's own count grows). None on a first-ever pass until it has
    timed LISTEN_MIN layouts."""
    if stored:
        return (stored * LISTEN_PRIOR + pass_s) / (LISTEN_PRIOR + pass_n)
    if pass_n >= LISTEN_MIN:
        return pass_s / pass_n
    return None


def per_item_seconds(st):
    """A title's own cost (track list, bookkeeping): PER_ITEM_SECONDS until
    the pass has timed 20 titles that read nothing, then their mean."""
    n = st.get("pass_light_n") or 0
    return st["pass_light_s"] / n if n >= 20 else PER_ITEM_SECONDS


def _model_seconds(st, nbytes, files, reads, ocr, ocr_bytes=0):
    """The model's time for some of a pass: every read at the fitted
    speed, but an OCR file's copy pass (ocr_bytes of nbytes) at the copy
    pass's own learnt speed, as estimate_seconds prices it (the text-read
    speed is ~3x too fast for it: the pace learnt on early Blu-ray OCR files
    would come out ~3x and be put on thousands of quick text episodes); each
    OCR file's OCR at the pass's mean (its files' runtimes under
    ocr_figures()), plus the per-file cost."""
    nbytes, ocr_bytes = max(0, nbytes), min(max(0, ocr_bytes), max(0, nbytes))
    copy = st.get("copy_mbps") or st["mbps"]
    return (nbytes - ocr_bytes) / (st["mbps"] * 1e6) + ocr_bytes / (copy * 1e6) + files * per_item_seconds(st) \
        + max(0, reads) * (st.get("startup") or 0.0) + ocr * (st.get("ocr_file_seconds") or OCR_SECONDS)


PACE_BLEND_S = 1800      # model seconds of a kind's files done before its own pace counts in full
ROUGH_SHARE = 0.02       # "(rough)" until this share of the pass's model time is done


def _pace(active, done_model):
    """How a kind of file has really gone against the model (its active time
    over the model's time for it), blended in as its sample grows: 1.0 with
    nothing done, the measured factor once PACE_BLEND_S of model time is
    behind it (otherwise a factor from a few dozen files is put on 30,000)."""
    if done_model <= 1 or active <= 1:
        return 1.0
    raw = min(50.0, max(0.1, active / done_model))
    w = done_model / (done_model + PACE_BLEND_S)
    return 1.0 + (raw - 1.0) * w


def _pass_view(st):
    """The whole pass: files handled of files, GB of GB, fraction, seconds
    left. Time left is the model's (reads, OCR, per-file cost; pauses not
    counted), each kind of file scaled by how that kind has really gone:
    files to OCR by the OCR files done, everything
    else (text reads, files with nothing to read) by the rest, each pace
    blended in as its own sample grows (_pace). So a library that OCRs
    slower or faster than the model thinks (4 hours of work can be priced
    at about 1 h) corrects itself without early Blu-ray OCR files pricing the
    text episodes. basis: "model" (shown "(rough)") until the pass has
    PACE_SECONDS or PACE_FILES behind it and ROUGH_SHARE of its model time
    done, then "pace"."""
    if not st.get("pass_files") or st["state"] in ("off", "idle", "scanning"):
        return None
    cur = st.get("current")
    if cur and cur.get("count") is False:
        cur = None                 # an opened file or Index next: not this pass's
    done_b = st["pass_done_bytes"] + (cur["bytes"] * cur["progress"] if cur and cur.get("read") else 0)
    total_b = st["pass_total"]
    handled = st["pass_handled"]
    files_left = max(0, st["pass_files"] - handled)
    reads_left = min(files_left, max(0, (st.get("pass_reads") or 0) - st.get("pass_reads_done", 0)))
    ocr_left = min(reads_left, max(0, st.get("pass_ocr", 0) - st.get("pass_ocr_done", 0)))
    ocr_b_done = st.get("pass_ocr_done_bytes") or 0
    ocr_b_left = max(0, (st.get("pass_ocr_bytes") or 0) - ocr_b_done)
    # Of the titles priced as reads, how many really were (a rules re-clean:
    # most come from saved tracks or have nothing to read): the rest of the
    # planned reads are scaled by it once 20 have been seen.
    seen = st.get("pass_planned_seen") or 0
    share = (st.get("pass_planned_real") or 0) / seen if seen >= 20 else 1.0
    bytes_left = max(0, total_b - st["pass_done_bytes"])
    ocr_b_left = min(ocr_b_left, bytes_left)
    # What's left, by kind: OCR files (their copy pass, OCR, per-file cost), and the rest.
    left_ocr = _model_seconds(st, ocr_b_left * share, ocr_left, ocr_left * share, ocr_left * share, ocr_b_left * share)
    left_text = _model_seconds(st, (bytes_left - ocr_b_left) * share, files_left - ocr_left,
                               (reads_left - ocr_left) * share, 0)
    # What's done, by kind, against the active time each took.
    ocr_n = st.get("pass_ocr_done", 0)
    active = st.get("pass_active") or 0.0
    active_ocr = min(active, st.get("pass_active_ocr") or 0.0)
    done_ocr = _model_seconds(st, ocr_b_done, ocr_n, ocr_n, ocr_n, ocr_b_done)
    done_text = _model_seconds(st, st["pass_done_bytes"] - ocr_b_done, handled - ocr_n,
                               st.get("pass_reads_done", 0) - ocr_n, 0)
    done_model = done_ocr + done_text
    left = left_ocr + left_text
    # How far along, by the model's time: by bytes, files that read nothing
    # (a re-clean from stored tracks, a file with no text) would never move
    # the bar (0% through 10,000 of them), while the per-file cost counts
    # them. The current file's read counts as it goes.
    got = cur["bytes"] * cur["progress"] if cur and cur.get("read") and cur.get("bytes") else 0.0
    part = _model_seconds(st, got, 0, 0, 0, got if cur and cur.get("cost") == "ocr" else 0)   # an OCR file's copy pass at its speed
    whole = done_model + part + left
    frac = (done_model + part) / whole if whole > 0 else handled / st["pass_files"]
    left = left_ocr * _pace(active_ocr, done_ocr) + left_text * _pace(active - active_ocr, done_text)
    basis = "model"
    if (active >= PACE_SECONDS or handled >= PACE_FILES) and whole > 0 and done_model / whole >= ROUGH_SHARE:
        basis = "pace"
    if cur and cur.get("started"):
        left = max(0, left - (time.time() - cur["started"]))   # the current file is part way done
    return {"files": st["pass_files"], "handled": handled, "bytes": total_b,
            "done_bytes": round(done_b), "fraction": round(min(1.0, frac), 4),
            "seconds_left": round(left), "basis": basis}


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0
