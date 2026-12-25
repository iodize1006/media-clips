"""Video preview jobs, shot cuts and stills, with their per-account limits."""
import hashlib
import math
import os
import shutil
import subprocess
import tempfile
import threading
import time
import traceback
import uuid
from contextlib import contextmanager
from fastapi import Depends, Path, Query
from fastapi.responses import FileResponse, Response
import attribution as A
import auth as AU
import clipper as c
import cuts as CU
import gif as G
import settings as S
import limits as LM
import telemetry as T
from fastapi import APIRouter
from web import common as CM
from web import access as AC
from web import plex as PX


router = APIRouter()


# ---------- video preview ----------
# Preview on the Clip screen plays a small video of the range with its
# audio: 360p, keyframes every half second, subtitles burned in as the
# export will have them. The page asks for the selection plus up to 2 s
# either side, so a small nudge of Start or End is still covered without a
# new render. Own lane, outside the export queue: PREVIEW_SLOTS at once
# server-wide, one per account (a newer one stops the older), files kept
# PREVIEW_KEEP seconds.

PREVIEW_SLOTS = threading.BoundedSemaphore(2)
PREVIEW_DIR = os.path.join(tempfile.gettempdir(), "video-previews")
PREVIEW_KEEP = 900
PREVIEW_PAD = 2.0                  # seconds the page may add either side
PREVIEW_RENDER = "3"               # bump when a preview's frames change: the browser caches files for 15 min
PREVIEW_MAX_SECONDS = 300          # clips up to 5:00 (the default limit for accounts); longer: no preview
PREVIEW_RATE = (20, 60)            # previews per account per this many seconds (half for anyone but the owner)
_previews = {}                     # id -> job dict (see video_preview)
_preview_lock = threading.Lock()
_preview_times = {}                # acct -> [request times]


def _preview_view(j):
    """A preview's state. Its error goes as it is to the server owner only:
    anyone else gets it without paths or ffmpeg's lines."""
    err = j.get("error")
    if err and not AU.is_owner(j.get("acct")):
        err = CM.scrub(err)
    return {"id": j["id"], "state": j["state"], "progress": round(j["progress"], 3),
            "start": j["start"], "end": j["end"], "error": err, "retry": bool(j.get("retry")),
            "url": f"/api/video-preview/{j['id']}/file" if j["state"] == "done" else None,
            # Picture and sound apart, for a player that's given the sound only up to End (c.preview_parts).
            "parts": ({"video": f"/api/video-preview/{j['id']}/video", "audio": f"/api/video-preview/{j['id']}/audio",
                       "v_off": j["parts"]["v_off"], "a_off": j["parts"]["a_off"]}
                      if j["state"] == "done" and j.get("parts") else None),
            "frames": j.get("frames") if j["state"] == "done" else None}


def _sweep_previews():
    cutoff = time.time() - PREVIEW_KEEP
    with _preview_lock:
        for k, j in list(_previews.items()):
            if j["t"] < cutoff and j["state"] in ("done", "error", "cancelled"):
                _previews.pop(k, None)
        live = {j["path"] for j in _previews.values()} | {j["tmp"] for j in _previews.values()}
        live |= {j["parts"][k] for j in _previews.values() if j.get("parts") for k in ("video", "audio")}
    try:
        for n in os.listdir(PREVIEW_DIR):
            p = os.path.join(PREVIEW_DIR, n)
            if p not in live and os.path.getmtime(p) < cutoff:
                os.remove(p)
    except OSError:
        pass


def _report_preview(j, p, message, extra=None):
    """A failed preview to /admin's Problems too (the container's log goes
    with a rebuild). Runs in the render thread, so there's no request to
    take details from."""
    detail = {"preview": j["id"], "range": f"{c.short_time(j['start'])}-{c.short_time(j['end'])}",
              "title": " ".join(x for x in (getattr(p.item, "show", ""), getattr(p.item, "ep", "")) if x) or None,
              **(extra or {})}
    T.error("server", f"video preview failed: {message}", account=j["acct"], detail=detail,
            where="previews.py:_run_preview")


def _run_preview(j, p):
    def cancelled():
        return j["state"] == "cancelled"
    try:
        with PREVIEW_SLOTS:
            if cancelled():
                return
            j["state"] = "rendering"
            tmp = j["tmp"]
            def on_proc(pr):
                j["proc"] = pr
                if cancelled():           # cancelled between Popen and here: stop it now
                    c.stop(pr)
            c.render_preview(p, tmp, on_progress=lambda f: j.__setitem__("progress", f),
                             on_proc=on_proc, cancelled=cancelled,
                             on_retry=lambda: j.__setitem__("retry", True),   # stalled: trying again (watchdog)
                             on_frames=lambda frames: j.update(frames=frames))  # GIF: the page's loop
            if j.get("frames"):
                j["start"] = j["frames"][0]     # the page's clock: the video's first frame, in source time
            os.replace(tmp, j["path"])
            j["parts"] = None if j.get("frames") else c.preview_parts(j["path"])   # a GIF's is silent
            if cancelled():                # while the parts were made: stays cancelled (never "done" without them)
                return
            j["state"], j["progress"] = "done", 1.0
    except c.ClipError as e:
        if j["state"] != "cancelled":
            j["state"], j["error"] = "error", str(e)
            CM.log.warning("video preview %s failed: %s", j["id"], e)
            _report_preview(j, p, str(e), getattr(e, "diag", None))
    except Exception as e:     # never leave the page polling a job that died
        j["state"], j["error"] = "error", f"{type(e).__name__}: {e}"
        CM.log.exception("video preview %s crashed", j["id"])
        _report_preview(j, p, j["error"], {"traceback": traceback.format_exc()[-6000:]})
    finally:
        j.pop("proc", None)
        j["t"] = time.time()
        try:
            os.remove(j["tmp"])
        except OSError:
            pass


@router.post("/api/video-preview")
def video_preview(start: float = Query(ge=0, allow_inf_nan=False), end: float = Query(gt=0, allow_inf_nan=False), sub_id: str | None = None,
                  audio_index: int | None = Query(None, ge=0, le=99),
                  row_id: int | None = None, rating_key: int | None = None, session_key: str | None = None,
                  library_key: int | None = None, gif: bool = False, acct: str = Depends(AC.account)):
    """Start (or reuse) a video preview of start..end (already padded by
    the page). Answers the job: poll GET /api/video-preview/{id} until
    state is done, then play its url. gif: at the GIF's frame rate, no
    subtitles (the page draws the caption over it and plays it muted)."""
    if gif:
        sub_id = None
    if end <= start:
        raise c.ClipError("need start < end")
    L = LM.effective(acct)
    cap = min(PREVIEW_MAX_SECONDS, L["max_clip_seconds"] or PREVIEW_MAX_SECONDS) + 2 * PREVIEW_PAD
    if end - start > cap + 0.05:
        raise c.ClipError(f"previews go up to {c.short_time(cap - 2 * PREVIEW_PAD)}")
    key = hashlib.sha1(f"{acct}|{row_id}|{rating_key}|{session_key}|{library_key}|{start:.3f}|{end:.3f}|{sub_id}"
                       f"|{audio_index}|{S.LOUDNESS_TARGET}|{int(gif)}|{PREVIEW_RENDER}"
                       .encode()).hexdigest()[:16]
    now = time.time()
    with _preview_lock:
        same = _previews.get(key)
        if same and (same["state"] in ("queued", "rendering")
                     or (same["state"] == "done" and os.path.isfile(same["path"]))):
            same["t"] = now
            return _preview_view(same)
        times = [t for t in _preview_times.get(acct, []) if now - t < PREVIEW_RATE[1]]
        if len(times) >= (PREVIEW_RATE[0] if L["admin"] else max(1, PREVIEW_RATE[0] // 2)):
            raise c.ClipError("Too many previews; wait a moment.", status=429)
        _preview_times[acct] = times + [now]
        # Held in the dict from here, so a second identical request reuses
        # it instead of starting its own.
        j = {"id": key, "acct": acct, "state": "queued", "progress": 0.0, "start": start, "end": end,
             "path": os.path.join(PREVIEW_DIR, f"{key}.mp4"), "t": now,
             "tmp": os.path.join(PREVIEW_DIR, f"{key}.{uuid.uuid4().hex[:6]}.part.mp4")}
        _previews[key] = j
    try:
        item = PX._get_item(acct, row_id, rating_key, session_key, library_key=library_key)
        # Tenths, rounded down: a padded preview's end stays inside the item.
        end = min(end, math.floor(item.duration * 10) / 10)
        p = c.plan(item, start, end, subs=sub_id is not None, sub_id=sub_id, dest="share", height=480,
                   audio_index=audio_index, check_limit=False)        # the route's own cap above already allows the padding
    except Exception:
        with _preview_lock:
            if _previews.get(key) is j:
                _previews.pop(key)
        raise
    p.height = c.PREVIEW_HEIGHT
    p.gif_preview = gif
    with _preview_lock:
        # One at a time per account: a newer preview stops the older one
        # (only now, so a request that fails above leaves the older running).
        for o in _previews.values():
            if o is not j and o["acct"] == acct and o["state"] in ("queued", "rendering"):
                o["state"] = "cancelled"
                CM.log.info("video preview %s cancelled: a newer one (%s) started on the same account", o["id"], key)
                pr = o.get("proc")
                if pr and pr.poll() is None:
                    c.stop(pr)
        j["start"], j["end"] = p.start, p.end
    os.makedirs(PREVIEW_DIR, exist_ok=True)
    threading.Thread(target=_run_preview, args=(j, p), daemon=True, name=f"preview-{key}").start()
    _sweep_previews()
    return _preview_view(j)


def _own_preview(pid, acct):
    j = _previews.get(pid)
    if not j or j["acct"] != acct:
        raise c.ClipError("no such preview", status=404)
    return j


@router.get("/api/video-preview/{pid}")
def video_preview_state(pid: str, acct: str = Depends(AC.account)):
    return _preview_view(_own_preview(pid, acct))


@router.get("/api/video-preview/{pid}/file")
def video_preview_file(pid: str, acct: str = Depends(AC.account)):
    j = _own_preview(pid, acct)
    if j["state"] != "done" or not os.path.isfile(j["path"]):
        raise c.ClipError("preview not ready", status=404)
    j["t"] = time.time()
    return FileResponse(j["path"], media_type="video/mp4", headers={"Cache-Control": "private, max-age=900"})


@router.get("/api/video-preview/{pid}/{part}")
def video_preview_part(pid: str, part: str = Path(pattern="^(video|audio)$"), acct: str = Depends(AC.account)):
    """One of the preview's two parts (see _preview_view)."""
    j = _own_preview(pid, acct)
    f = (j.get("parts") or {}).get(part)
    if j["state"] != "done" or not f or not os.path.isfile(f):
        raise c.ClipError("preview not ready", status=404)
    j["t"] = time.time()
    return FileResponse(f, media_type=f"{part}/mp4", headers={"Cache-Control": "private, max-age=900"})


CUT_RATE = (20, 60)        # /api/cuts asks per account per this many seconds
CUT_WAIT = 5.0             # seconds an ask waits for the server-wide scan before answering what's covered
_cut_lock = threading.Lock()
_cut_times, _cut_gen = {}, {}


@router.get("/api/cuts")
def shot_cuts(start: float = Query(ge=0, allow_inf_nan=False), end: float = Query(gt=0, allow_inf_nan=False), row_id: int | None = None,
              rating_key: int | None = None, session_key: str | None = None,
              library_key: int | None = None, acct: str = Depends(AC.account)):
    """Shot cuts between start and end (source seconds, at most
    cuts.MAX_SPAN), for the Refine bar's snap points. Scanned at low
    priority, one scan at a time, cached by chunk. Answers the span it
    covered (end may be cut short), the cuts and the source's frame rate
    (the page puts a snapped End half a frame before a cut). Cuts are
    [first, last] boundaries (cuts.boundaries)."""
    if end <= start:
        raise c.ClipError("need start < end")
    now = time.time()
    with _cut_lock:
        times = [t for t in _cut_times.get(acct, []) if now - t < CUT_RATE[1]]
        if len(times) >= CUT_RATE[0]:
            raise c.ClipError("Too many requests; wait a moment.", status=429)
        _cut_times[acct] = times + [now]
        mine = _cut_gen[acct] = _cut_gen.get(acct, 0) + 1
    item = PX._get_item(acct, row_id, rating_key, session_key, library_key=library_key)
    # Only this account's newest ask keeps scanning (the page moved on), and
    # none waits long in the server-wide queue: it answers what's covered.
    a, b, found = CU.window(item, start, end, prefix=c.LOW_PRIORITY, wait=CUT_WAIT,
                            cancelled=lambda: _cut_gen.get(acct) != mine)
    fr, _ = G.frame_step(item.fps)
    # Boundaries, not raw detections: a flash or impact frame is one (End
    # before its first, Start after its last); a run of drawings on 3s-4s
    # keeps only its ends (cuts.boundaries).
    return {"start": round(a, 3), "end": round(b, 3), "fps": fr,
            "cuts": [[round(x, 3), round(y, 3)] for x, y in CU.boundaries(found)]}


@router.get("/api/still")
def still(t: float = Query(ge=0, allow_inf_nan=False), row_id: int | None = None,
          rating_key: int | None = None, session_key: str | None = None,
          sub_id: str | None = None, library_key: int | None = None,
          at_start: float | None = Query(None, allow_inf_nan=False), at_parts: str | None = None,
          acct: str = Depends(AC.account)):
    """One full-resolution frame (capped at 1080p, like the clip) at t
    seconds, tone-mapped for HDR sources so it looks like the clip will.
    Text subtitles are never drawn (the Clip screen lists their lines
    instead). With sub_id naming an image track (PGS), that track is drawn
    in exactly as the encode does it: same centring, pre-roll and HDR lift.
    With at_parts (comma list) and at_start (the clip's Start), the
    attribution is drawn as the encode draws it, sized to this still."""
    with _still_gate(acct):
        return _still_frame(acct, t, row_id, rating_key, session_key, sub_id, library_key, at_start, at_parts)


# Stills: each one is its own ffmpeg in a request thread. Per account, at
# most STILL_AT_ONCE running and STILL_RATE a minute (the page asks for two
# or three at a time), and at most STILL_SERVER at once server-wide
# (otherwise 80 asked at once by one account hold every request thread, and
# everyone's requests wait behind them).
STILL_AT_ONCE = 4
STILL_RATE = (120, 60)           # stills per account per this many seconds (half for anyone but the owner)
STILL_SERVER = max(2, min(8, os.cpu_count() or 2))
STILL_WAIT = 30.0                # seconds a still waits for a server-wide slot
_still_lock = threading.Lock()
_still_running, _still_times = {}, {}
_still_slots = threading.BoundedSemaphore(STILL_SERVER)


@contextmanager
def _still_gate(acct):
    now = time.time()
    owner = AU.is_owner(acct)
    with _still_lock:
        times = [x for x in _still_times.get(acct, []) if now - x < STILL_RATE[1]]
        if _still_running.get(acct, 0) >= STILL_AT_ONCE or \
                len(times) >= (STILL_RATE[0] if owner else STILL_RATE[0] // 2):
            raise c.ClipError("Too many requests; wait a moment.", status=429)
        _still_times[acct] = times + [now]
        _still_running[acct] = _still_running.get(acct, 0) + 1
    try:
        if not _still_slots.acquire(timeout=STILL_WAIT):
            raise c.ClipError("The server is busy; wait a moment.", status=429)
        try:
            yield
        finally:
            _still_slots.release()
    finally:
        with _still_lock:
            _still_running[acct] -= 1
            if not _still_running[acct]:
                del _still_running[acct]


def _still_frame(acct, t, row_id, rating_key, session_key, sub_id, library_key, at_start, at_parts):
    item = PX._get_item(acct, row_id, rating_key, session_key, library_key=library_key)
    t = c.msecs(t)          # a snapped End's own frame is half a frame before it (snap points)
    if t >= item.duration:
        raise c.ClipError(f"{c.short_time(t)} is past the end ({c.short_time(item.duration)})")
    image_pos = None
    if sub_id is not None:
        tr = next((s for s in c.subtitle_tracks(item) if str(s["id"]) == str(sub_id)), None)
        if tr is None:
            raise c.ClipError(f"no subtitle stream with id {sub_id}", status=404)
        if tr["codec"] in c.IMAGE_SUBS and tr["pos"] is not None:
            image_pos = tr["pos"]
    tail = [_still_scale(item), "format=yuvj420p"]
    out = ["-frames:v", "1", "-c:v", "mjpeg", "-q:v", "3", "-f", "image2pipe", "pipe:1"]
    attrib = None
    if at_parts:
        try:
            attrib = A.fixed(item, fade=0)     # the attribution's look is fixed, whatever at_parts lists
        except ValueError as e:
            raise c.ClipError(f"attribution: {e}") from e
    work = tempfile.mkdtemp(prefix="still-") if attrib else None
    try:
        # GPU decode when it applies (clipper.hw_decode_why_not); a failure
        # tries once more on the CPU and keeps this file on the CPU.
        if not c.hw_decode_why_not(item):
            try:
                return _still(item, t, image_pos, tail, out, attrib, at_start, work, hw=True)
            except c.ClipError as e:
                if c.gpu_error(str(e)):
                    item.hw_failed = True
                CM.log.warning("video decode: GPU run failed on a frame of %s, retrying on the CPU: %s",
                            os.path.basename(item.src), e)
        return _still(item, t, image_pos, tail, out, attrib, at_start, work)
    finally:
        if work:
            shutil.rmtree(work, ignore_errors=True)


def _still_size(item):
    """A still's size: height capped at 1080, square pixels (a DVD's
    720x576 at 16:15 is 768x576; a JPEG has no stretch flag to carry)."""
    sw, sh = item.size or (0, 0)
    if not (sw and sh):
        return None
    oh = min(1080, sh)
    return max(2, int(round(sw * (getattr(item, "sar", 1.0) or 1.0) * oh / sh / 2)) * 2), oh


def _still_scale(item):
    if getattr(item, "sar", 1.0) != 1.0 and _still_size(item):
        return "scale={}:{},setsar=1".format(*_still_size(item))
    return "scale=-2:'min(1080,ih)'"


def _still_scales(size):
    """(video, subtitle) filters shrinking an image-sub still to its size
    (height capped at 1080, as the tail's scale does) before the tone-map.
    Fixed numbers, so the subtitle canvas never resizes mid-stream."""
    sw, sh = size or (0, 0)
    if not (sw and sh) or sh <= 1080:
        return [], []
    k = 1080 / sh
    even = lambda v: max(2, int(round(v / 2)) * 2)
    cw, ch = map(int, c.sub_canvas(sw, sh).split("x"))
    return [f"scale={even(sw * k)}:1080"], [f"scale={even(cw * k)}:{even(ch * k)}"]


def _still(item, t, image_pos, tail, out, attrib, at_start, work, hw=False):
    label_in, lab = [], ""
    # GPU decode: shrink on the GPU to the still's size (what the tail's
    # scale would give), so the tail's scale is a no-op and the tone-map
    # and PGS overlay see the same size as before.
    dl, hw_in = [], []
    if hw:
        sw, sh = item.size
        oh = max(2, min(1080, sh) // 2 * 2)      # GPU surfaces want even sizes (a 1920x817 source)
        dl, hw_in = c.hw_scale(item, max(2, int(round(sw * oh / sh / 2)) * 2), oh), c.hw_input_args()
    if attrib:
        # The still's own size (1080p cap), so the label sits as it will on
        # the clip, in proportion.
        ow, oh = _still_size(item) or (1920, 1080)
        png, margin, _ = A.render(item, at_start if at_start is not None else t, attrib, ow, oh,
                                  os.path.join(work, "label.png"))
        label_in = ["-i", png]
        lab = f";[1:v]format=rgba[lab];[b][lab]overlay={A.overlay_xy(attrib, margin)},{tail[1]}[out]"
    # As exports: interlaced sources deinterlaced first; a TS read from the
    # keyframe before t, the early part dropped after the filters (otherwise
    # a still at 5.5 s shows 6.0 s's frame, and the Clip screen's Start and
    # End disagree with the export).
    deint = [] if dl else c.deinterlace(item)
    lead = c.keyframe_lead(item, t)
    # On a TS's own clock (cuts.own_clock): ffmpeg 6.1 puts a picture-only
    # read of a TS with audio start_time off, so the output -ss lands seconds
    # early (a still at 10 s shows 5 s's frame). The frame is picked by the
    # file's own time instead.
    own = image_pos is None and CU.own_clock(item.src)
    if own:
        start0 = getattr(item, "start0", 0.0)
        deint = [f"select='gte(t,{c.ff_secs(t + start0 - 0.001)})'"] + deint
    if image_pos is None:
        # HDR: shrink to the still's size before the float tone-map, the
        # costly step (4K -> 1080p is ~4x fewer pixels). The tail's own scale
        # is then a no-op, and the size and look are the same.
        vf = dl + ([c.TONEMAP] if item.hdr else []) if dl else [tail[0], c.TONEMAP] if item.hdr else []
        late = ["-ss", c.ff_secs(lead)] if lead and not own else []
        clock = CU.read_args(item.src) if own else []
        if attrib:
            # The GPU shrink keeps the stored shape: a non-square source (DVD)
            # still needs the tail's scale to square pixels before the label.
            square = deint + (vf + tail[:1] if vf and dl and getattr(item, "sar", 1.0) != 1.0 else vf or tail[:1])
            graph = "[0:V:0]" + ",".join(square) + "[b]" + lab
            cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", *hw_in,
                   "-ss", c.ff_secs(t - lead), *clock, "-i", item.src, *label_in, *late,
                   "-filter_complex", graph, "-map", "[out]", *out]
        else:
            cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", *hw_in,
                   "-ss", c.ff_secs(t - lead), *clock, "-i", item.src, *late, "-map", "0:V:0",
                   "-vf", ",".join(deint + vf + tail), *out]
    else:
        # Same graph as build_cmd's image-sub branch. Pre-roll: start early
        # (back to where the picture on screen at t began, at most 10 s) so
        # a line already on screen is caught, then drop those seconds after
        # filtering.
        pre = max(c.pgs_pre_roll(item.src, image_pos, t, getattr(item, "start0", 0.0)), lead)
        fx = "lutrgb=r=clipval*1.35:g=clipval*1.35:b=clipval*1.35" if item.hdr else "null"
        # The video drops the early seconds before the tone-map (only the
        # subtitle branch needs them), as build_cmd does.
        # HDR: shrink video and subtitle canvas by the same factor to fixed
        # sizes before the tone-map (as build_cmd does for exports), so the
        # tone-map runs at the still's size, not 4K.
        # GPU decode shrinks every source (not only HDR), so the subtitle
        # canvas shrinks with it whenever the video does.
        img_scale, sub_scale = _still_scales(item.size) if (item.hdr or dl) else ([], [])
        vpre = ",".join(dl + deint + ([f"select='gte(t,{c.ff_secs(pre)})'"] if pre else []) + ([] if dl else img_scale)
                        + ([c.TONEMAP] if item.hdr else [])) or "null"
        fx = ",".join(sub_scale + ([fx] if fx != "null" else [])) or "null"
        graph = (f"[0:V:0]{vpre}[v];[0:s:{image_pos}]{fx}[s];"
                 + (f"[v][s]overlay=(W-w)/2:(H-h)/2:eof_action=pass,{tail[0]}[b]" + lab if attrib else
                    f"[v][s]overlay=(W-w)/2:(H-h)/2:eof_action=pass,{','.join(tail)}[out]"))
        cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", *hw_in,
               "-canvas_size", c.sub_canvas(*item.size), "-ss", c.ff_secs(t - pre), "-i", item.src,
               *label_in, *(["-ss", c.ff_secs(pre)] if pre else []),
               "-filter_complex", graph, "-map", "[out]", *out]
    r = subprocess.run(["nice", "-n", "10", *cmd], capture_output=True, timeout=60)
    if r.returncode != 0 or not r.stdout:
        err = r.stderr.decode(errors="replace").strip()[-300:]
        if not err:
            # ffmpeg ran fine but decoded nothing: no picture at this time,
            # usually a video stream that ends before the file's listed length.
            err = (f"no video frame at {c.short_time(t)} (the picture may end before "
                   f"the listed length of {c.short_time(item.duration)})")
        raise c.ClipError(f"still at {c.short_time(t)} failed: {err}", status=500)
    return Response(r.stdout, media_type="image/jpeg",
                    headers={"Cache-Control": "private, max-age=3600"})
