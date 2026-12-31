"""Routes: history, now playing, play details, thumbnails, frames."""
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from fastapi import Depends, Path, Query
from fastapi.responses import Response
import clipper as c
import encoders as E
import index_db as IX
import ingest as IG
import servers as MS
import settings as S
import speeds as V
import watchstate as WS
import worker as WK
import reports as RP
import limits as LM
from fastapi import APIRouter
from web import common as CM
from web import access as AC
from web import plex as PX
from web import readopen as RO
from web import replaced as RL
from web import jobs as JB


router = APIRouter()


# ---------- history ----------

@router.get("/api/history")
def history(after: str = Query("", max_length=2000),
            search: str = "", kind: str = Query("", pattern="^(|movie|episode)$"),
            acct: str = Depends(AC.account)):
    """The account's latest plays of movies and episodes, newest first, 25
    per page (no day window, so History is never empty for someone who
    hasn't watched lately; music never asked for). Tautulli takes one media
    type per request, so movies and episodes are two streams merged by
    date. after: the cursor from the last page
    ("movies,episodes": rows used from each); next: the next page's
    cursor, None at the end. kind: one stream only (Movies / Shows).
    Without Tautulli: _last_watched. "title_key": the title's own ID, so
    the page can fold a title's plays into one row."""
    kinds = [kind] if kind else ["movie", "episode"]
    if not MS.tracker():
        return _last_watched(acct, kinds, after, search.strip())
    try:
        offs = [int(x) for x in after.split(",")] if after else [0] * 2
    except ValueError:
        raise c.ClipError("bad cursor", status=400)
    if len(offs) != 2 or min(offs) < 0:
        raise c.ClipError("bad cursor", status=400)
    pos = dict(zip(["movie", "episode"], offs))
    base = dict(user_id=acct, grouping=0, order_column="date", order_dir="desc", length=CM.HISTORY_PAGE)
    if search.strip():
        base["search"] = search.strip()
    got, totals = {}, {}
    for k in kinds:                              # each stream's next rows, newest first
        data = MS.plays(**base, media_type=k, start=pos[k])
        got[k] = data.get("data") or []
        totals[k] = int(data.get("recordsFiltered") or 0)
    # The newest page across both: a prefix of each stream (each is newest
    # first); the rest is fetched again next page, from where each left off.
    merged = sorted(((int(r.get("date") or 0), k, i) for k in kinds for i, r in enumerate(got[k])),
                    key=lambda x: (-x[0], x[1], x[2]))[:CM.HISTORY_PAGE]
    used = {k: sum(1 for _d, kk, _i in merged if kk == k) for k in kinds}
    raw = [got[k][i] for _d, k, i in merged]
    for k in kinds:
        pos[k] += used[k]
    more = any(pos[k] < totals[k] for k in kinds)
    gone = PX._removed({str(r.get("rating_key")) for r in raw if r.get("rating_key")})
    # A replaced file's plays go to the copy there now (replaced.py).
    moved = RL.current(acct, [r for r in raw if str(r.get("rating_key")) in gone and r.get("media_type") in CM.CLIP_TYPES])
    rows = []
    for r in raw:
        # In-progress rows have no row_id; anything else Tautulli adds is skipped.
        if r.get("media_type") not in CM.CLIP_TYPES or not r.get("row_id"):
            continue
        when = datetime.fromtimestamp(int(r["date"])).astimezone()   # epoch UTC -> local
        now = moved.get(str(r["rating_key"]))
        rows.append({
            "at": int(r["date"]),
            "title_key": str((now or r).get("guid") or (now["ratingKey"] if now else r["rating_key"])),
            "row_id": r["row_id"],
            "rating_key": r["rating_key"],
            "media_type": r["media_type"],
            "title": CM._show_title(r),
            "label": CM._episode_label(r),
            "watched": when.isoformat(timespec="minutes"),
            "percent": r.get("percent_complete"),
            "removed": str(r["rating_key"]) in gone and not now,  # greyed "file removed" (no longer in Plex or on disk)
            "poster": f"/api/poster/{(now.get('grandparentRatingKey') or now['ratingKey']) if now else CM._poster_key(r)}",
        })
    return AC.granted(acct, {"rows": rows, "next": f"{pos['movie']},{pos['episode']}" if more else None})


_CURSOR = re.compile(r"(\d{1,9}):(\d{1,9})")


def _last_watched(acct, kinds, after, search):
    """History from the media server alone: one row per title, at its
    latest viewing, opened as a library item (its stop point and tracks are
    the account's own there). after: "library:position" for each library."""
    starts = {}
    for part in filter(None, after.split(",")):
        m = _CURSOR.fullmatch(part)
        if not m:
            raise c.ClipError("bad cursor", status=400)
        starts[m.group(1)] = int(m.group(2))
    size = CM.HISTORY_PAGE
    try:
        if acct == str(c.OWNER_PLEX_ID):
            got, totals = MS.last_watched(kinds, starts, size, search=search)
        else:
            tok = WS.token_for(acct)
            if not tok:
                raise ValueError("no access of this account's own")
            got, totals = MS.last_watched(kinds, starts, size, tok, search=search)
    except c.ClipError:
        raise
    except (OSError, ValueError) as e:
        raise c.ServerError(f"History as {acct} has it: {type(e).__name__}: {e}", "unreachable") from e
    got.sort(key=lambda x: (-int(x[2]["lastViewedAt"]), x[0], x[1]))
    page = got[:size]
    pos = {k: starts.get(k, 0) for k in totals}
    for key, i, _m in page:
        pos[key] = max(pos[key], i + 1)
    more = any(pos[k] < totals[k] for k in totals)
    gone = PX._removed({str(m["ratingKey"]) for _k, _i, m in page})
    rows = []
    for _k, _i, m in page:
        rk, dur, off = str(m["ratingKey"]), int(m.get("duration") or 0), int(m.get("viewOffset") or 0)
        d = {"media_type": m.get("type"), "title": m.get("title"), "year": m.get("year"), "rating_key": rk,
             "parent_media_index": m.get("parentIndex"), "media_index": m.get("index"),
             "grandparent_title": m.get("grandparentTitle"), "grandparent_rating_key": m.get("grandparentRatingKey")}
        rows.append({
            "row_id": None,
            "at": int(m["lastViewedAt"]),
            "title_key": m.get("guid") or rk,        # the same for an HD and a 4K copy, which Plex marks watched together
            "rating_key": rk,
            "media_type": d["media_type"],
            "title": CM._show_title(d),
            "label": CM._episode_label(d),
            "watched": datetime.fromtimestamp(int(m["lastViewedAt"])).astimezone().isoformat(timespec="minutes"),
            "percent": min(100, round(100 * off / dur)) if off and dur else 100,
            "removed": rk in gone,
            "poster": f"/api/poster/{CM._poster_key(d)}",
        })
    return AC.granted(acct, {"rows": rows, "next": ",".join(f"{k}:{v}" for k, v in sorted(pos.items()) if v) if more else None})


# ---------- now playing ----------

@router.get("/api/now-playing")
def now_playing(acct: str = Depends(AC.account)):
    """The account's playing or paused sessions. End = paused position
    (rounded down to the second), Start the default clip length earlier,
    clamped at 0."""
    lead = S.CLIP_SECONDS
    out = []
    for s in MS.sessions(c.OWNER_PLEX_ID):
        if str(s.get("user_id")) != acct:
            continue
        if s.get("media_type") not in CM.CLIP_TYPES:
            continue
        offset = int(s.get("view_offset") or 0) // 1000
        out.append({
            "session_key": s.get("session_key"),
            "rating_key": s.get("rating_key"),
            "media_type": s.get("media_type"),
            "title": CM._show_title(s),
            "label": CM._episode_label(s),
            "state": s.get("state"),                 # playing | paused | buffering
            "player": s.get("player") or s.get("product"),
            "offset": offset,
            "duration": int(s.get("duration") or 0) // 1000,
            "start": max(0, offset - lead),
            "end": offset,
            "poster": f"/api/poster/{CM._poster_key(s)}",
        })
    return AC.granted(acct, {"sessions": out})


def _sub_summary(sub):
    return {"id": sub.get("id"), "lang": sub.get("subtitle_language_code"),
            "codec": (sub.get("subtitle_codec") or "").lower(),
            "external": sub.get("subtitle_location") == "external",
            "title": sub.get("title") or ""}


def _in_sync_sub(sub, streams, analysis):
    """The track the Clip screen starts on, never a sidecar out of sync
    with the inside track it copies (ingest out_of_sync: timed for another
    release): the inside one in its place, so a viewing with the .srt
    doesn't burn in lines at the wrong times. Picking the sidecar by hand
    still burns it in."""
    a = ((analysis or {}).get("tracks") or {}).get(str(sub.get("id"))) if sub else None
    if not (a and a.get("out_of_sync") and a.get("same_as")):
        return sub
    inside = next((s for s in streams if str(s.get("type")) == "3" and str(s.get("id")) == str(a["same_as"])), None)
    return inside if inside is not None else sub


_SDH_TITLE = re.compile(r"\b(?:sdh|cc)\b", re.I)


def _fits_audio(a, all_, stream, aud, want):
    """A text track written for the voices of this audio track: the page's
    matchesAudio (clip/lines.js) with its open-time filters (full dialogue,
    in the Dialogue language, in sync). a: the rules' view of the track."""
    if not a or a.get("role") != "full" or a.get("out_of_sync"):
        return False
    # The text's language as the page's langOk reads it (clipper.lang_norm,
    # find.js langNorm: no two-letter mapping), so both ends agree.
    lang = a.get("lang") if a.get("lang") not in (None, "", "und") else stream.get("subtitle_language_code")
    if c.lang_norm(lang) not in ("", "und", c.lang_norm(want)):
        return False
    if not aud or (aud.get("kind") and aud.get("kind") != "voices"):
        return False
    b = all_.get(str(a.get("same_as"))) if a.get("same_as") else None
    b = b or a                                  # an SDH copy goes with the track it copies
    if b.get("script") == "dub":                # a dub's script: only with its own paired audio
        if b.get("audio") is None:
            return False
        return aud["index"] == b["audio"] or aud["index"] in (b.get("audio_also") or [])
    v = IG.lang_norm(a.get("voices"))
    return v not in ("", "und") and v == IG.lang_norm(aud.get("lang"))    # unknown matches nothing (page: lang3)


def _audio_fit(item, analysis, a_idx, a_tracks):
    """The plain text track for the audio the screen starts on (not SDH,
    then not forced, else file order: the page's plainFirst), as a list:
    empty when the file hasn't been read or nothing fits."""
    all_ = (analysis or {}).get("tracks") or {}
    aud = next((t for t in a_tracks if t["index"] == a_idx), None)
    if not all_ or aud is None:
        return []
    want = (analysis or {}).get("lang") or WK.WANT
    subs = [s for s in item.part["streams"] if str(s.get("type")) == "3"
            and (s.get("subtitle_codec") or "").lower() not in c.CC_IN_VIDEO]
    fit = [s for s in subs if _fits_audio(all_.get(str(s.get("id"))), all_, s, aud, want)]
    rank = lambda s: ((2 if (all_.get(str(s.get("id"))) or {}).get("hi") or _SDH_TITLE.search(s.get("title") or "") else 0)
                      + (1 if str(s.get("subtitle_forced")) == "1" else 0))
    fit.sort(key=rank)                          # stable: file order within a rank
    return fit


_SIGNS_TITLE = re.compile(r"sign|song", re.I)


def _nothing_for(analysis, aud):
    """Known to have no text for these voices, not just unknown (an English
    film's only SRT with unknown voices, or an unpaired dub script, fits
    nothing either, and must keep the default start track): listening found
    none for this audio track, or every full dialogue track's voices are
    known (a paired dub script, or a voices language)."""
    if str(((analysis or {}).get("audio_text") or {}).get(str(aud["index"]))) == "none":
        return True
    all_ = (analysis or {}).get("tracks") or {}
    want = IG.lang_norm((analysis or {}).get("lang") or WK.WANT)
    for a in all_.values():
        if a.get("role") != "full" or IG.lang_norm(a.get("lang")) not in (want, "", "und"):
            continue
        b = all_.get(str(a.get("same_as"))) if a.get("same_as") else None
        b = b or a
        if b.get("script") == "dub":
            if b.get("audio") is None:
                return False              # a dub's script not paired: might be these voices'
        elif IG.lang_norm(a.get("voices")) in ("", "und"):
            return False                  # whose voices can't be told
    return True


def _no_fit_start(item, analysis, a_idx, a_tracks):
    """No text is written for the voices heard (an English dub would open
    with the translation burned in, other words than the ones spoken): the
    signs/songs track in the audio's language, else None (burn-in starts
    Off). Only once the file has been read and the audio is voices of a
    known language; otherwise the default start track stands (returns
    False)."""
    all_ = (analysis or {}).get("tracks") or {}
    aud = next((t for t in a_tracks if t["index"] == a_idx), None)
    if not all_ or aud is None or (aud.get("kind") and aud.get("kind") != "voices"):
        return False
    lang = IG.lang_norm(aud.get("lang"))
    if lang in ("", "und"):
        return False
    if not _nothing_for(analysis, aud):
        return False
    subs = [x for x in item.part["streams"] if str(x.get("type")) == "3"
            and (x.get("subtitle_codec") or "").lower() not in c.CC_IN_VIDEO]

    def text_lang(x):
        a = all_.get(str(x.get("id"))) or {}
        return IG.lang_norm(a.get("lang") if a.get("lang") not in (None, "", "und") else x.get("subtitle_language_code"))
    signs = [x for x in subs if (all_.get(str(x.get("id"))) or {}).get("role") == "partial"
             and not (all_.get(str(x.get("id"))) or {}).get("out_of_sync") and text_lang(x) == lang]
    names = {str(t["id"]): t.get("title") or "" for t in c.titled_subs(c.subtitle_tracks(item), getattr(item, "src", None))} if len(signs) > 1 else {}
    signs.sort(key=lambda x: (0 if _SIGNS_TITLE.search(names.get(str(x.get("id"))) or x.get("title") or "") else 1,
                              0 if str(x.get("subtitle_forced")) == "1" else 1))   # stable: file order
    return signs[0] if signs else None


def _start_sub(item, analysis, a_idx, a_tracks):
    """(track, off): the subtitle track the Clip screen (and a Save that
    names none) starts on, and whether burn-in starts Off because nothing
    fits the voices heard (_no_fit_start). A real viewing that names one
    track keeps it, even when it doesn't fit the audio (a deliberate
    choice). Otherwise (search or library opens, a replaced file whose
    tracks match the viewing's none or several times) the text written for
    the audio heard, when one fits: Plex's leftover selection can be a
    translation under an English dub. Then never an out-of-sync sidecar."""
    sub, off = c.default_subtitle(item), False
    if sub is not None and not c.viewing_pins_subtitle(item):
        fit = _audio_fit(item, analysis, a_idx, a_tracks) or []
        if fit and not any(str(s.get("id")) == str(sub.get("id")) for s in fit):
            sub = fit[0]
        elif not fit:
            # Nothing written for these voices: their signs/songs, else Off
            # (the track stays as the picker's start; "start_off" says Off).
            alt = _no_fit_start(item, analysis, a_idx, a_tracks)
            if alt is None:
                off = True
            elif alt is not False:
                sub = alt
    return _in_sync_sub(sub, item.part["streams"], analysis), off


OFF = "off"          # _default_sub_id: nothing fits the voices and no signs track: no burn-in


def _default_sub_id(item, subs, sub_id):
    """Save with no track named (Quick clip) and subtitles on: the track
    the Clip screen would start on, so an out-of-sync sidecar gives way to
    the inside track here too. None leaves plan() to its own default
    (subtitles off, no subtitles, file not read yet)."""
    if sub_id is not None or not (subs is True or (subs is None and str(item.sd.get("subtitles")) == "1")):
        return sub_id
    sub = c.default_subtitle(item)
    if sub is None:
        return None
    try:
        res = RO._result(item, WK.WANT)
    except Exception:
        res = None
    analysis = res.view() if res is not None else None
    try:
        a_idx, _ = c.pick_audio(item.src, item.sd, item.part["streams"])
        a_tracks = audio_roles(c.audio_tracks(item.src))
    except Exception:
        a_idx, a_tracks = None, []
    fixed, off = _start_sub(item, analysis, a_idx, a_tracks)
    if off:
        return OFF
    return fixed.get("id") if fixed is not None and str(fixed.get("id")) != str(sub.get("id")) else None


def _want_lang(item, lang):
    """The Dialogue language: the viewing's subtitles, else the page's setting."""
    return c.dialogue_lang(item, lang if re.fullmatch(r"[a-z]{2,3}", lang or "") else "eng")


def _export_speeds():
    """Learnt speeds for the encoder an export would use now ({} until there
    are enough exports, or if the encoder can't be worked out)."""
    try:
        return V.learnt(E.encoder_for(c.SHARE_CODEC))
    except Exception:
        return {}


def _room(acct, L=None):
    """The temporary-clip cap's state for one account: max_temp_clips (0 =
    none), held, next_free (epoch seconds), full, and held_text (the line)."""
    L = L or LM.effective(acct)
    cap = int(L.get("max_temp_clips") or 0)
    held, nxt = JB._jobs.room(acct)
    full = bool(cap) and held >= cap
    return {"max_temp_clips": cap, "held": held, "next_free": nxt, "full": full,
            "held_text": LM.held_text(cap, nxt) if full else None}


@router.get("/api/clips/room")
def clips_room(acct: str = Depends(AC.account)):
    """The Clip screen's re-check when the oldest temporary clip expires."""
    return _room(acct)


def _with_limits(d, acct):
    """The Clip screen's limits for this account (limits.py): its own length
    cap, confirm threshold and resolution cap replace the server's."""
    L = LM.effective(acct)
    d["limits"].update(max_clip_seconds=L["max_clip_seconds"], confirm_above_seconds=L["confirm_above_seconds"],
                       max_height=L["max_height"], max_jobs=L["max_jobs"], vault=L["vault"])
    # The temporary-clip cap, checked at every open (drafts too), so a
    # full account learns it before editing: held, the cap, when the oldest
    # frees, and the line the Clip screen shows.
    d["limits"].update(_room(acct, L))
    # Request subtitles: this account already asked for this item.
    try:
        con = IX.open_index()
        try:
            d["subs_requested"] = RP.requested(con, d.get("rating_key"), acct)
            d["frames_requested"] = RP.requested(con, d.get("rating_key"), acct, "missing_frames")
        finally:
            con.close()
    except Exception:
        d["subs_requested"] = d["frames_requested"] = False
    return d


def audio_roles(tracks):
    """What each audio track is, for its pill in the Audio track picker:
    "kind" is "commentary" (title, or the file's comment flag), "described"
    (audio description: title, or the visual-impaired / descriptions flag)
    or "voices" (anyone speaking the film's lines); "dub" is True when the
    title calls it a dub (the ingest's own test, ingest._DUBBED_AUDIO). The
    page numbers Voices per language ("ENG Voices 1", "ENG Voices 2"). Sets
    it on the dicts and returns them."""
    for t in tracks:
        title, disp = t.get("title") or "", t.get("disposition") or {}
        if IG._COMMENTARY_TITLE.search(title) or disp.get("comment"):
            kind = "commentary"
        elif IG._DESCRIBED_TITLE.search(title) or disp.get("visual_impaired") or disp.get("descriptions"):
            kind = "described"
        else:
            kind = "voices"
        t["kind"] = kind
        t["dub"] = kind == "voices" and bool(IG._DUBBED_AUDIO.search(title))
        t.pop("disposition", None)
    return tracks


def _details(item, lang="eng"):
    """What the Clip screen header and timeline need. The track choices are
    the same calls plan() makes at Save, so the header shows what Save gives."""
    a_idx, a_desc = c.pick_audio(item.src, item.sd, item.part["streams"])
    a_tracks = audio_roles(c.audio_tracks(item.src))
    default_on = str(item.sd.get("subtitles")) == "1"
    # Dialogue mode's track: the ingest rules' pick once the file has been
    # read (stored raw tracks make this instant); before that, the tag-based
    # guess, which the page swaps for the rules' pick when the lines
    # arrive ("analysis" in /api/sub-lines).
    res = RO._result(item, RO._page_lang(lang))
    if res is not None:
        analysis = res.view()
        dlg_id, want = analysis["dialogue"], analysis["lang"]
    else:
        analysis = None
        want = _want_lang(item, lang)
        dlg = c.dialogue_track(item, want)
        dlg_id = dlg.get("id") if dlg else None
    # The track the screen starts on (_start_sub: the viewing's when it names
    # one, else the text for the audio). The page can switch to any track in
    # "tracks" and sends its sub_id on Save; "pinned" tells it whether to
    # refit when the audio or the file's reading changes after the open.
    sub, start_off = _start_sub(item, analysis, a_idx, a_tracks)
    # Lines from a downloaded subtitle file while the file's own image track
    # waits to be read: the page says they may be out of sync.
    _side = None
    if analysis is not None and analysis.get("dialogue"):
        try:
            r = RO._image_read(item, lang)
            _side = r["state"] if r.get("sidecar") else None
        except Exception as e:
            CM.log.warning("open: sidecar read state: %s", e)
    track = _sub_summary(sub) if sub else None
    track_err = None if sub else "this file has no subtitle tracks"
    return {
        "row_id": item.row_id,
        "rating_key": item.rating_key,
        "media_type": item.kind,
        "title": item.show,
        "label": CM._episode_label(item.md),
        "year": item.year,
        "poster": f"/api/poster/{CM._poster_key(item.md)}",
        "duration": item.duration,
        "show_hours": item.duration >= 3600,     # h:mm:ss fields
        "file": os.path.basename(item.src),
        "file_bytes": JB._size(item.src),          # the size estimate by Watch
        "export_speeds": _export_speeds(),      # the time word: this server's own speeds (speeds.py)
        # Season / Show jump from the header (episodes): the Show screen at this season.
        # Its own field: show_key on a library item also re-points the Back link.
        "jump": ({"show_key": str(item.md.get("grandparent_rating_key")),
                  "season": int(item.md["parent_media_index"]) if str(item.md.get("parent_media_index") or "").isdigit() else None}
                 if item.kind == "episode" and item.md.get("grandparent_rating_key") else None),
        # Which resolution caps make sense; the display shape (a DVD's 720x576 at
        # 16:15 is 768 wide), as the output is square-pixel.
        "size": {"width": round(item.size[0] * (getattr(item, "sar", 1.0) or 1.0)), "height": item.size[1]},
        "resolution": item.version.get("video_full_resolution"),
        "dynamic_range": item.dyn,
        "hdr": item.hdr,
        "tonemap": item.tm_desc,
        "unclippable": item.unclippable,         # disables Save when set
        "audio": {"index": a_idx, "desc": a_desc, "tracks": a_tracks},   # tracks: the Audio track picker
        "subtitles": {"default_on": default_on, "track": track, "error": track_err,
                      "pinned": c.viewing_pins_subtitle(item),
                      # Burn-in starts Off: no text for the voices heard and no signs track.
                      "start_off": start_off,
                      "tracks": c.titled_subs(c.subtitle_tracks(item), item.src),
                      "dialogue": dlg_id, "dialogue_lang": want, "analysis": analysis,
                      # Read on open: "queued" / "reading" while the worker
                      # OCRs an image-only file, "off" with Image subtitles off.
                      "image_read": (RO._image_read(item, lang)["state"] if analysis is None or not analysis.get("dialogue")
                                     else _side or None),
                      # The lines are a downloaded file's while the file's own track is read.
                      "image_read_sidecar": bool(_side)},
        "part_id": PX._part_id(item),
        "limits": {"max_clip_seconds": 0, "confirm_above_seconds": 0,
                   "temp_clip_expiry_hours": S.get("temp_clip_expiry_hours")},   # _with_limits: the account's own
        "range": None,
        "notes": item.notes,
    }


@router.get("/api/play/{row_id}")
def play(row_id: int, rating_key: int, lang: str = "eng", acct: str = Depends(AC.account)):
    item = PX._get_item(acct, row_id=row_id, rating_key=rating_key, fresh=True)
    RO._prefetch_lines(item, lang)
    d = _with_limits(_details(item, lang), acct)
    d["resume"] = PX._resume(item, acct)
    return AC.granted(acct, d)


@router.get("/api/now-playing/{session_key}")
def play_now(session_key: str, lang: str = "eng", acct: str = Depends(AC.account)):
    key = PX._item_key(acct, None, None, session_key)
    try:
        item, s = c.inspect_session(session_key, acct)
    except c.ClipError as e:
        # The session ended after its Clip screen was opened (Clip another
        # part once the TV has moved on): keep using the cached item, with no
        # pause point. Nothing cached, or another error: report it as usual.
        hit = PX._items.get(key)
        if e.status != 404 or not hit or time.time() - hit[0] >= CM.ITEM_TTL_SECONDS:
            raise
        d = _with_limits(_details(hit[1], lang), acct)
        d["session_key"] = session_key
        d["ended"] = True
        return AC.granted(acct, d)
    PX._trim(PX._items, PX.ITEMS_CAP, CM.ITEM_TTL_SECONDS)
    PX._items[key] = (time.time(), item)
    RO._prefetch_lines(item, lang)
    offset = int(s.get("view_offset") or 0) // 1000
    d = _with_limits(_details(item, lang), acct)
    d["session_key"] = session_key
    d["range"] = {"start": max(0, offset - S.CLIP_SECONDS), "end": offset}
    return AC.granted(acct, d)


# ---------- live thumbnails ----------

@router.get("/api/thumb/{part_id}/{seconds}")
def thumb(part_id: int, seconds: int = Path(ge=0), acct: str = Depends(AC.account)):
    """Plex's preview thumbnail nearest to `seconds`. 404 means "no
    thumbnails for this file": the UI hides the live frame. Only for a file
    this account has opened."""
    if not AC.may_see(acct, "part", part_id):
        return Response(status_code=404)
    return _thumb_bytes(part_id, seconds)


@router.get("/api/thumbs/{part_id}")
def thumb_spacing(part_id: int, acct: str = Depends(AC.account)):
    """How far apart the file's preview thumbnails are, so the frames view
    never offers a step there are no thumbnails for. spacing null: unknown."""
    if not AC.may_see(acct, "part", part_id):
        return Response(status_code=404)
    try:
        return {"spacing": MS.thumb_spacing(part_id)}
    except (OSError, ValueError):
        return {"spacing": None}


def _thumb_bytes(part_id, seconds):
    try:
        body, ctype = MS.preview_thumb(part_id, seconds * 1000)
    except urllib.error.HTTPError:
        return Response(status_code=404)
    except OSError as e:
        raise c.ClipError(f"Plex unreachable (thumbnail): {e}", status=502) from e
    return Response(body, media_type=ctype, headers={"Cache-Control": "private, max-age=86400"})


_frame_parts = {}   # (account, session, rating key) -> (when, Plex part ID or None, seconds it holds)
FRAME_RETRY_SECONDS = 30   # a lookup that failed (Tautulli or Plex unreachable) is tried again after this


@router.get("/api/now-playing/{session_key}/frame/{seconds}")
def now_frame(session_key: str, seconds: int = Path(ge=0), rk: str = "", acct: str = Depends(AC.account)):
    """History's big Now playing card: the preview thumbnail at `seconds` in
    the account's session's file. The session's item is the one Quick clip
    opens (cached, so opening it after is quicker); `rk` is the session's
    rating key, so a session that moved on to the next episode isn't shown
    the last one's file. 404: no frame (the card shows the poster instead)."""
    key = (acct, str(session_key), rk)
    hit = _frame_parts.get(key)
    if hit and time.time() - hit[0] < hit[2]:
        pid = hit[1]
    else:
        hold = CM.ITEM_TTL_SECONDS
        try:
            item = PX._get_item(acct, session_key=session_key)
            # Moved on to another item: read it, but leave the session's cached
            # item alone (a Clip screen still open on the last episode exports
            # from that cache).
            if rk and str(item.rating_key) != rk:
                item = c.inspect_session(session_key, acct)[0]
            pid = PX._part_id(item)
        except c.ClipError:
            # Only briefly: a failed lookup kept as "no frames" for the full 30
            # minutes would leave the card on the poster after one hiccup. A
            # file with no part ID is kept the full time.
            pid, hold = None, FRAME_RETRY_SECONDS
        if len(_frame_parts) > 200:
            _frame_parts.clear()
        _frame_parts[key] = (time.time(), pid, hold)
    if pid is None:
        return Response(status_code=404)
    return _thumb_bytes(pid, seconds)
