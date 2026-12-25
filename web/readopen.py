"""Read on open: a Clip screen's subtitle tracks read once, image subtitles queued, the results cache."""
import os
import re
import threading
import time
from fastapi import Depends
from fastapi.responses import JSONResponse
import clipper as c
import index_db as IX
import indexer as X
import ingest as IG
from fastapi import APIRouter
from web import common as CM
from web import access as AC
from web import plex as PX
from web import indexwork as IW


router = APIRouter()


# ---------- dialogue lines (Dialogue mode; read through the index) ----------
# Opening a Clip screen reads the file's candidate text subtitle tracks once
# (indexer.ingest_item: one ffmpeg pass, raw tracks kept in
# /config/dialogue-raw), applies the ingest rules (ingest.py: language from
# the text, lyrics and signs dropped, signs-only tracks skipped) and writes
# the file to the dialogue index: the index's interactive lane. Reads run in
# background threads, two at once; /api/sub-lines answers 202 with real
# progress while one runs. The rules also pick Dialogue mode's track, so a
# lyrics-only track tagged English is never listed while the translation
# sits in a track tagged Japanese.

SUB_ETA_AFTER = 3              # seconds of reading before a time-left estimate is given
_reads = {}                    # (file key, want, extra) -> read state (see _start_ingest)
_reads_lock = threading.Lock()
_read_slots = threading.Semaphore(2)             # whole-file reads at once; more wait their turn
_results = {}                  # (file key, want) -> indexer.Result, most recent last
_RESULTS_KEEP = 64


def _page_lang(lang):
    """The Dialogue language setting sent by the page (default English)."""
    return IG.lang_norm(lang) if re.fullmatch(r"[a-z]{2,3}", lang or "") else "eng"


def _remember(res):
    with _reads_lock:
        _results.pop((res.key, res.want), None)
        _results[(res.key, res.want)] = res
        while len(_results) > _RESULTS_KEEP:
            _results.pop(next(iter(_results)))


def _result(item, want, need_id=None):
    """The file's ingest result if it needs no read: from memory, else from
    stored raw tracks (milliseconds). need_id: a track that must be in it."""
    key, _ = X.file_key(item.src)
    with _reads_lock:
        res = _results.get((key, want))
    # A remembered result with nothing to index may predate the worker's OCR
    # of this file's image subtitles: re-clean from stored tracks (cheap).
    if res is not None and not res.index:
        res = None
    if res is None:
        try:
            res = X.ingest_item(item, want, read=False, skip=_skips(item.src), roles=_roles(item.src),
                                tlabels=_tlabels(item))
        except Exception as e:
            CM.log.warning("dialogue: stored tracks for %s unusable: %s", os.path.basename(item.src), e)
            res = None
        if res is not None:
            _remember(res)
            # Re-cleaned under newer rules (INGEST_VERSION): the index follows.
            _index_write(item, res)
    if res is not None and need_id is not None and str(need_id) not in res.raw:
        return None
    return res


def _skips(src):
    """Tracks /admin said never to use for this file (reports.py)."""
    try:
        con = IX.open_index()
        try:
            return X.skipped_ids(con, src)
        finally:
            con.close()
    except Exception as e:
        CM.log.warning("dialogue: track skips unreadable: %s", e)
        return set()


def _tlabels(item):
    """Track labels set by hand for this item's show or movie."""
    try:
        con = IX.open_index()
        try:
            return X.track_labels(con, item)
        finally:
            con.close()
    except Exception as e:
        CM.log.warning("dialogue: track labels for %s unreadable: %s", os.path.basename(item.src), e)
        return {}


def _roles(src):
    """Tracks /admin marked as dialogue or commentary for this file (reports.py)."""
    try:
        con = IX.open_index()
        try:
            return X.role_marks(con, src)
        finally:
            con.close()
    except Exception as e:
        CM.log.warning("dialogue: track marks unreadable: %s", e)
        return {}


def _forget_results(src):
    """Drop remembered ingest results for a file (its skips or tracks changed)."""
    key, _ = X.file_key(src)
    with _reads_lock:
        for k in [k for k in _results if k[0] == key]:
            _results.pop(k, None)


def _index_write(item, res):
    """The interactive lane: what was just read goes into the index too.
    Not fatal: Dialogue mode works without the index."""
    try:
        con = IX.open_index()
        try:
            if res.read_seconds is not None or not X.is_current(con, item, res.want):
                n = X.write_index(con, item, res)
                CM.log.info("dialogue index: %s, %d lines from %d track(s)",
                         os.path.basename(item.src), n, len(res.index))
        finally:
            con.close()
    except Exception as e:
        CM.log.warning("dialogue index: couldn't write %s: %s", os.path.basename(item.src), e)


def _start_ingest(item, want, extra_ids=()):
    """Start a background read of this file unless one is running. The
    state lives in _reads until the result is kept (then removed) or the
    read fails (kept, so the next poll reports the error once)."""
    key, _ = X.file_key(item.src)
    rk = (key, want, tuple(sorted(str(x) for x in extra_ids)))
    with _reads_lock:
        st = _reads.get(rk)
        if st and st["state"] in ("waiting", "reading"):
            return st
        ext = X.candidates(item, want, [*extra_ids, X.viewing_track_id(item)])
        st = _reads[rk] = {"state": "waiting", "progress": 0.0, "started": None, "error": None,
                           "status": None, "external": bool(ext) and all(t["external"] for t in ext)}

    def progress(frac):
        st["progress"] = frac

    def run():
        with _read_slots:
            st.update(state="reading", started=time.time())
            try:
                res = X.ingest_item(item, want, extra_ids, progress, skip=_skips(item.src), roles=_roles(item.src),
                                    tlabels=_tlabels(item))
                _remember(res)
                CM.log.info("dialogue: %s read in %ss (%s): %s", os.path.basename(item.src),
                         res.read_seconds if res.read_seconds is not None else res.took,
                         "file" if res.read_seconds is not None else "stored tracks",
                         ", ".join(f"{t.id} {t.lang} {t.role}{' ' + t.script if t.script else ''}"
                                   for t in res.tracks) or "no text tracks")
                _index_write(item, res)
                with _reads_lock:
                    _reads.pop(rk, None)
            except Exception as e:
                msg = str(e) if isinstance(e, c.ClipError) else f"{type(e).__name__}: {e}"
                CM.log.warning("dialogue: %s: %s", os.path.basename(item.src), msg)
                st.update(state="error", error=msg,
                          status=e.status if isinstance(e, c.ClipError) else 500)

    threading.Thread(target=run, name="dlg-read", daemon=True).start()
    return st


def _read_view(st):
    """The 202 body: state, progress 0..1, eta in seconds (null until a few
    seconds of rate are known, or for an external download)."""
    p, eta = st["progress"], None
    if st["state"] == "reading" and st["started"] and not st["external"]:
        took = time.time() - st["started"]
        if took >= SUB_ETA_AFTER and p > 0.01:
            eta = max(1, round(took * (1 - p) / p))
    return {"state": st["state"], "progress": round(p, 3), "eta": eta, "external": st["external"]}


def _image_only(item):
    """Image subtitles (PGS, VobSub) and no text track to read: the file's
    dialogue comes only from OCR."""
    tracks = c.subtitle_tracks(item)
    return (not any(X.readable(t) for t in tracks)
            and any(t["codec"] in X.OCR_CODECS and not t["forced"] for t in tracks))


def _image_read(item, lang="eng", start=False, side=False):
    """Read on open (docs/spec/dialogue-mode.md): an image-only file's
    dialogue. {"state": "ready", "analysis"} once its OCR lines are in;
    "queued" (ahead) or "reading" (progress, eta) while the worker reads it
    (start=True puts it at the front of the queue, whatever the scope or
    playback); "off" when Image subtitles is off on this server; "none"
    when it was read and nothing came of it (or isn't image-only). A file
    whose lines come from a downloaded subtitle file while its own image
    track waits to be read: _sidecar_read (side: the page was showing that)."""
    if item.unclippable:
        return {"state": "none"}
    want = _page_lang(lang)
    if not _image_only(item):
        return _sidecar_read(item, want, start, side)
    res = _result(item, want)
    if res is not None and res.index:
        return {"state": "ready", "analysis": res.view()}
    if not X.OCR_ENABLED:
        return {"state": "off"}
    st = IW._worker.read_state(item.src)
    if st is None and start:
        st = IW._worker.open_read(item.rating_key, item.src, item.tag_title)
    if st is None:
        # Done (a no-text row) or not asked for: what the stored tracks give.
        _forget_results(item.src)
        res = _result(item, want)
        if res is not None and res.index:
            return {"state": "ready", "analysis": res.view()}
        return {"state": "none"}
    return st


def _sidecar_ocr_pending(item, want):
    """The file's dialogue comes only from a sidecar file so far, and the
    file has image subtitles in that language still to read (the index's
    note, indexer.SIDECAR_OCR_PENDING): its own track, made for this
    release, takes over once read."""
    if not X.OCR_ENABLED:
        return False
    con = IX.open_index()
    try:
        row = con.execute("SELECT note FROM files WHERE path = ? AND language = ?",
                          (os.path.realpath(item.src), want)).fetchone()
    finally:
        con.close()
    return bool(row and row[0] and X.SIDECAR_OCR_PENDING in row[0])


def _sidecar_read(item, want, start, was):
    """Lines from a downloaded subtitle file while the file's own image track
    in that language is queued or being read. The same answers as an
    image-only read, with "sidecar": True, so the page says the lines may be
    out of sync until the file's own track is in; then "ready" with the new
    lines (was: the page was showing it). "none" when nothing waits (already
    read, nothing inside, Image subtitles off)."""
    if _sidecar_ocr_pending(item, want):
        st = IW._worker.read_state(item.src)
        if st is None and start:
            st = IW._worker.open_read(item.rating_key, item.src, item.tag_title)
        if st is None or st.get("state") not in ("queued", "reading"):
            st = {"state": "queued", "ahead": 0}   # opening it queued it (_prefetch_lines); the next ask has its place
        return {**st, "sidecar": True}
    if was:
        _forget_results(item.src)
        res = _result(item, want)
        if res is not None and res.index:
            return {"state": "ready", "analysis": res.view(), "sidecar": True}
    return {"state": "none"}


def _prefetch_lines(item, lang="eng"):
    """Opening a Clip screen starts reading its subtitle tracks in the
    background, so the lines are often ready before Dialogue is opened; an
    image-only file goes to the front of the worker's queue (read on open).
    Never raises: a failure shows up when the lines are asked for."""
    try:
        if not item.unclippable and _image_only(item) and X.OCR_ENABLED:
            _image_read(item, lang, start=True)
            return
        if item.unclippable or not any(X.readable(t) for t in c.subtitle_tracks(item)):
            return
        want = _page_lang(lang)
        if _result(item, want) is None:
            _start_ingest(item, want)
        # A file's lines can come from an out-of-sync downloaded SRT while the
        # pass hasn't reached its own PGS yet. Opening such a title sends it
        # to the front of the queue, as an image-only file is (the sidecar's
        # lines show meanwhile; the inside track wins once read).
        if _sidecar_ocr_pending(item, want):
            IW._worker.open_read(item.rating_key, item.src, item.tag_title)
    except Exception as e:
        CM.log.warning("subtitle prefetch: %s", e)


@router.get("/api/image-read")
def image_read(row_id: int | None = None, rating_key: int | None = None,
               session_key: str | None = None, library_key: int | None = None,
               lang: str = "eng", side: bool = False, acct: str = Depends(AC.account)):
    """The Clip screen polls this while an image-only file's dialogue is
    queued or being read (_image_read); asking again re-queues a file
    dropped by a restart. side: the page is showing a downloaded file's
    lines while the file's own track is read (_sidecar_read)."""
    item = PX._get_item(acct, row_id, rating_key, session_key, library_key=library_key)
    return _image_read(item, lang, start=True, side=side)


@router.get("/api/sub-lines")
def sub_lines(sub_id: str, row_id: int | None = None, rating_key: int | None = None,
              session_key: str | None = None, library_key: int | None = None,
              lang: str = "eng", acct: str = Depends(AC.account)):
    """Every line of a text subtitle track, so the Clip screen can list the
    lines inside the selected range. 200 with the lines once read, plus
    "analysis" (what the ingest rules made of each track, and which one
    Dialogue mode should list: the page switches to it); 202 {state,
    progress, eta, external} while the file is being read (poll again).
    Image subtitles (PGS): their OCR text once the worker has read them
    (ocr=true), else image=true and no lines."""
    item = PX._get_item(acct, row_id, rating_key, session_key, library_key=library_key)
    sub = next((s for s in item.part["streams"]
                if str(s.get("type")) == "3" and str(s.get("id")) == str(sub_id)), None)
    if sub is None:
        raise c.ClipError(f"no subtitle stream with id {sub_id}", status=404)
    codec = (sub.get("subtitle_codec") or "").lower()
    want = _page_lang(lang)
    if codec in c.IMAGE_SUBS:
        # Image subtitles have text only once the worker's OCR has read them
        # (stored with the raw tracks); no read is started from here.
        res = _result(item, want, need_id=sub_id)
        lines = res.lines_for(sub_id) if res is not None else None
        if lines:
            return {"image": False, "ocr": True, "codec": codec, "state": "ready", "lines": lines,
                    "analysis": res.view()}
        return {"image": True, "codec": codec, "lines": []}
    res = _result(item, want, need_id=sub_id)
    if res is not None:
        return {"image": False, "codec": codec, "state": "ready", "lines": res.lines_for(sub_id) or [],
                "analysis": res.view()}
    if not any(str(t["id"]) == str(sub_id) for t in X.candidates(item, want, [sub_id])):
        # A track no read can give (captions inside the video stream, an
        # external file of a kind Plex can't serve): answer at once with no
        # lines, so the page treats it as no dialogue (otherwise every poll
        # starts a 0 s "read" that can never cover it, and the page sits at
        # "Reading subtitles · 0%" for good).
        res = _result(item, want)
        return {"image": False, "codec": codec, "state": "ready", "lines": [], "unreadable": True,
                "analysis": res.view() if res is not None else None}
    key, _ = X.file_key(item.src)
    extra = () if str(sub_id) in X.default_ids(item, want) else (str(sub_id),)
    rk = (key, want, tuple(extra))
    with _reads_lock:
        st = _reads.get(rk)
        if st and st["state"] == "error":
            _reads.pop(rk)         # reported once; the next ask tries again
            raise c.ClipError(st["error"], status=st["status"] or 500)
    st = _start_ingest(item, want, extra)
    return JSONResponse({"image": False, "codec": codec, **_read_view(st)}, status_code=202)
