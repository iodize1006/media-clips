"""Routes: /admin's dialogue index card, gaps, reports, track marks and labels."""
import os
import sqlite3
import threading
import time
from fastapi import Depends, Path, Query
from pydantic import BaseModel, Field
import auth as AU
import clipper as c
import index_db as IX
import indexer as X
import ingest as IG
import itemids as ID
import listen as LS
import worker as WK
import settings as S
import reports as RP
import servers as MS
import libaccess as LA
from fastapi import APIRouter
from web import common as CM
from web import access as AC
from web import plex as PX
from web import titles as TT
from web import indexwork as IW
from web import readopen as RO
from web import replaced as RL


router = APIRouter()


class IndexScope(BaseModel):
    scope: str
    key: str | None = None
    label: str | None = Field(None, max_length=200)


def _scope_error(fn, *a):
    try:
        return fn(*a)
    except WK.ScopeError as e:
        raise c.ClipError(str(e)) from e


@router.get("/api/admin/tautulli")
def admin_tautulli():
    """Tautulli's setup (without it: the owner's), checked now, for the
    warning at the top of /admin."""
    e = c.tautulli_check()
    return {"ok": e is None, "tautulli": MS.tracker(), "reason": e.reason if e else None, "error": str(e) if e else None}


@router.get("/api/admin/media-folders")
def admin_media_folders():
    """Library folders this container can't clip from (c.unmounted_folders),
    for the warning at the top of /admin. Empty while the media server can't
    be read: that shows up everywhere else."""
    try:
        bad = c.unmounted_folders()
    except Exception:
        bad = []
    return {"missing": [{"title": t, "folder": f, "why": w} for t, f, w in bad]}


@router.get("/api/admin/index")
def admin_index():
    """Worker state, index counts, the library's size and the folders a scope can name."""
    con = IX.open_index()
    try:
        counts = WK.counts(con)
        counts["reports_open"] = RP.count_open(con)
        match = LS.view(con)
    finally:
        con.close()
    try:
        movies, episodes = PX._library_totals()
        library = {"movies": movies, "episodes": episodes}
    except c.ClipError:
        library = None
    try:
        folders = IW._worker.source.folders()
    except c.ClipError as e:
        CM.log.warning("index admin: folders: %s", e)
        folders = []
    w = IW._worker.view()
    try:
        model = LS.model_status(fetching=w["match"].get("state") == "fetching")
    except Exception as e:
        model = {"state": "error", "bytes": 0, "total": LS.MODEL_BYTES, "error": f"{type(e).__name__}: {e}"}
    return {"worker": w, "counts": counts, "library": library, "folders": folders,
            "server": CM.SERVER_NAME, "match": match, "model": model, "setup": setup_pending(w)}


# ----- Set up card -----
# Three first-run questions on /admin, each answered once and stored in the
# settings database's meta table. A row also counts as answered when the
# install already dealt with it (the background index or Match subtitles to
# audio switched on, the default limits changed), so a running server never
# gets asked about something it has set up.
SETUP_ROWS = ("index", "match", "limits")
LIMIT_SETTINGS = ("default_max_height", "default_max_clip_seconds", "default_confirm_above_seconds",
                  "default_max_temp_clips", "apply_to_owner")


def setup_pending(w=None):
    """The Set up rows still unanswered, in order. None when nothing can be
    stored (no settings database): no card, rather than one that comes back."""
    w = w or IW._worker.view()
    try:
        done = S.meta_get(["setup_" + r for r in SETUP_ROWS])
        history = {"index": w["scope"]["scope"] == "all",
                   "match": bool((w.get("match") or {}).get("on")),
                   "limits": any(S.stored(k) for k in LIMIT_SETTINGS)}
        out = []
        for r in SETUP_ROWS:
            if "setup_" + r in done:
                continue
            if history[r]:
                S.meta_set("setup_" + r, "already")
                continue
            out.append(r)
        return out
    except sqlite3.Error as e:
        CM.log.warning("admin: set up card: %s", e)
        return None


class SetupAnswer(BaseModel):
    row: str = Field(pattern=r"^(index|match|limits)$")
    answer: str = Field(pattern=r"^(on|off|keep|change)$")


@router.put("/api/admin/setup")
def admin_setup(req: SetupAnswer):
    """Answer one Set up row. On switches its task on (the same as its
    switch); Leave off, Keep and Change only record the answer."""
    ok = {"index": ("on", "off"), "match": ("on", "off"), "limits": ("keep", "change")}[req.row]
    if req.answer not in ok:
        raise c.ClipError(f"{req.row} takes {' or '.join(ok)}.")
    if req.answer == "on" and req.row == "index":
        _scope_error(IW._worker.set_scope, "all", None, None)
    elif req.answer == "on" and req.row == "match":
        IW._worker.set_match(True)
    try:
        S.meta_set("setup_" + req.row, req.answer)
    except sqlite3.Error as e:
        raise c.ClipError(f"Couldn't save the answer: {e}", status=500) from e
    CM.log.info("admin: set up: %s → %s", req.row, req.answer)
    return admin_index()


@router.delete("/api/admin/index/model")
def admin_index_model_remove():
    """Remove model: only with Match subtitles to audio Off (it would be
    fetched again at once)."""
    mt = IW._worker.view()["match"]
    if mt.get("on"):
        raise c.ClipError("Switch Match subtitles to audio off first.", status=409)
    # The worker lets the model go itself once it's Off; until then (a
    # download or a listen finishing) it's in use.
    # _model_busy: a fetch or load still running after the switch went Off
    # (Off sets the state to "off" at once).
    if IW._worker._ear is not None or getattr(IW._worker, "_model_busy", False) \
            or mt.get("state") in ("fetching", "loading", "matching"):
        raise c.ClipError("The speech model is still in use. Try again in a moment.", status=409)
    try:
        LS.remove_model()
    except OSError as e:
        raise c.ClipError(f"Couldn't remove the speech model: {e}", status=500) from e
    CM.log.info("admin: speech model removed (%s)", LS.MODELS_DIR)
    return admin_index()


@router.put("/api/admin/index/scope")
def admin_index_scope(req: IndexScope):
    _scope_error(IW._worker.set_scope, req.scope, req.key, req.label)
    return admin_index()


@router.post("/api/admin/index/stop")
def admin_index_stop():
    IW._worker.stop()
    return admin_index()


@router.post("/api/admin/index/estimate")
def admin_index_estimate(req: IndexScope):
    _scope_error(IW._worker.estimate, req.scope, req.key, req.label)
    return admin_index()


@router.post("/api/admin/index/reclean")
def admin_index_reclean():
    IW._worker.request_reclean()
    return admin_index()


class RunAnyway(BaseModel):
    on: bool = True


@router.post("/api/admin/index/run-anyway")
def admin_index_run_anyway(req: RunAnyway):
    """Don't pause for streams for the rest of this run (or pause again)."""
    IW._worker.run_anyway(req.on)
    return admin_index()


class OcrSwitch(BaseModel):
    on: bool


class RunSwitch(BaseModel):
    run: bool


@router.put("/api/admin/index/during-playback")
def admin_index_during_playback(req: RunSwitch):
    """Run during playback: keep reading while anything streams (run: true),
    or pause (the default). Saved; applies to every run."""
    IW._worker.set_run_during_playback(req.run)
    return admin_index()


@router.put("/api/admin/index/ocr")
def admin_index_ocr(req: OcrSwitch):
    """Read image subtitles (PGS) with OCR in the background worker."""
    IW._worker.set_ocr(req.on)
    return admin_index()


class MatchSwitch(BaseModel):
    on: bool


@router.put("/api/admin/index/match")
def admin_index_match(req: MatchSwitch):
    """Match subtitles to audio (Whisper): Off by default; On fetches the
    model and listens in the background."""
    IW._worker.set_match(req.on)
    return admin_index()


@router.post("/api/admin/index/reread")
def admin_index_reread():
    """Read again what the last re-clean couldn't do from stored tracks."""
    IW._worker.request_reread()
    return admin_index()


class IndexNext(BaseModel):
    rating_key: str = Field(pattern=r"^\d{1,12}$")


def _next_target(rating_key):
    """(key, kind, title) Index next queues for an item: a movie itself, an
    episode or season its show."""
    m = (PX._md_list(f"/library/metadata/{rating_key}") or [None])[0]
    if not m or m.get("type") not in ("movie", "show", "episode", "season"):
        raise c.ClipError("not a movie or show", status=404)
    if m["type"] == "movie":
        key, kind = str(m["ratingKey"]), "movie"
        title = f"{m.get('title') or ''} ({m['year']})" if m.get("year") else (m.get("title") or "")
    else:
        key = str(m.get("grandparentRatingKey") if m["type"] == "episode" else m.get("parentRatingKey") if m["type"] == "season"
                  else m["ratingKey"])
        kind = "show"
        title = m.get("grandparentTitle") if m["type"] == "episode" else m.get("parentTitle") if m["type"] == "season" \
            else m.get("title")
    return key, kind, title or ""


@router.post("/api/admin/index/next")
def admin_index_next(req: IndexNext):
    """Index next: a movie or show read before the rest of the worker's
    queue, whatever the scope. An episode queues its show."""
    key, kind, title = _next_target(req.rating_key)
    _scope_error(IW._worker.queue_next, key, kind, title)
    return admin_index()


@router.get("/api/admin/index/next/check")
def admin_index_next_check(rating_key: str = Query(pattern=r"^\d{1,12}$")):
    """Whether Index next would read anything for this item: offered only
    when the movie (or the episode's show) has files not done (unread,
    changed, older rules, OCR owed). queued: it's on the Up next list
    already."""
    key, kind, _ = _next_target(rating_key)
    w = IW._worker
    if w.next_queued(key):
        return {"offered": True, "queued": True}
    # A long show's plan stats every episode on the share: one answer per
    # show for NEXT_CHECK_TTL, whichever episode asked.
    hit = _next_checks.get(key)
    if hit and time.time() - hit[0] < NEXT_CHECK_TTL:
        return {"offered": hit[1], "queued": False}
    entries = w.source.entries("item" if kind == "movie" else "show", key)
    con = IX.open_index()
    try:
        queue, _ = WK.plan(entries, con, w.want)
    finally:
        con.close()
    if len(_next_checks) > 500:
        _next_checks.clear()
    _next_checks[key] = (time.time(), bool(queue))
    return {"offered": bool(queue), "queued": False}


NEXT_CHECK_TTL = 120
_next_checks = {}                  # show or movie key -> (when, offered)


@router.delete("/api/admin/index/next/{key}")
def admin_index_next_drop(key: str = Path(pattern=r"^\d{1,12}$")):
    IW._worker.drop_next(key)
    return admin_index()


@router.post("/api/admin/index/retry")
def admin_index_retry():
    con = IX.open_index()
    try:
        n = WK.retry_errors(con)
    finally:
        con.close()
    IW._worker.nudge()
    CM.log.info("index admin: %d error row(s) cleared for retry", n)
    return admin_index()


@router.get("/api/admin/index/gaps")
def admin_index_gaps(reason: str | None = Query(None, max_length=16), q: str | None = Query(None, max_length=200),
                     show: str | None = Query(None, pattern=r"^\d{1,12}$"), offset: int = Query(0, ge=0),
                     type: str | None = Query(None, pattern=r"^(movie|show)$")):
    """Files with no indexed text, grouped by show (worker.gaps), 50 at a time;
    type narrows to movies or shows."""
    if reason is not None and reason not in WK.REASON_LABEL:
        raise c.ClipError(f"unknown reason {reason}", status=400)
    con = IX.open_index()
    try:
        d = WK.gaps(con, reason=reason, q=q, show=show, offset=offset, type=type)
        if 0 < d.get("labelling", 0) <= IW.LABEL_NOW:
            # A few new unnamed rows (the one-time back-fill is done or nearly):
            # name them now rather than list file names until the next start.
            try:
                WK.backfill_labels(con, IW._label_fetch, gaps_only=True)
                d = WK.gaps(con, reason=reason, q=q, show=show, offset=offset, type=type)
            except Exception as e:
                CM.log.warning("index: naming gap rows: %s", e)
    finally:
        con.close()
    d["offset"] = offset
    d["reason_labels"] = dict(WK.REASONS)
    return d


@router.get("/api/admin/index/shows")
def admin_index_shows(q: str = Query(min_length=1, max_length=200)):
    """Shows matching q, for the one-show scope."""
    return {"rows": [{"rating_key": str(m["ratingKey"]), "title": m.get("title") or "",
                      "year": m.get("year"), "episodes": int(m.get("leafCount") or 0)}
                     for m in TT._title_search(q.strip())["show"]]}


# ---------- Report wrong dialogue ----------
# Dialogue mode's ⓘ → Report wrong dialogue; /admin's Reports card skips
# the track, reads the file again, or dismisses (reports.py).

class DialogueReport(BaseModel):
    rating_key: str = Field(pattern=r"^\d{1,12}$")
    stream_id: str | None = Field(None, pattern=r"^\d{1,12}$")
    language: str | None = Field(None, max_length=8)
    reason: str = Field(max_length=32)
    note: str | None = Field(None, max_length=500)
    at_ms: int | None = Field(None, ge=0, le=100 * 3600 * 1000)


def _item_title(m):
    if m and m.get("type") == "episode":
        return (f"{m.get('grandparentTitle') or ''} S{int(m.get('parentIndex') or 0):02d}"
                f"E{int(m.get('index') or 0):02d} · {m.get('title') or ''}")
    if m:
        return f"{m.get('title') or ''}" + (f" ({m['year']})" if m.get("year") else "")
    return None


@router.post("/api/index/report")
def index_report(req: DialogueReport, acct: str = Depends(AC.account)):
    """File a report about the lines Dialogue mode listed for an item."""
    m = PX._metas([req.rating_key]).get(req.rating_key)
    if m is None:
        raise c.ClipError("That item isn't in the library any more.", status=404)
    LA.require(acct, m)            # only items in the account's libraries
    try:
        path = m["Media"][0]["Part"][0].get("file")
    except (KeyError, IndexError, TypeError):
        path = None
    if path:
        path = os.path.realpath(path)           # files.path and the skips are keyed by the real path
    ID.remember([m])                            # so the report outlives this item number
    con = IX.open_index()
    try:
        rid = RP.add(con, req.rating_key, req.reason, acct, path=path, stream_id=req.stream_id,
                     language=IG.lang_norm(req.language) if req.language else None,
                     title=_item_title(m), note=req.note, at_ms=req.at_ms)
    except RP.ReportError as e:
        raise c.ClipError(str(e)) from e
    finally:
        con.close()
    CM.log.info("dialogue report %s from %s: %s, %s", rid, acct, req.reason, _item_title(m))
    return {"ok": True, "id": rid}


class ReportAction(BaseModel):
    action: str = Field(max_length=16)


def _report_keys():
    con = IX.open_index()
    try:
        return RP.open_keys(con)
    finally:
        con.close()


@router.get("/api/admin/index/reports")
def admin_index_reports(state: str = "open"):
    if state == "open":
        RL.follow_quietly(_report_keys())
    con = IX.open_index()
    try:
        rows = RP.rows(con, state)
        n_open = RP.count_open(con)
    finally:
        con.close()
    names = AU.usernames({r["account"] for r in rows if r["account"]})
    moves = ID.moves({r["rating_key"] for r in rows})
    for r in rows:
        r["replaced"] = moves.get(r["rating_key"], 0) > r["created_at"]        # reported about the file before this one
        r["reporter"] = names.get(r["account"]) or r["account"]
        r["file"] = os.path.basename(r.pop("path") or "") or None
    return {"open": n_open, "rows": rows}


@router.get("/api/admin/index/track-marks")
def admin_index_track_marks():
    """Tracks skipped or marked from Reports, each with its title and
    whether it still applies (the file unchanged since)."""
    con = IX.open_index()
    try:
        rows = RP.marks(con)
        info = {}
        for p in {r["path"] for r in rows}:
            f = con.execute("SELECT title, show_title, rating_key FROM files WHERE path = ? ORDER BY done_at DESC LIMIT 1",
                            (p,)).fetchone()
            info[p] = f or (None, None, None)
    finally:
        con.close()
    out = []
    for r in rows:
        title, show, rk = info[r["path"]]
        try:
            now = os.stat(r["path"]).st_mtime_ns
        except OSError:
            now = None
        out.append({"kind": r["kind"], "path": r["path"], "stream_id": r["stream_id"], "created_at": r["created_at"],
                    "label": RP.REASONS.get(r["what"], r["what"]) if r["kind"] == "skip" else r["what"],
                    "title": " · ".join(x for x in (show, title) if x) or None, "rating_key": rk,
                    "file": os.path.basename(r["path"]),
                    "applies": r["mtime_ns"] is None or r["mtime_ns"] == now})
    return {"rows": out}


class TrackMarkUndo(BaseModel):
    kind: str = Field(pattern="^(skip|role)$")
    path: str = Field(min_length=1, max_length=4096)
    stream_id: str = Field(min_length=1, max_length=64)


@router.post("/api/admin/index/track-marks/undo")
def admin_index_track_mark_undo(req: TrackMarkUndo):
    """Use a skipped track again, or let the rules decide about a marked one;
    the file is then re-done from its stored tracks."""
    con = IX.open_index()
    try:
        n = (RP.unskip if req.kind == "skip" else RP.unmark)(con, req.path, req.stream_id)
        row = con.execute("SELECT rating_key FROM files WHERE path = ? ORDER BY done_at DESC LIMIT 1", (req.path,)).fetchone()
    finally:
        con.close()
    if not n:
        raise c.ClipError("nothing to undo for that track", status=404)
    RO._forget_results(req.path)
    if row and row[0]:
        IW._worker.queue_reread(req.path, row[0])
    CM.log.info("dialogue: %s undone for %s track %s", req.kind, os.path.basename(req.path), req.stream_id)
    return admin_index_track_marks()


class TrackLabel(BaseModel):
    # The Clip screen's item, as /api/sub-lines takes it.
    row_id: int | None = None
    rating_key: int | None = None
    session_key: str | None = Field(None, max_length=40)
    library_key: int | None = None
    stream_id: str = Field(pattern=r"^\d{1,12}$")
    script: str | None = None           # translation | dub | commentary | signs | empty; None: take the label off
    name: str | None = Field(None, max_length=40)
    audio: int | None = Field(None, ge=0, le=99)
    lang: str = Field("eng", max_length=8)


def _relabel_files(rows):
    """A label changed: clean the show's other files again from their stored
    tracks (milliseconds each; no read, even with the worker Off). Only a
    file without stored tracks is queued for the worker to read."""
    con = IX.open_index()
    try:
        for path, rk in rows:
            RO._forget_results(path)
            try:
                it = c.index_item(rk)
                if it.src != path:
                    continue                       # replaced since: its own read covers it
                res = X.ingest_item(it, WK.WANT, read=False, skip=X.skipped_ids(con, path),
                                    roles=X.role_marks(con, path), tlabels=X.track_labels(con, it))
                if res is None:
                    IW._worker.queue_reread(path, rk)
                else:
                    X.write_index(con, it, res)
            except Exception as e:
                CM.log.warning("track label: %s: %s", os.path.basename(path), e)
    finally:
        con.close()


@router.put("/api/admin/index/track-label")
def admin_track_label(req: TrackLabel, acct: str = Depends(AC.account)):
    """Label a subtitle track by hand (the Clip screen's ⓘ, owner only):
    for every file of the show (or the movie) with the same track layout.
    This file is cleaned again at once from its stored tracks; the show's
    other files follow in the background, also from stored tracks
    (_relabel_files). Answers this file's analysis."""
    item = PX._get_item(acct, req.row_id, req.rating_key, req.session_key, library_key=req.library_key)
    want = IG.lang_norm(req.lang) or "eng"
    con = IX.open_index()
    try:
        # The label is keyed by this file's track layout: looked up now if
        # the matching pass hasn't reached the file.
        LS.layout_now(con, item.src, item.rating_key, X.label_scope(item), IW._worker.source.streams)
        scope = X.set_track_label(con, item, req.stream_id, req.script, req.name, req.audio)
        RO._forget_results(item.src)
        res = X.ingest_item(item, want, read=False, skip=X.skipped_ids(con, item.src),
                            roles=X.role_marks(con, item.src), tlabels=X.track_labels(con, item))
        if res is not None:
            RO._remember(res)
            if want == WK.WANT:
                X.write_index(con, item, res)
        # The show's other files (by the index's own show key too: rows
        # whose files.show_key was never filled in).
        others = con.execute(
            "SELECT path, rating_key FROM files WHERE language = ? AND path != ? AND (show_key = ? OR rating_key = ?"
            " OR path IN (SELECT path FROM media WHERE show_key = ?))",
            (WK.WANT, item.src, scope, scope, scope)).fetchall()
    finally:
        con.close()
    if others:
        threading.Thread(target=_relabel_files, args=(others,), name="track-label", daemon=True).start()
    CM.log.info("track label: %s track %s -> %s (%s); %d more files to clean again", scope, req.stream_id,
             req.script or "none", req.name or "", len(others))
    return {"ok": True, "queued": len(others), "analysis": res.view() if res else None}


@router.post("/api/admin/index/reports/{report_id}")
def admin_index_report_action(report_id: int, req: ReportAction):
    con = IX.open_index()
    try:
        rep = RP.resolve(con, report_id, req.action)
    except RP.ReportError as e:
        raise c.ClipError(str(e)) from e
    finally:
        con.close()
    if req.action in ("skip", "reread", "mark_dialogue", "mark_commentary") and rep["path"]:
        if req.action == "reread":
            X.forget_raw(rep["path"])
        RO._forget_results(rep["path"])
        IW._worker.queue_reread(rep["path"], rep["rating_key"])
    CM.log.info("dialogue report %s: %s", report_id, req.action)
    return admin_index_reports()
