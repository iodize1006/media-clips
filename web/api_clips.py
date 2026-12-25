"""Routes: clips, GIFs, jobs, Keep in vault, smaller copies, delete, recent clips."""
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from fastapi import Depends, Query
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
import clipper as c
import encoders as E
import gif as G
import smaller as SM
import worker as WK
import limits as LM
from fastapi import APIRouter
from web import common as CM
from web import access as AC
from web import plex as PX
from web import jobs as JB
from web import api_play as APL


router = APIRouter()


@router.post("/api/clips", status_code=202)
def create_clip(req: JB.ClipRequest, acct: str = Depends(AC.account)):
    if req.vault and acct != str(c.OWNER_PLEX_ID):
        raise c.ClipError("Only temporary clips here.", status=403)
    if req.vault and not c.vault_on():
        raise c.ClipError("Keep in vault is off: no /clips folder is mounted.", status=409)
    length = req.end - req.start
    gif = req.format == "gif"
    # The account's limits (limits.py): checked before the item is even opened,
    # and the job cap again atomically when the job is queued (submit).
    # A GIF is small whatever the resolution picker says.
    test = {"max_clip_seconds": req.test_max_seconds, "confirm_above_seconds": req.test_confirm_seconds}
    # Adjust clip: the temporary clip being adjusted goes when this one is
    # done, so it isn't counted against the held-clip cap (as Make smaller).
    # Only the account's own finished temporary clip; anything else (expired,
    # a vault clip, someone else's) is just a new clip.
    old = JB._jobs.jobs.get(req.replaces) if req.replaces and not req.vault else None
    if not (old and str(old["meta"].get("owner")) == str(acct) and old["state"] == "done"
            and old["meta"]["dest"] == "share"):
        old = None
    # A vault export (the owner's) never counts against the temporary-clip
    # cap, which the owner can have too.
    held, nxt = (0, None) if req.vault else JB._jobs.room(acct)
    L = LM.check(acct, length, 480 if gif else req.height, JB._jobs.active(acct),
                 max(0, held - 1) if old else held, test=test, next_free=nxt)
    held_cap = 0 if req.vault else (L["max_temp_clips"] + 1) if old and L.get("max_temp_clips") else L["max_temp_clips"]
    extra = {"replaces": req.replaces, "replaces_as": "adjust"} if old else {}
    item = PX._get_item(acct, req.row_id, req.rating_key, req.session_key, library_key=req.library_key)
    if req.session_key and req.rating_key is not None and str(item.rating_key) != str(req.rating_key):
        # Autoplay moved the session on to another item since the Clip
        # screen opened: never export the new one at the old one's times.
        raise c.ClipError(f"Playback moved on to {item.tag_title}. Open the clip again from History.", status=409)
    confirm_above = L["confirm_above_seconds"]
    if gif:
        caption = ([ln.model_dump() for ln in req.caption] if req.caption is not None
                   else G.default_caption(item.src, req.start, req.end, WK.WANT))
        p = c.plan(item, req.start, req.end, dest="vault" if req.vault else "share", fmt="gif", caption=caption)
        return JB._jobs.submit(p, {**JB._meta(p, JB._route(req.row_id, req.rating_key, req.session_key, req.library_key), acct),
                                **extra}, cap=L["max_jobs"], held_cap=held_cap,
                            cap_shown=L.get("max_temp_clips"))
    if confirm_above and length > confirm_above and not req.confirmed:
        # Catches a mistyped timestamp; the UI resends with confirmed=true.
        return JSONResponse({"confirm": f"This is a long clip ({c.short_time(max(length, 0))})"},
                            status_code=409)
    # plan() validates everything here (range, a source that can't be clipped,
    # tracks), so mistakes come back from Save itself rather than from a
    # failed job later. The saved date-time is fixed here: the moment Save
    # was tapped.
    sub_id, subs = APL._default_sub_id(item, req.subs, req.sub_id), req.subs
    if sub_id == APL.OFF:
        sub_id, subs = None, False       # nothing written for the voices heard, no signs track
    p = c.plan(item, req.start, req.end, subs=subs, sub_id=sub_id,
               dest="vault" if req.vault else "share", height=req.height,
               audio_index=req.audio_index, attrib=req.attrib)
    return JB._jobs.submit(p, {**JB._meta(p, JB._route(req.row_id, req.rating_key, req.session_key, req.library_key), acct),
                            **extra}, cap=L["max_jobs"], held_cap=held_cap,
                            cap_shown=L.get("max_temp_clips"))


@router.get("/api/gif/caption")
def gif_caption(start: float = Query(ge=0, allow_inf_nan=False), end: float = Query(gt=0, allow_inf_nan=False), row_id: int | None = None,
                rating_key: int | None = None, session_key: str | None = None, library_key: int | None = None,
                acct: str = Depends(AC.account)):
    """The caption a GIF of start..end gets by default: the clip's dialogue
    from the index (OCR'd image subtitles too), for the Caption field to
    start from. Also the GIF limits, so the page needn't hard-code them."""
    item = PX._get_item(acct, row_id, rating_key, session_key, library_key=library_key)
    return {"lines": G.default_caption(item.src, start, end, WK.WANT),
            "max_seconds": G.GIF_MAX_SECONDS, "fps": G.GIF_FPS}


_bars_warming = set()           # sources whose film bars are being read ahead
_bars_warm_lock = threading.Lock()
BARS_WARM_MAX = 2               # read-aheads at once, server-wide


@router.post("/api/gif/bars")
def gif_bars(row_id: int | None = None, rating_key: int | None = None, session_key: str | None = None,
             library_key: int | None = None, acct: str = Depends(AC.account)):
    """Read the film's black bars ahead of a GIF preview: the page asks when
    GIF is switched on, so the play tap doesn't wait the few seconds the
    film samples take (gif.warm_film). Answers at once; the read runs in the
    background at low priority, once per file at a time, and is saved, so
    later asks for the same rip cost nothing."""
    item = PX._get_item(acct, row_id, rating_key, session_key, library_key=library_key)
    with _bars_warm_lock:
        if item.src in _bars_warming:
            return {"started": True}            # already being read
        if len(_bars_warming) >= BARS_WARM_MAX:
            return {"started": False}           # the page asks again next time GIF is shown
        _bars_warming.add(item.src)

    def run():
        try:
            G.warm_film(item)
        except Exception as e:          # a read-ahead never matters enough to surface
            CM.log.warning("gif: bars read-ahead of %s failed: %s", os.path.basename(item.src), e)
        finally:
            with _bars_warm_lock:
                _bars_warming.discard(item.src)
    threading.Thread(target=run, name="gif-bars-ahead", daemon=True).start()
    return {"started": True}


@router.get("/api/gif/font")
def gif_font(acct: str = Depends(AC.account)):
    """The caption font (Anton, SIL Open Font License), so the page can draw
    a GIF's caption over its preview in the same face the GIF burns in."""
    return FileResponse(os.path.join(G.FONT_DIR, "Anton-Regular.ttf"), media_type="font/ttf",
                        headers={"Cache-Control": "private, max-age=604800"})


@router.get("/api/jobs/{job_id}")
def job_status(job_id: str, acct: str = Depends(AC.account)):
    AC._owned(JB._jobs.jobs.get(job_id), acct)
    view = JB._jobs.view(job_id)
    if view is None:
        raise c.ClipError("unknown clip (deleted, expired, or over a day old)", status=404)
    if acct != str(c.OWNER_PLEX_ID):
        view["error"] = CM.scrub(view["error"])
    # A keep lost to a restart: offered again, as in Recent clips (otherwise
    # the Done screen reads In vault while the clip expires).
    if view["kept_job"] and JB._jobs.view(view["kept_job"]) is None and _kept_gone(job_id) is None:
        view["kept_job"] = None
    return AC.granted(acct, view)


def download_name(name, actual):
    """The Done screen's File row: a name typed for the download, made safe
    (no folders, control characters or reserved marks; 150 characters at
    most), always ending in the file's own extension. Empty: the file's own name."""
    ext = os.path.splitext(actual)[1]
    base = os.path.splitext(name or "")[0] if (name or "").lower().endswith(ext.lower()) else (name or "")
    base = re.sub(r'[\x00-\x1f\x7f/\\:*?"<>|]+', " ", base)
    base = re.sub(r"\s+", " ", base).strip(" .")[:150].strip(" .")
    return base + ext if base else actual


@router.get("/api/jobs/{job_id}/file")
def job_file(job_id: str, download: bool = False, name: str = "", acct: str = Depends(AC.account)):
    """The finished clip: inline for the Done screen's player, or as a
    download with ?download=1, named ?name= if one was typed."""
    job = AC._owned(JB._jobs.jobs.get(job_id), acct)
    if not job or job["state"] != "done" or not os.path.isfile(job["final"] or ""):
        raise c.ClipError("clip not ready, or its file is gone", status=404)
    name = download_name(name, os.path.basename(job["final"]))
    mime = "image/gif" if name.lower().endswith(".gif") else "video/mp4"
    if download:
        return FileResponse(job["final"], media_type=mime, filename=name)
    # filename* (RFC 5987) for names outside Latin-1 (titles in Japanese,
    # curly quotes): a plain header can't carry them and the response fails.
    return FileResponse(job["final"], media_type=mime, filename=name, content_disposition_type="inline")


def _source_item(back, acct):
    """The source item again, from a job's route (a re-encode keep after a
    restart). A Now playing item works only while its session (or the
    30-minute cache) lasts."""
    kind, *rest = back.split("/")
    if kind == "now":
        return PX._get_item(acct, session_key=urllib.parse.unquote(rest[0]))
    if kind == "lib":
        return PX._get_item(acct, library_key=rest[0])
    return PX._get_item(acct, row_id=rest[0], rating_key=rest[1])


@router.post("/api/jobs/{job_id}/keep", status_code=202)
def keep_in_vault(job_id: str, acct: str = Depends(AC.account)):
    """Keep a finished share-only clip in the vault. Same codec for share and vault
    (the default): copy it into the show's vault folder, no re-cut, no
    source needed (works after a restart). Codecs differ: queue a re-encode
    from the source to the vault codec. Either way the filename and embedded
    date keep the original Export time, and the answer is a job (already
    done for a copy). Keeping twice returns the first kept clip. The share
    copy is left to expire on schedule."""
    if acct != str(c.OWNER_PLEX_ID):
        raise c.ClipError("Keep in vault is the server owner's.", status=403)
    if not c.vault_on():
        raise c.ClipError("Keep in vault is off: no /clips folder is mounted.", status=409)
    with JB._keep_lock:
        job = AC._owned(JB._jobs.jobs.get(job_id), acct)
        if job["state"] != "done":
            raise c.ClipError("clip not ready, or unknown job", status=404)
        m = job["meta"]
        if m["dest"] != "share":
            raise c.ClipError("this clip is already in the vault")
        if job["kept"]:
            kept = JB._jobs.view(job["kept"])
            if kept and kept["state"] not in ("error", "cancelled"):
                return kept
        if not os.path.isfile(job["final"] or ""):
            raise c.ClipError("the temporary clip has expired; export it again", status=404)
        vm = {**m, "dest": "vault", "target": m["vault_target"], "kept_from": job_id}
        # A GIF is the same file in both places: always a copy.
        # Copied when the file is already in the vault's codec (H.264 or
        # HEVC), whichever encoder made it; re-encoded only for a codec change.
        if m["encoder"] == "gif" or E.is_hevc(m["encoder"]) == E.is_hevc(E.encoder_for(c.OUTPUT_CODEC)):
            final = c.keep_copy(job["final"], m["vault_target"])
            view = JB._jobs.add_done(vm, final)
            CM.log.info("clip %s kept in vault by copy as %s: %s", job_id, view["id"], final)
        else:
            # Same range, subtitle track, resolution and saved time as the share clip.
            item = job["plan"].item if job["plan"] else _source_item(m["back"], acct)
            subs_args = {"sub_id": m["sub_id"]} if m["sub_id"] is not None else {"subs": False}
            vp = c.plan(item, m["start"], m["end"], dest="vault",
                        saved=datetime.fromisoformat(m["saved"]),
                        quality=m["quality"], height=m["height"],
                        audio_index=m.get("audio_index"), attrib=m.get("attrib"), **subs_args)
            view = JB._jobs.submit(vp, {**vm, "target": vp.target, "encoder": vp.encoder})
            CM.log.info("clip %s kept in vault by re-encode (%s -> %s) as %s",
                     job_id, m["encoder"], vp.encoder, view["id"])
        job["kept"] = view["id"]
    JB._jobs.save(job_id)
    return view


class SmallerRequest(BaseModel):
    target: int    # bytes: one of smaller.LIMITS


@router.post("/api/jobs/{job_id}/smaller", status_code=202)
def make_smaller(job_id: str, req: SmallerRequest, acct: str = Depends(AC.account)):
    """Make smaller (Done screen): the same clip again as a temporary MP4
    sized to land under a messaging limit (smaller.py). The copy it came
    from is deleted once the new one is done (Jobs._replace); a vault copy
    stays. The account's limits apply as to any export."""
    job = AC._owned(JB._jobs.jobs.get(job_id), acct)
    if job["state"] != "done":
        raise c.ClipError("clip not ready, or unknown job", status=404)
    m = job["meta"]
    if m["dest"] != "share" or m.get("format", "mp4") != "mp4":
        raise c.ClipError("Make smaller is for temporary video clips.")
    if not os.path.isfile(job["final"] or ""):
        raise c.ClipError("the temporary clip has expired; export it again", status=404)
    opt = next((o for o in SM.options(JB._size(job["final"]), m["end"] - m["start"], JB._max_h(m))
                if o["target"] == req.target), None)
    if not opt or not opt["fits"]:
        raise c.ClipError("This clip can't be made that small.")
    v, a = SM.budget(req.target, m["end"] - m["start"])
    # The old copy goes when this one is done, so it isn't counted against the held-clip cap.
    held, nxt = JB._jobs.room(acct)
    L = LM.check(acct, m["end"] - m["start"], opt["height"], JB._jobs.active(acct), max(0, held - 1), next_free=nxt)
    item = job["plan"].item if job["plan"] else _source_item(m["back"], acct)
    subs_args = {"sub_id": m["sub_id"]} if m["sub_id"] is not None else {"subs": False}
    p = c.plan(item, m["start"], m["end"], dest="share", saved=datetime.fromisoformat(m["saved"]),
               height=opt["height"], audio_index=m.get("audio_index"), attrib=m.get("attrib"),
               kbps=v, akbps=a, **subs_args)
    p.size_cap = req.target                        # checked after the encode (clipper.encode)
    meta = {**JB._meta(p, m["back"], acct), "replaces": job_id}
    view = JB._jobs.submit(p, meta, cap=L["max_jobs"], held_cap=(L["max_temp_clips"] + 1) if L.get("max_temp_clips") else 0,
                           cap_shown=L.get("max_temp_clips"))
    CM.log.info("clip %s: making it smaller (under %d bytes, %dp, %d+%d kbps) as %s",
             job_id, req.target, opt["height"], v, a, view["id"])
    return view


@router.delete("/api/jobs/{job_id}")
def delete_clip(job_id: str, acct: str = Depends(AC.account)):
    """Two uses, one route:
    Cancel export: a queued or encoding job is stopped (cancelled: true);
    the job stays as "cancelled" so the Done screen can say so.
    Adjust clip: a finished temporary clip and its record are removed
    straight away instead of at expiry, before re-cutting (deleted: true).
    A Cancel export that lands just after the encode finished does this
    too, so the clip is gone either way.
    Vault clips (kept copies included) are never deleted here; that's done
    in Immich."""
    job = AC._owned(JB._jobs.jobs.get(job_id), acct)
    if job["state"] in ("queued", "encoding"):
        state = JB._jobs.cancel(job_id)
        if state in ("queued", "encoding"):
            return {"cancelled": True}
    if job["state"] in ("cancelled", "error"):
        return {"cancelled": True}
    with JB._keep_lock:
        job = JB._jobs.jobs.get(job_id)
        if not job or job["state"] != "done":
            raise c.ClipError("clip not ready, or unknown job", status=404)
        if job["meta"]["dest"] != "share":
            raise c.ClipError("vault clips are deleted in the vault folder")
        try:
            os.remove(job["final"])
        except FileNotFoundError:
            pass
        except OSError as e:
            raise c.ClipError(f"couldn't delete the clip: {e}", status=500) from e
        JB._jobs.forget(job_id)
    CM.log.info("clip %s deleted: %s", job_id, job["final"])
    return {"deleted": True}


@router.get("/api/recent")
def recent(acct: str = Depends(AC.account)):
    """Recent clips: exports queued or encoding, every temporary clip
    still on disk, and vault clips until the expiry setting after their export
    (the same window as the temporary copy, so a kept clip leaves the list
    when its temporary one would have). A kept clip is shown as its
    temporary one while that is still around (kept_state says how the keep
    went). Newest first."""
    with JB._jobs.cv:
        ids = [j for j, v in JB._jobs.jobs.items() if str(v["meta"].get("owner")) == acct]
        saved = {j: JB._jobs.jobs[j]["meta"].get("saved") for j in ids}
    views = {v["id"]: v for v in map(JB._jobs.view, ids) if v}
    cutoff = time.time() - CM.ttl_seconds()
    keep = []
    for v in views.values():
        if v["state"] in ("error", "cancelled"):
            continue
        if v["state"] == "done":
            if v["dest"] == "share" and v["expires"] is None:
                continue                                   # file gone, sweeper not run yet
            if v["dest"] == "vault":
                try:   # export time; a kept copy carries its temporary clip's
                    t = datetime.fromisoformat(saved[v["id"]]).timestamp()
                except (TypeError, ValueError):
                    t = v["created"]
                if t < cutoff:
                    continue
        keep.append(v)
    shown = {v["id"] for v in keep}
    out = [v for v in keep if v["kept_from"] not in shown]
    for v in out:
        k = views.get(v["kept_job"]) if v["kept_job"] else None
        v["kept_state"] = k["state"] if k else (_kept_gone(v["id"]) if v["kept_job"] else None)
    out.sort(key=lambda v: v["created"], reverse=True)
    return AC.granted(acct, {"clips": out})


def _kept_gone(job_id):
    """How a keep whose job is no longer known went: "done" when its vault
    file is there (the job was pruned after a day, as vault records are),
    else None (it never finished: a restart mid-keep, or an older record
    that still links a failed keep), so the clip offers Keep in vault again
    instead of reading In vault while it expires."""
    with JB._jobs.cv:
        job = JB._jobs.jobs.get(job_id)
        target = (job or {}).get("meta", {}).get("vault_target")
    return "done" if target and os.path.isfile(target) else None
