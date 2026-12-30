"""The encode queue (one export at a time), its records, and temporary-clip expiry."""
import json
import os
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pydantic import BaseModel, Field, field_validator
import attribution as A
import clipper as c
import settings as S
import smaller as SM
import speeds as V
import limits as LM
import telemetry as T
from web import common as CM


# ---------- clips and jobs ----------

class CaptionLine(BaseModel):
    start: float = Field(ge=0, allow_inf_nan=False)
    end: float = Field(ge=0, allow_inf_nan=False)
    text: str = Field(max_length=300)


class ClipRequest(BaseModel):
    row_id: int | None = None
    rating_key: int | None = None
    session_key: str | None = None
    library_key: int | None = None # an item opened from the library
    start: float = Field(ge=0, allow_inf_nan=False)     # seconds, to the ms (tenths from a drag, exact from a snap point)
    end: float = Field(gt=0, allow_inf_nan=False)
    subs: bool | None = None       # None = as the play recorded; True/False = toggle
    sub_id: str | None = None      # a specific subtitle track (the UI's track picker)
    vault: bool = True             # False = share-only clip in /share
    confirmed: bool = False        # set after the user confirms a long clip
    # The owner's Dev panel Test limits, sent only while the panel is on;
    # ignored for everyone else (limits.py).
    test_max_seconds: int | None = Field(None, ge=0, le=7200)
    test_confirm_seconds: int | None = Field(None, ge=0, le=7200)
    height: int = c.DEFAULT_HEIGHT # output cap, 480 / 720 / 1080 / 2160
    audio_index: int | None = None # the Audio track picker; None = the play's own (clipper.pick_audio)
    attrib: dict | None = None     # attribution {corner, parts, fade}; None = off
    format: str = Field("mp4", pattern=r"^(mp4|gif)$")   # GIF export (gif.py)
    # GIF only: caption lines {start, end, text} in source seconds; None =
    # the clip's dialogue from the index (gif.default_caption), [] = none.
    caption: list[CaptionLine] | None = Field(None, max_length=60)
    # Adjust clip: the temporary clip this one is an adjusted version of;
    # it's deleted once this one is done (Jobs._replace).
    replaces: str | None = Field(None, pattern=r"^[0-9a-f]{1,32}$")

    @field_validator("start", "end")
    @classmethod
    def _ms(cls, v):
        # Tenths from a drag, exact times from a snap point (a shot cut or a
        # line's edge): kept to the millisecond.
        return c.msecs(v)


def _route(row_id, rating_key, session_key, library_key=None):
    """The tail of a Clip/Done route: "row/ROW/RK", "now/SESSION" or "lib/RK"."""
    if library_key:
        return f"lib/{library_key}"
    if session_key:
        return "now/" + urllib.parse.quote(str(session_key), safe="")
    return f"row/{row_id}/{rating_key}"


def _meta(p, back, owner):
    """Everything a job needs once its Plan is gone (after a restart): the
    Done screen, Recent clips, Keep in vault by copy. JSON-safe."""
    item = p.item
    name = os.path.basename(p.target)
    return {
        "dest": p.dest,
        "title": item.tag_title,
        "show": item.show,
        "label": CM._episode_label(item.md),
        "poster": f"/api/poster/{CM._poster_key(item.md)}",
        "start": p.start, "end": p.end, "height": p.height,
        "target": p.target,
        "vault_target": os.path.join(c.CLIPS, item.top, c.title_folder(item.show, item.year), p.vault_name or name),
        "encoder": p.encoder,
        "quality": p.quality,
        "sub_id": p.sub.get("id") if p.sub else None,
        "audio_index": p.a_idx,
        "attrib": p.attrib,
        "format": p.fmt,
        # GIF caption in source seconds, for Adjust clip.
        "caption": [{"start": round(p.start + a, 2), "end": round(p.start + b, 2), "text": t}
                    for a, b, t in (p.caption or [])] if p.fmt == "gif" else None,
        # The attribution line, also handed to the share sheet as its title.
        "attrib_text": A.label_text(item, p.start, p.attrib["parts"]) if p.attrib else None,
        # The same line whether or not it's drawn on (the Done screen's Text row and Copy).
        "share_text": A.label_text(item, p.start, A.fixed(item)["parts"]),
        "res": _res_label(item, p) if p.fmt != "gif" else None,
        "kbps": p.kbps,                            # Make smaller's budget (0: quality-based)
        "saved": p.saved.isoformat(),
        "back": back,
        # The item it was cut from: a now/ route's session can move on to
        # another episode.
        "rating_key": str(item.rating_key),
        # Who made it: scopes Recent clips, files and Keep in vault.
        "owner": str(owner),
    }


def _text_row(m):
    """The Done screen's Text line: the attribution line with the clip's
    whole stretch at its end (Title · S1 E6 · 14:02–14:20), where that line
    ends in the clip's start."""
    text = m.get("share_text") or m.get("attrib_text") or m["title"]
    a, b = c.short_time(int(m["start"])), c.short_time(int(m["end"]))        # whole seconds, as the line has them
    return f"{text}–{b}" if a != b and text.endswith(f" {a}") else text


def _res_label(item, p):
    """'720p' for the picture this export makes: named by the 16:9 box it
    fills (a 1920x804 scope film is 1080p), else its own height."""
    try:
        w, h = c.out_size(item.size, p.height, item.sar)
    except Exception:
        return f"{p.height}p"
    for hh, ww in sorted(c.HEIGHTS.items(), reverse=True):
        if w >= ww * 0.9 or h >= hh * 0.9:
            return f"{hh}p"
    return f"{h}p"


def _max_h(m):
    """Make smaller's ceiling: the clip's own picture (its "720p" label), not
    the resolution setting, so a 720p source exported at 1080 isn't offered 1080p."""
    try:
        return min(int(m["height"]), int(str(m.get("res") or "").rstrip("p")))
    except (ValueError, TypeError):
        return m["height"]


def _record_path(job_id):
    return os.path.join(CM.RECORDS_DIR, f"{job_id}.json")


def _size(path):
    try:
        return os.path.getsize(path) if path else None
    except OSError:
        return None


def _gif_dims(path):
    """[width, height] of a finished GIF, from its header: the Done screen
    sizes the picture before it loads, so the bar's landing on Download
    doesn't chase a box that grows when the GIF arrives."""
    try:
        with open(path, "rb") as f:
            h = f.read(10)
        if h[:3] == b"GIF" and len(h) == 10:
            w, ht = int.from_bytes(h[6:8], "little"), int.from_bytes(h[8:10], "little")
            return [w, ht] if w and ht else None
    except (OSError, TypeError):
        pass
    return None


class Jobs:
    """One encode at a time. Queued and running jobs live in memory; every
    finished one also gets a small JSON record in RECORDS_DIR, so a restart
    brings back Recent clips, the Done screen and Keep in vault. A record
    goes when its clip does (expired, deleted, or a vault clip over a day
    old)."""

    def __init__(self):
        self.cv = threading.Condition()
        self.jobs = {}
        self.pending = []

    def _new(self, plan, meta, state, final=None):
        return {"plan": plan, "meta": meta, "state": state,
                "progress": 1.0 if state == "done" else 0.0,
                "final": final, "error": None, "created": time.time(), "kept": None,
                "proc": None, "cancel": False}

    def submit(self, plan, meta, cap=0, held_cap=0, cap_shown=None):
        """cap: the owner's job cap; held_cap: their temporary-clip cap
        (limits.py; 0 = none). Both checked under the same lock that queues
        the job, so parallel requests can't slip past. cap_shown: the cap as
        the refusal names it (an adjusted clip's held_cap is one over)."""
        job_id = uuid.uuid4().hex[:12]
        with self.cv:
            if cap and sum(1 for j in self.jobs.values() if j["state"] in ("queued", "encoding")
                           and str(j["meta"].get("owner")) == str(meta.get("owner"))) >= cap:
                raise c.ClipError("Wait for your current export to finish.", status=429)
            rep = meta.get("replaces")
            if rep and any(j["meta"].get("replaces") == rep and j["state"] in ("queued", "encoding")
                           for j in self.jobs.values()):
                raise c.ClipError("This clip is already being made smaller." if meta.get("replaces_as") != "adjust"
                                  else "A new version of this clip is already being exported.", status=429)
            if held_cap:
                n, nxt = self._room(meta.get("owner"))
                if n >= held_cap:
                    raise LM.held_error(cap_shown or held_cap, nxt)
            self.jobs[job_id] = self._new(plan, meta, "queued")
            self.pending.append(job_id)
            self.cv.notify()
        CM.log.info("clip %s queued: %s %s-%s -> %s", job_id, plan.item.tag_title,
                 c.short_time(plan.start), c.short_time(plan.end), plan.dest)
        return self.view(job_id)

    def _room(self, acct):
        """Caller holds self.cv. (held, next_free): temporary clips still on
        disk plus exports queued or encoding (each will become one), and when
        the oldest held clip expires (epoch seconds; None when only exports
        in progress hold). A clip past its expiry no longer counts, though
        the sweeper may not have deleted it yet: the slot frees at the time
        the page shows. Vault clips don't count."""
        n, nxt, now, ttl = 0, None, time.time(), CM.ttl_seconds()
        for j in self.jobs.values():
            if str(j["meta"].get("owner")) != str(acct) or j["meta"].get("dest", "share") != "share":
                continue
            if j["state"] in ("queued", "encoding"):
                n += 1
            elif j["state"] == "done":
                try:
                    exp = os.path.getmtime(j.get("final") or "") + ttl
                except OSError:
                    continue
                if exp > now:
                    n += 1
                    nxt = exp if nxt is None else min(nxt, exp)
        return n, nxt

    def _held(self, acct):
        return self._room(acct)[0]

    def held(self, acct):
        """Temporary clips one account holds (for the held-clip cap)."""
        with self.cv:
            return self._held(acct)

    def room(self, acct):
        """(held, next_free) for one account: see _room."""
        with self.cv:
            return self._room(acct)

    def active(self, acct):
        """Queued or encoding jobs of one account (for the job cap)."""
        with self.cv:
            return sum(1 for j in self.jobs.values()
                       if j["state"] in ("queued", "encoding") and str(j["meta"].get("owner")) == str(acct))

    def add_done(self, meta, final):
        """Record a clip that was produced without an encode (Keep in vault
        by copy), so the UI handles it like any other finished job."""
        job_id = uuid.uuid4().hex[:12]
        with self.cv:
            self.jobs[job_id] = self._new(None, meta, "done", final)
        self.save(job_id)
        return self.view(job_id)

    def view(self, job_id):
        with self.cv:
            job = self.jobs.get(job_id)
            if job is None:
                return None
            m = job["meta"]
            done = job["state"] == "done"
            share = m["dest"] == "share"
            path = job["final"] or m["target"]
            expires = None
            if share and done:
                try:   # the sweeper goes by the file's age, so this matches it
                    expires = os.path.getmtime(job["final"]) + CM.ttl_seconds()
                except OSError:
                    pass   # already gone
            return {
                "id": job_id,
                "state": job["state"],                     # queued | encoding | done | error | cancelled
                "position": self.pending.index(job_id) + 1 if job_id in self.pending else 0,
                "progress": round(job["progress"], 3),
                "dest": m["dest"],
                "title": m["title"],
                "show": m["show"],                         # Recent clips row
                "label": m["label"],
                "poster": m["poster"],
                "range": f"{c.short_time(m['start'])}–{c.short_time(m['end'])}",
                "height": m["height"],
                "start": m["start"],                       # Done screen's still fallback
                "end": m["end"],
                "ttl_hours": S.get("temp_clip_expiry_hours") if share else None,
                "expires": expires,                        # epoch seconds, share clips only
                "created": job["created"],
                "filename": os.path.basename(path),
                # Vault clips: the folder inside the media-saves library, e.g.
                # "Movies/Harbor Lights (2009)" (Done screen, Keep in vault).
                "folder": None if share else os.path.relpath(os.path.dirname(path), c.CLIPS),
                "error": job["error"],
                "file_url": f"/api/jobs/{job_id}/file" if done else None,
                "size": _size(job["final"]) if done else None,          # bytes, for the Done screen
                "dims": _gif_dims(job["final"]) if done and m.get("format") == "gif" else None,
                "large_bytes": S.LARGE_CLIP_BYTES,   # its "too large" note above this
                "kept_job": job["kept"],                   # the vault job, once kept
                "kept_from": m.get("kept_from"),           # a kept copy: the temporary job
                # The rest of the clip's settings, for Adjust clip / Clip another part.
                "sub_id": m.get("sub_id"),
                "audio_index": m.get("audio_index"),
                "attrib": m.get("attrib"),
                "attrib_text": m.get("attrib_text"),
                # Older records have no share_text: the drawn line or the title.
                "share_text": _text_row(m),
                "res": m.get("res"),
                "limits": [{"bytes": b, "name": n} for b, n in SM.LIMITS],
                # Make smaller (share MP4s over SM.OFFER_FROM only).
                "smaller": (SM.options(_size(job["final"]), m["end"] - m["start"], _max_h(m))
                            if done and share and m.get("format", "mp4") == "mp4" else []),
                "replaces": m.get("replaces"),     # Make smaller: the copy this one takes over from
                "format": m.get("format", "mp4"),          # mp4 | gif
                "caption": m.get("caption"),               # GIF: its caption lines
                "back": m["back"],                         # Clip another part
                "rating_key": m.get("rating_key"),         # ... on the item it was cut from
            }

    # ----- records -----

    def save(self, job_id):
        """Write a finished job's record (atomically: tmp file, then rename)."""
        with self.cv:
            job = self.jobs.get(job_id)
            if not job or job["state"] != "done":
                return
            rec = {"id": job_id, "meta": job["meta"], "final": job["final"],
                   "created": job["created"], "kept": job["kept"]}
        path = _record_path(job_id)
        try:
            os.makedirs(CM.RECORDS_DIR, exist_ok=True)
            with open(path + ".tmp", "w") as f:
                json.dump(rec, f)
            os.replace(path + ".tmp", path)
        except OSError as e:
            CM.log.warning("couldn't write the record for clip %s: %s", job_id, e)

    def load(self):
        """Startup: finished jobs back from their records, without a Plan.
        Anything that needs the source again (a re-encode keep) re-inspects."""
        if not os.path.isdir(CM.RECORDS_DIR):
            return
        n = 0
        for name in os.listdir(CM.RECORDS_DIR):
            if not name.endswith(".json"):
                continue
            try:
                with open(os.path.join(CM.RECORDS_DIR, name)) as f:
                    rec = json.load(f)
                # A record without an owner (written before accounts existed) is the server owner's.
                rec["meta"].setdefault("owner", str(c.OWNER_PLEX_ID))
                job = {"plan": None, "meta": rec["meta"], "state": "done", "progress": 1.0,
                       "final": rec["final"], "error": None, "created": rec["created"],
                       "kept": rec.get("kept"), "proc": None, "cancel": False}
                self.jobs[rec["id"]] = job
                n += 1
            except (OSError, ValueError, KeyError) as e:
                CM.log.warning("skipping clip record %s: %s", name, e)
        CM.log.info("loaded %d clip records", n)

    def forget(self, job_id):
        with self.cv:
            self.jobs.pop(job_id, None)
        try:
            os.remove(_record_path(job_id))
        except FileNotFoundError:
            pass
        except OSError as e:
            CM.log.warning("couldn't remove the record for clip %s: %s", job_id, e)

    def run(self):
        while True:
            with self.cv:
                while not self.pending:
                    self.cv.wait()
                job_id = self.pending.pop(0)
                job = self.jobs[job_id]
                job["state"] = "encoding"

            def progress(frac, job=job):
                job["progress"] = frac

            def started(proc, job=job):
                # Cancel export may have come in while the encode was being
                # set up (fonts, an external subtitle download): stop at once.
                with self.cv:
                    job["proc"] = proc
                    if job["cancel"]:
                        c.stop(proc)

            t0 = time.time()
            try:
                final, _ = c.encode(job["plan"], on_progress=progress, on_proc=started,
                                    cancelled=lambda job=job: job["cancel"])
                job.update(state="done", final=final, progress=1.0, proc=None)
                job["meta"]["encoder"] = job["plan"].encoder     # libx264 after a failed hardware run
                CM.log.info("clip %s done in %.1fs: %s", job_id, time.time() - t0, final)
                if not getattr(job["plan"], "size_retried", False):   # two encodes aren't one export's time
                    V.record(job["plan"], time.time() - t0)          # the export-time word learns this server
                self._replace(job_id, job)
                self.save(job_id)
                self._outcome(job, "done", t0)
            except c.Cancelled:
                job.update(state="cancelled", proc=None)
                self._unkeep(job_id)
                CM.log.info("clip %s cancelled after %.1fs", job_id, time.time() - t0)
                self._outcome(job, "cancelled", t0)
            except Exception as e:   # keep the encoder thread alive whatever happens
                msg = str(e) if isinstance(e, c.ClipError) else f"{type(e).__name__}: {e}"
                job.update(state="error", error=msg, proc=None)
                # A failed Keep in vault re-encode: the temporary clip can be
                # kept again. If its "kept" link stayed, after a restart (error
                # jobs leave no record) it would read as In vault while the
                # clip is deleted at expiry.
                self._unkeep(job_id)
                CM.log.error("clip %s failed: %s", job_id, msg)
                detail = T.export_detail(job["plan"], e)
                detail["job"] = job_id
                if not isinstance(e, c.ClipError):
                    detail["traceback"] = "".join(traceback.format_exception(type(e), e, e.__traceback__))[-6000:]
                T.error("export", msg, account=job["meta"].get("owner"), screen="done", detail=detail)
                self._outcome(job, "error", t0)

    def _replace(self, job_id, job):
        """Make smaller: once the smaller copy is done, the copy it was made
        from goes (its temporary file and record), and the new file takes its
        name if a clash gave it _2. A failed or cancelled one leaves the old
        copy as it was. Vault copies are never touched.
        Adjust clip (meta replaces_as "adjust"): the same, but the adjusted
        clip is a new clip: its own name, its own expiry clock, and no In
        vault mark carried over from the old one."""
        old_id = job["meta"].get("replaces")
        if not old_id:
            return
        # Under the keep lock: a Keep in vault or Adjust clip on the old copy
        # finishes first.
        with _keep_lock:
            self._replace_locked(job_id, job, old_id)

    def _replace_locked(self, job_id, job, old_id):
        old = self.jobs.get(old_id)
        if not old or old["state"] != "done" or old["meta"]["dest"] != "share":
            return
        if job["meta"].get("replaces_as") == "adjust":
            try:
                os.remove(old["final"])
            except FileNotFoundError:
                pass
            except OSError as e:
                CM.log.warning("Adjust clip: couldn't delete clip %s: %s", old_id, e)
                return
            self.forget(old_id)
            CM.log.info("clip %s (adjusted) replaces %s", job_id, old_id)
            return
        old_path = old["final"]
        try:
            mtime = os.path.getmtime(old_path)
        except OSError:
            mtime = None
        try:
            os.remove(old_path)
        except FileNotFoundError:
            pass
        except OSError as e:
            CM.log.warning("Make smaller: couldn't delete clip %s: %s", old_id, e)
            return
        # The expiry clock carries on from the old copy: making it smaller
        # doesn't buy it more time on the server.
        if mtime is not None:
            try:
                os.utime(job["final"], (mtime, mtime))
            except OSError:
                pass
        kept = old.get("kept")
        if kept:
            job["kept"] = kept             # still shows as In vault
            k = self.jobs.get(kept)
            if k:                          # Recent clips and a cancelled keep follow the new copy
                k["meta"]["kept_from"] = job_id
                self.save(kept)
        self.forget(old_id)
        if (old_path and os.path.dirname(old_path) == os.path.dirname(job["final"])
                and os.path.basename(old_path) != os.path.basename(job["final"])
                and not os.path.exists(old_path)):
            try:
                os.replace(job["final"], old_path)
                job["final"] = old_path
            except OSError as e:
                CM.log.warning("Make smaller: kept the name %s: %s", job["final"], e)
        CM.log.info("clip %s replaces %s", job_id, old_id)

    def _outcome(self, job, state, t0):
        """Usage: how exports end, with how long they took and their settings."""
        p = job["plan"]
        try:
            props = {"secs": round(p.end - p.start, 1), "height": p.height, "subs": p.sub is not None,
                     "burn_in": bool(p.attrib), "dest": p.dest, "hdr": p.item.hdr, "format": p.fmt}
        except Exception:
            props = None
        T.event(job["meta"].get("owner"), "export", state, value=round(time.time() - t0, 1), props=props)

    def cancel(self, job_id):
        """Cancel export: a queued job leaves the queue at once; an encoding
        one has its ffmpeg killed (encode() removes the staging file and
        the encoder thread marks it cancelled). Returns the state it was in."""
        with self.cv:
            job = self.jobs.get(job_id)
            state = job["state"] if job else None
            if state == "queued":
                self.pending.remove(job_id)
                job["state"] = "cancelled"
            elif state == "encoding":
                job["cancel"] = True
                if job["proc"] is not None:
                    c.stop(job["proc"])
        if state == "queued":
            self._unkeep(job_id)
            CM.log.info("clip %s cancelled while queued", job_id)
        elif state == "encoding":
            CM.log.info("clip %s: cancelling the encode", job_id)
        return state

    def _unkeep(self, job_id):
        """A cancelled or failed Keep in vault re-encode: the temporary clip can be kept again."""
        src = self.jobs.get(job_id, {}).get("meta", {}).get("kept_from")
        parent = self.jobs.get(src) if src else None
        if parent and parent.get("kept") == job_id:
            parent["kept"] = None
            self.save(src)

    def prune(self):
        """Forget temporary clips once their file is gone (expired or
        deleted), and vault clips and errors after a day. Vault files
        themselves are never touched; only the job and its record go."""
        cutoff = time.time() - CM.JOB_TTL_SECONDS
        drop = []
        with self.cv:
            for j, v in self.jobs.items():
                if v["state"] in ("error", "cancelled") and v["created"] < cutoff:
                    drop.append(j)
                elif v["state"] == "done":
                    if v["meta"]["dest"] == "share":
                        if not os.path.isfile(v["final"] or ""):
                            drop.append(j)
                    elif v["created"] < cutoff:
                        drop.append(j)
        for j in drop:
            self.forget(j)


_jobs = Jobs()


_keep_lock = threading.Lock()   # Keep in vault and delete (Adjust clip), one at a time


# ---------- share expiry ----------

def sweep_share():
    """Delete share-only clips older than the expiry setting, plus leftovers
    in the share staging folder. Returns the paths removed."""
    cutoff = time.time() - CM.ttl_seconds()
    removed = []
    for folder in (c.SHARE, c.SHARE_STAGING):
        if not os.path.isdir(folder):
            continue
        for name in os.listdir(folder):
            path = os.path.join(folder, name)
            if name.endswith((".mp4", ".gif")) and os.path.isfile(path) and os.path.getmtime(path) < cutoff:
                try:
                    os.remove(path)
                    removed.append(path)
                except OSError as e:
                    CM.log.warning("share sweep: couldn't remove %s: %s", path, e)
    for path in removed:
        CM.log.info("share sweep: removed %s", path)
    return removed


def _clear_staging():
    """Half-written vault clips in the staging folder, older than an hour,
    from an export cut off by a restart. At start nothing is
    encoding yet, so none of them is in use."""
    if os.path.isdir(c.VAULT_STAGING):
        cutoff = time.time() - 3600
        for name in os.listdir(c.VAULT_STAGING):
            path = os.path.join(c.VAULT_STAGING, name)
            try:
                if os.path.isfile(path) and os.path.getmtime(path) < cutoff:
                    os.remove(path)
                    CM.log.info("start: removed a half-written vault clip from before the restart: %s", name)
            except OSError as e:
                CM.log.warning("start: couldn't remove %s: %s", path, e)


_sweep_now = threading.Event()


def _sweeper():
    while True:
        try:
            sweep_share()
            _jobs.prune()
        except Exception as e:
            CM.log.error("sweeper: %s", e)
        _sweep_now.wait(CM.sweep_seconds())   # an expiry change from /admin wakes it early
        _sweep_now.clear()
