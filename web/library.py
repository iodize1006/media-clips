"""Library rows as an account sees them: watched state, spoilers, season and episode jumps."""
import threading
import time
import clipper as c
import servers as MS
import spoilers as SP
import seen as SN
import watchstate as WS
from web import common as CM
from web import plex as PX
from web import titles as TT


# ----- spoilers (spoilers.py decides; these apply it to library rows) -----

_hidden_art = {}   # account -> rating keys whose thumbnail it gets only blurred (poster())


_tw_cache = {}           # (acct, key) -> (time, {rating_key: (watched, max percent)})
_tw_lock = threading.Lock()
TW_TTL = 60


def _tautulli_watched(acct, key, by):
    """Another account's plays of one show (by='grandparent_rating_key') or
    item ('rating_key'), from Tautulli history: rating key -> (watched,
    furthest percent), plus "seasons": season rating key -> set of watched
    episode rating keys. Cached a minute, so a Show screen is one call."""
    now = time.time()
    with _tw_lock:
        hit = _tw_cache.get((acct, key))
        if hit and now - hit[0] < TW_TTL:
            return hit[1]
    try:
        rows = (MS.plays(user_id=acct, length=2000, **{by: key}).get("data") or []) if MS.tracker() else []
    except c.ClipError as e:
        CM.log.warning("watch state for %s: %s; counting as unwatched", acct, e)
        rows = []
    out, seasons = {}, {}
    for r in rows:
        rk = str(r.get("rating_key"))
        w, pct = out.get(rk, (False, 0))
        out[rk] = (w or r.get("watched_status") == 1, max(pct, int(r.get("percent_complete") or 0)))
        if out[rk][0] and r.get("parent_rating_key"):
            seasons.setdefault(str(r["parent_rating_key"]), set()).add(rk)
    out["seasons"] = seasons
    with _tw_lock:
        if len(_tw_cache) > 500:
            _tw_cache.clear()
        _tw_cache[(acct, key)] = (now, out)
    return out


def _watch(acct, m):
    """This account's watch state for a Plex item. The owner's comes from
    Plex (PLEX_TOKEN is the owner's, so viewCount/viewOffset are the
    owner's only). Anyone else's comes from their Tautulli history: watched,
    and the furthest point reached as a share of the item's length. Plex's
    own per-user state (marked watched without playing) is added by
    watch-state sync (watchstate.py, which reads it with that account's
    server token); when unsure, unwatched.
    A Seen mark counts as watched here; _watch_base is the state without it."""
    w = _watch_base(acct, m)
    mark = SN.marks(acct).how(m)
    # A Seen mark counts as watched (seen.py); Plex's state is left as it is.
    return SP.Watch(watched=True, offset=w.offset, duration=w.duration, seen=mark) if mark else w


def _watch_base(acct, m):
    """The watch state from Plex / Tautulli, ignoring Seen marks."""
    if acct == str(c.OWNER_PLEX_ID):
        w = SP.from_plex(m)
    else:
        gp = m.get("grandparentRatingKey")
        plays = _tautulli_watched(acct, str(gp), "grandparent_rating_key") if gp else \
            _tautulli_watched(acct, str(m.get("ratingKey")), "rating_key")
        watched, pct = plays.get(str(m.get("ratingKey")), (False, 0))
        dur = int(m.get("duration") or 0) // 1000
        w = SP.Watch(watched=watched, offset=dur * pct // 100, duration=dur)
        # Watch-state sync (watchstate.py, always on): the account's own
        # Plex state counts too (marked watched by hand, plays from before
        # Tautulli). Tautulli only adds; Plex can't take a play away.
        pm = WS.meta(acct, m.get("ratingKey")) if WS.enabled() else None
        if pm:
            p = SP.from_plex(pm)
            w = SP.Watch(watched=w.watched or p.watched, offset=max(w.offset, p.offset), duration=w.duration)
    return w


def _spoil(acct, row, m, prefs, reached=False):
    """An episode row through the spoiler rules: masked title when hidden,
    and its thumbnail (if it has one) only ever served blurred."""
    out = SP.redact_episode(row, _watch(acct, m), prefs, reached)
    keys = _hidden_art.setdefault(acct, set())
    rk = str(m["ratingKey"])
    if out.pop("thumb_blur"):
        keys.add(rk)
        if out.get("thumb"):
            out["thumb"] += "&blur=1"
    else:
        keys.discard(rk)
    return out


def _lib_row(m, acct=None, prefs=None):
    """One search result row, shaped like a History row. Episodes go
    through the spoiler rules when acct and prefs are given."""
    t = m.get("type")
    row = {"rating_key": str(m["ratingKey"]), "type": t, "title": m.get("title") or ""}
    if t == "episode":
        s, e = int(m.get("parentIndex") or 0), int(m.get("index") or 0)
        row.update(title=m.get("grandparentTitle") or "", label=f"S{s:02d}E{e:03d} · {m.get('title') or ''}",
                   poster=f"/api/poster/{m.get('grandparentRatingKey') or m['ratingKey']}",
                   show_key=str(m.get("grandparentRatingKey") or ""),
                   season_key=str(m.get("parentRatingKey") or ""), season=s, index=e)
        if prefs is not None:
            row = _spoil(acct, row, m, prefs, _reached(acct, m, prefs))   # furthest rule too
    elif t == "show":
        n = int(m.get("childCount") or 0)
        row.update(label=" · ".join(x for x in ["Show", str(m.get("year") or ""),
                   f"{n} season{'' if n == 1 else 's'}" if n else ""] if x),
                   poster=f"/api/poster/{m['ratingKey']}")
    else:
        row.update(label=" · ".join(x for x in ["Movie", str(m.get("year") or "")] if x),
                   poster=f"/api/poster/{m['ratingKey']}")
    return row


def _seasons(show_key):
    hit = PX._shows.get(str(show_key))
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    seasons = sorted((m for m in PX._md_list(f"/library/metadata/{show_key}/children") if m.get("type") == "season"),
                     key=lambda m: (int(m.get("index") or 0) == 0, int(m.get("index") or 0)))   # Specials last
    PX._trim(PX._shows, PX.SHOWS_CAP, 60)
    PX._shows[str(show_key)] = (time.time(), seasons)
    return seasons


def _plex_index(v):
    """A Plex season or episode number, or -1 when it has none. 0 is a real
    number: Specials are season 0 (`v or -1` would make "show s0" and a
    season-0 search find nothing)."""
    try:
        return int(v) if v is not None and v != "" else -1
    except (TypeError, ValueError):
        return -1


def _episode_jump(q, acct, prefs):
    """'harbor s2e5' / 'harbor 2x05' -> that episode, or None."""
    m = PX._EP_CODE.match(q.strip())
    if not m or not m.group(1).strip():
        return None
    season, ep = int(m.group(2) or m.group(4)), int(m.group(3) or m.group(5))
    shows = TT._title_search(m.group(1).strip(), limit=3, acct=acct)["show"]
    if not shows:
        return None
    show = shows[0]
    sea = next((x for x in _seasons(show["ratingKey"]) if _plex_index(x.get("index")) == season), None)
    if not sea:
        return None
    hit = next((x for x in PX._md_list(f"/library/metadata/{sea['ratingKey']}/children")
                if _plex_index(x.get("index")) == ep), None)
    if not hit:
        return None
    hit.setdefault("grandparentTitle", show.get("title"))
    hit.setdefault("grandparentRatingKey", show["ratingKey"])
    hit.setdefault("parentIndex", season)
    return _lib_row(hit, acct, prefs)


def _season_jump(q, acct):
    """'harbor s1' / 'harbor season 1' / 'harbor season1' -> that season of
    the show, as a row opening the Show screen on it, or None."""
    m = PX._SEASON_CODE.match(q.strip())
    if not m or not m.group(1).strip():
        return None
    season = int(m.group(2))
    shows = TT._title_search(m.group(1).strip(), limit=3, acct=acct)["show"]
    if not shows:
        return None
    show = shows[0]
    sea = next((x for x in _seasons(show["ratingKey"]) if _plex_index(x.get("index")) == season), None)
    if not sea:
        return None
    n = int(sea.get("leafCount") or 0)
    return {"rating_key": str(show["ratingKey"]), "type": "season", "season": season,
            "title": show.get("title") or "",
            "label": " · ".join(x for x in ["Specials" if season == 0 else f"Season {season}",
                                             f"{n} episode{'' if n == 1 else 's'}" if n else ""] if x),
            "poster": f"/api/poster/{show['ratingKey']}"}


def _part_file(m):
    """The item's first file as the media server has it, or None."""
    try:
        return m["Media"][0]["Part"][0]["file"] or None
    except (KeyError, IndexError, TypeError):
        return None


def _part_of(m):
    try:
        return int(m["Media"][0]["Part"][0]["id"])
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def _seen_s(acct, m, prefs):
    """How far into this item the account may see (seconds; inf = all).
    Under the "furthest" rule an episode before the furthest one started in
    its show counts as seen, as on the Show screen (else search would hide
    those episodes' lines)."""
    return SP.seen_until(_watch(acct, m), prefs.rule, _reached(acct, m, prefs))


def _reached(acct, m, prefs):
    """Under the "furthest" rule: is episode m before the furthest episode
    the account started in its show (specials excepted: SP.is_reached)?
    The show's episodes come from _show_leaves (cached a minute)."""
    if prefs.rule != "furthest" or m.get("type") != "episode" or not m.get("grandparentRatingKey"):
        return False
    # As the Show screen: a started episode before the furthest counts as
    # passed too (otherwise one abandoned at 2:00 hides its later lines while
    # a never-started one shows them all), and specials go by the specials
    # started.
    season = int(m.get("parentIndex") or 0)
    both = _show_furthest(acct, str(m["grandparentRatingKey"]))
    if both is False:
        return False                    # can't tell: the stricter answer
    return SP.is_reached(season, int(m.get("index") or 0), both[season == 0])


FURTHEST_TTL = 10.0                     # seconds: one search page asks per result, twice
_furthest_memo = {}                     # (acct, show) -> (time, furthest)


def _show_furthest(acct, show):
    """SP.furthest_reached over the show's episodes for acct, (regular
    seasons, specials), kept FURTHEST_TTL seconds; False when the show can't
    be read. Watch states of anyone but the owner are read in one batch
    first (one by one, a 600-episode show takes ~600 Plex calls per
    search)."""
    now = time.monotonic()
    hit = _furthest_memo.get((acct, show))
    if hit and now - hit[0] < FURTHEST_TTL:
        return hit[1]
    try:
        leaves = PX._show_leaves(show)
    except Exception:
        return False
    if WS.enabled() and acct != str(c.OWNER_PLEX_ID):
        WS.prefetch(acct, [e.get("ratingKey") for e in leaves if e.get("ratingKey")], stale_ok=True)
    eps = [(int(e.get("parentIndex") or 0), int(e.get("index") or 0), _watch(acct, e)) for e in leaves]
    # (regular seasons, specials): specials are outside the order (SP.is_reached).
    furthest = (SP.furthest_reached(x for x in eps if x[0] > 0), SP.furthest_reached(x for x in eps if x[0] == 0))
    if len(_furthest_memo) > 500:
        _furthest_memo.clear()
    _furthest_memo[(acct, show)] = (now, furthest)
    return furthest
