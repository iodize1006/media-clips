"""Routes: a show, seen marks, a library item, posters."""
import io
import urllib.error
from fastapi import Depends, Query
from fastapi.responses import Response
from PIL import Image, ImageFilter
from pydantic import BaseModel, Field
import clipper as c
import itemids as ID
import servers as MS
import spoilers as SP
import libaccess as LA
import seen as SN
import watchstate as WS
from fastapi import APIRouter
from web import common as CM
from web import access as AC
from web import plex as PX
from web import library as LB
from web import indexwork as IW
from web import readopen as RO
from web import api_play as APL
from web import replaced as RL


router = APIRouter()

# One transparent pixel.
NO_PICTURE = (b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\x00\x00\x00!\xf9\x04\x01\x00\x00\x00\x00"
              b",\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;")


def _account_seasons(acct, show_key, seasons):
    """Plex's season list with viewedLeafCount as this account's: the owner's
    as Plex has it (PLEX_TOKEN is the owner's), anyone else's from their own
    Plex state or their Tautulli plays, whichever has more."""
    if acct == str(c.OWNER_PLEX_ID):
        return seasons
    watched = LB._tautulli_watched(acct, str(show_key), "grandparent_rating_key").get("seasons", {})
    if WS.enabled():
        WS.prefetch(acct, [s["ratingKey"] for s in seasons if s.get("ratingKey")])
    own = lambda s: ((WS.meta(acct, s.get("ratingKey")) if WS.enabled() else None) or {}).get("viewedLeafCount") or 0
    return [dict(s, viewedLeafCount=max(int(own(s)), len(watched.get(str(s.get("ratingKey")), ())))) for s in seasons]


def _furthest(acct, seasons, season, metas):
    """(season, episode) of the furthest episode started in the show, as
    far as the open season can tell: a later season with anything watched
    puts it past everything here; otherwise this season's own episodes.
    seasons: as _account_seasons gives them."""
    later = [int(s.get("index") or 0) for s in seasons
             if season > 0 and int(s.get("index") or 0) > season and int(s.get("viewedLeafCount") or 0) > 0]
    if later:
        return (max(later), 0)
    return SP.furthest_reached((season, int(m.get("index") or 0), LB._watch(acct, m)) for m in metas)


def _default_season(seasons):
    """The season the account is up to: the last one with anything watched,
    or the next one if that's finished. Nothing watched: the first."""
    regular = [s for s in seasons if int(s.get("index") or 0) > 0] or seasons
    started = [i for i, s in enumerate(regular) if int(s.get("viewedLeafCount") or 0) > 0]
    if not started:
        return int(regular[0].get("index") or 0) if regular else None
    i = started[-1]
    s = regular[i]
    if int(s.get("viewedLeafCount") or 0) >= int(s.get("leafCount") or 0) and i + 1 < len(regular):
        s = regular[i + 1]
    return int(s.get("index") or 0)


@router.get("/api/library/show/{rating_key}")
def library_show(rating_key: int, season: int | None = None, hide: str | None = None,
                 counts_as_watched: str | None = None,
                 acct: str = Depends(AC.account)):
    prefs = SP.Prefs.from_query(hide, counts_as_watched)
    meta = (PX._md_list(f"/library/metadata/{rating_key}") or [{}])[0]
    if meta.get("type") != "show":
        raise c.ClipError("not a show", status=404)
    LA.require(acct, meta)
    seasons = _account_seasons(acct, rating_key, LB._seasons(rating_key))
    if not seasons:
        raise c.ClipError("this show has no seasons in Plex", status=404)
    if season is None or not any(int(x.get("index") or 0) == season for x in seasons):
        season = _default_season(seasons)
    sea = next(x for x in seasons if int(x.get("index") or 0) == season)
    try:
        IW._worker.bump(rating_key)     # its unread episodes jump the index worker's queue
    except Exception as e:
        CM.log.warning("index worker: bump: %s", e)
    metas = [m for m in PX._md_list(f"/library/metadata/{sea['ratingKey']}/children") if m.get("type") == "episode"]
    if WS.enabled() and acct != str(c.OWNER_PLEX_ID):
        WS.prefetch(acct, [m["ratingKey"] for m in metas])
    furthest = _furthest(acct, seasons, season, metas) if prefs.rule == "furthest" else None
    eps = []
    for m in metas:
        e = int(m.get("index") or 0)
        w = LB._watch(acct, m)
        base = LB._watch_base(acct, m) if w.seen else w
        row = {"rating_key": str(m["ratingKey"]), "index": e,
               "label": f"S{season:02d}E{e:03d} · {m.get('title') or ''}",
               "duration": int(m.get("duration") or 0) // 1000,
               "watched": base.watched, "offset": w.offset, "seen": w.seen, "stop_at": PX._stop_at(acct, m),
               "thumb": f"/api/poster/{m['ratingKey']}?w=192&wide=1"}
        eps.append(LB._spoil(acct, row, m, prefs, SP.is_reached(season, e, furthest)))
    return AC.granted(acct, {
        "show": {"rating_key": str(rating_key), "title": meta.get("title"), "year": meta.get("year"),
                 "poster": f"/api/poster/{rating_key}", "seasons": len([s for s in seasons if int(s.get("index") or 0) > 0])},
        "seasons": [{"index": int(s.get("index") or 0),
                     "label": "Specials" if int(s.get("index") or 0) == 0 else f"S{int(s.get('index') or 0)}",
                     "count": int(s.get("leafCount") or 0), "watched": int(s.get("viewedLeafCount") or 0)}
                    for s in seasons],
        "season": season,
        "season_key": str(sea["ratingKey"]),
        "episodes": eps,
        "seen": _seen_view(acct, rating_key, str(sea["ratingKey"])),
        "server": CM.SERVER_NAME,
    })


def _seen_view(acct, show_key=None, season_key=None, item_key=None):
    """What's marked around one item, for the Mark as seen sheet: the show,
    this season, Seen up to here (the show's one moving point), the item."""
    mk = SN.marks(acct)
    keys = [str(k) for k in (show_key, season_key, item_key) if k]
    metas = PX._metas(keys) if mk.guids and keys else {}
    guid = lambda k: (metas.get(str(k)) or {}).get("guid")
    th = mk.through_mark(show_key, guid(show_key)) if show_key else None
    return {"show": bool(show_key) and bool(mk.show_mark(show_key, guid(show_key))),
            "season": bool(season_key) and bool(mk.season_mark(season_key, guid(season_key))),
            "through": {"season": th[0], "index": th[1]} if th else None,
            "item": bool(item_key) and bool(mk.item_mark(item_key, guid(item_key)))}


@router.get("/api/seen/state")
def seen_state(show_key: str | None = Query(None, pattern=r"^\d{1,12}$"),
               season_key: str | None = Query(None, pattern=r"^\d{1,12}$"),
               rating_key: str | None = Query(None, pattern=r"^\d{1,12}$"), acct: str = Depends(AC.account)):
    return _seen_view(acct, show_key, season_key, rating_key)


@router.get("/api/seen")
def seen_list(acct: str = Depends(AC.account)):
    """Every Seen mark this account has, with titles (gear → Seen marks).
    Marks on items outside the account's libraries are left out."""
    mk = SN.marks(acct)
    keys = set(mk.shows) | set(mk.seasons) | set(mk.items) | set(mk.through)
    metas = PX._metas(sorted(keys)) if keys else {}
    gone = keys - set(metas)
    if gone and RL.follow_quietly(gone):
        return seen_list(acct)
    out = []

    def add(level, rk, **kw):
        m = metas.get(str(rk))
        if not m or not LA.ok(acct, m):
            return
        t = m.get("type")
        if t == "episode":
            s, e = int(m.get("parentIndex") or 0), int(m.get("index") or 0)
            title, label = m.get("grandparentTitle") or "", f"S{s:02d}E{e:02d}"
        elif t == "season":
            i = int(m.get("index") or 0)
            title, label = m.get("parentTitle") or "", "Specials" if i == 0 else f"Season {i}"
        else:
            title, label = m.get("title") or "", ("Whole show" if t == "show" else "Movie")
        out.append({"level": level, "rating_key": str(rk), "title": title, "label": label, **kw})
    for k in mk.shows:
        add("show", k)
    for k in mk.seasons:
        add("season", k)
    for k in mk.items:
        add("movie" if (metas.get(k) or {}).get("type") == "movie" else "episode", k)
    for k, (s, i) in mk.through.items():
        add("through", k, season=s, index=i)
    for o in out:
        if o["level"] == "through":
            o["label"] = f"Seen up to S{o['season']:02d}E{o['index']:02d}"
    out.sort(key=lambda o: (o["title"].casefold(), o["label"]))
    return {"marks": out}


class SeenMark(BaseModel):
    rating_key: str = Field(pattern=r"^\d{1,12}$")
    level: str = Field(max_length=10)
    on: bool = True
    season: int | None = Field(None, ge=0, le=999)
    index: int | None = Field(None, ge=0, le=9999)
    show_key: str | None = Field(None, pattern=r"^\d{1,12}$")     # for the Show screen's view in the answer
    season_key: str | None = Field(None, pattern=r"^\d{1,12}$")
    item_key: str | None = Field(None, pattern=r"^\d{1,12}$")      # the item the sheet is about


@router.put("/api/seen")
def seen_mark(req: SeenMark, acct: str = Depends(AC.account)):
    """Mark as seen / unmark (seen.py). Answers the Show screen's toggles
    when show_key is given. Only touches this account's marks."""
    try:
        m = PX._metas([req.rating_key]).get(req.rating_key)
        if m and req.on:
            ID.remember([m])           # so the mark outlives this item number
        SN.set_mark(acct, req.rating_key, req.level, req.on, req.season, req.index, guid=(m or {}).get("guid"))
    except SN.SeenError as e:
        raise c.ClipError(str(e)) from e
    return {"ok": True, "seen": _seen_view(acct, req.show_key, req.season_key, req.item_key)
            if (req.show_key or req.item_key) else None}


@router.get("/api/library/item/{rating_key}")
def library_item(rating_key: int, lang: str = "eng", acct: str = Depends(AC.account)):
    """Clip screen details for a library item: tracks from Plex's current
    selection, the stop marker from Plex's resume point."""
    item = PX._get_item(acct, library_key=rating_key, fresh=True)
    RO._prefetch_lines(item, lang)
    d = APL._with_limits(APL._details(item, lang), acct)
    d["library_key"] = str(rating_key)
    d["resume"] = PX._resume(item, acct)
    if item.kind == "episode":   # Back goes to the show, on this season
        d["show_key"] = str(item.md.get("grandparent_rating_key") or "")
        d["season"] = int(item.md.get("parent_media_index") or 0)
    return AC.granted(acct, d)


# ---------- posters ----------

@router.get("/api/poster/{rating_key}")
def poster(rating_key: int, w: int = Query(160, ge=40, le=600), wide: bool = False,
           blur: bool = False, acct: str = Depends(AC.account)):
    """Poster through the server, so the browser never needs
    the API key or the Plex token. rating_key is an int, so only Plex
    metadata images can be requested. wide=1: a 16:9 box (episode
    thumbnails on the Show screen). blur=1, or a thumbnail the spoiler
    rules hid from this account (asked for without blur=1 too): blurred
    here, so the picture itself never reaches the page. Only for items
    the server has shown this account (see granted())."""
    if not AC.may_see(acct, "poster", rating_key):
        return Response(status_code=404)
    try:
        body, ctype = MS.poster(rating_key, w, w * 9 // 16 if wide else w * 3 // 2)
    except urllib.error.HTTPError as e:
        if e.code in (400, 404, 500):  # no picture (Plex's resizer answers 500 for one it can't read)
            # An empty picture, not an error: the page then shows its plain
            # box rather than the browser's broken-image icon. Not kept long,
            # as one may be added.
            return Response(NO_PICTURE, media_type="image/gif", headers={"Cache-Control": "private, max-age=600"})
        raise c.ClipError(f"poster {rating_key}: Plex answered HTTP {e.code}", status=502, public="Media server unavailable") from e
    except OSError as e:
        raise c.ClipError(f"poster {rating_key}: {e}", status=502) from e
    if not ctype.startswith("image/"):
        raise c.ClipError(f"poster {rating_key}: the media server returned {ctype}", status=502)
    forced = str(rating_key) in LB._hidden_art.get(acct, ())
    if blur or forced:
        body, ctype = _blurred(body), "image/jpeg"
        # Asked for the plain URL but hidden: don't let the browser keep it
        # under that URL (it would show blurred after the episode is watched).
        if forced and not blur:
            return Response(body, media_type=ctype, headers={"Cache-Control": "no-store"})
    return Response(body, media_type=ctype, headers={"Cache-Control": "private, max-age=86400"})


def _blurred(body):
    """Shrunk to a few pixels, scaled back and blurred: nothing in it can be
    made out or recovered, and it looks like a CSS blur."""
    try:
        im = Image.open(io.BytesIO(body)).convert("RGB")
    except OSError as e:
        raise c.ClipError(f"poster: unreadable image ({e})", status=502) from e
    small = im.resize((max(1, im.width // 12), max(1, im.height // 12)), Image.BILINEAR)
    im = small.resize(im.size, Image.BILINEAR).filter(ImageFilter.GaussianBlur(max(2, im.width / 40)))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=70)
    return out.getvalue()
