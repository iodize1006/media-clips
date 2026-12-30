"""Talking to the media server, and the caches of its answers: items, metadata, show episodes."""
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
import clipper as c
import libaccess as LA
import servers as MS
import watchstate as WS
from web import common as CM


# ---------- play details ----------

def _plex_json(path, timeout=10):
    return MS.query(path, timeout)


def _part_id(item):
    """Plex part ID for preview thumbnails. Tautulli's metadata
    usually carries it; otherwise ask Plex and match on the file path."""
    if item.part.get("id"):
        return int(item.part["id"])
    md = _plex_json(f"/library/metadata/{item.rating_key}")
    for meta in md.get("MediaContainer", {}).get("Metadata", []):
        for media in meta.get("Media", []):
            for part in media.get("Part", []):
                if os.path.realpath(part.get("file", "")) == item.src:
                    return int(part["id"])
    return None


# Opening the Clip screen inspects the item once and keeps it here, so
# stills and Save don't redo the Tautulli + ffprobe work, and a paused
# session can still be saved after playback resumes or stops.
_items = {}
ITEMS_CAP = 300     # opened items kept: one per account, item and way in, so they need a cap


def _trim(cache, cap, ttl):
    """Keep a (key -> (when, value)) cache to `cap` entries: drop what's
    older than `ttl` (never reused anyway), then the oldest. Called before
    an insert, so a cache that's under its cap costs nothing."""
    if len(cache) < cap:
        return
    now = time.time()
    by_age = sorted(list(cache.items()), key=lambda kv: kv[1][0])
    extra = len(by_age) - cap + 1
    for k, (when, *_) in by_age:
        if extra <= 0 and now - when < ttl:
            break
        cache.pop(k, None)
        extra -= 1


def _item_key(acct, row_id, rating_key, session_key, library_key=None):
    """Per account: an item carries what that account watched (tracks,
    subtitles)."""
    if library_key:
        return (acct, "lib", str(library_key))
    if session_key:
        return (acct, "session", str(session_key))
    if row_id and rating_key:
        return (acct, "row", str(row_id), str(rating_key))
    raise c.ClipError("need row_id + rating_key (history), session_key (now playing) or library_key")


def _get_item(acct, row_id=None, rating_key=None, session_key=None, fresh=False, library_key=None):
    key = _item_key(acct, row_id, rating_key, session_key, library_key)
    hit = _items.get(key)
    if hit and not fresh and time.time() - hit[0] < CM.ITEM_TTL_SECONDS:
        return hit[1]
    if library_key:
        # An account only opens items in libraries shared with it (libaccess.py).
        LA.require(acct, _metas([library_key]).get(str(library_key)))
        item = c.inspect_library(library_key, _own_tracks(acct, library_key))
    elif session_key:
        item = c.inspect_session(session_key, acct)[0]
    elif not MS.tracker():
        # A link to a play from when Tautulli was set up: its title, as a library pick.
        LA.require(acct, _metas([rating_key]).get(str(rating_key)))
        item = c.inspect_library(rating_key, _own_tracks(acct, rating_key))
    else:
        _own_row(acct, row_id, rating_key)
        item = c.inspect(row_id, _now_at(acct, row_id, rating_key))
    _trim(_items, ITEMS_CAP, CM.ITEM_TTL_SECONDS)
    _items[key] = (time.time(), item)
    return item


def _own_tracks(acct, rating_key):
    """The tracks this account has selected on the item (Plex remembers them
    per account), None for the owner's or when they can't be read."""
    if acct == str(c.OWNER_PLEX_ID) or not WS.enabled():
        return None
    tok = WS.token_for(acct)
    if not tok:
        return None
    try:
        return MS.selected_tracks(rating_key, tok) or None
    except (OSError, ValueError) as e:
        CM.log.warning("tracks as %s has them: %s; using the owner's", acct, type(e).__name__)
        return None


def _now_at(acct, row_id, rating_key):
    """The item a history row opens: its own, or the copy there now when its
    file was replaced (replaced.py). The row was checked to be the
    account's, by its old number; the copy is checked for access there."""
    if str(rating_key) not in _removed({str(rating_key)}):
        return rating_key
    from web import replaced as RL
    rows = MS.plays(user_id=acct, rating_key=rating_key, grouping=0, length=1000).get("data") or []
    row = next((r for r in rows if str(r.get("row_id")) == str(row_id)), None)
    m = RL.current(acct, [row], now=True).get(str(rating_key)) if row else None
    return m["ratingKey"] if m else rating_key


def _stop_at(acct, m):
    """Where the Clip screen will put its "Stopped at" line for this item,
    from its Plex metadata (makeMarker's rule for a library item: the
    account's own resume point, between 0 and 90%), else None. Sent with
    search results and a show's episodes, so the page's opening leaves room
    for that line instead of the pane moving down once the details arrive."""
    if acct != str(c.OWNER_PLEX_ID):
        m = (WS.meta(acct, m.get("ratingKey")) if WS.enabled() else None) or {}
    try:
        off, dur = int(m.get("viewOffset") or 0) // 1000, int(m.get("duration") or 0) // 1000
    except (TypeError, ValueError):
        return None
    return off if 0 < off < 0.9 * dur else None


def _resume(item, acct):
    """The account's own resume point in Plex, in seconds: where it last
    stopped a partly watched item. None once it's finished (Plex clears it) or if Plex can't be
    asked. Tautulli keeps no per-play position, only a whole-number percent,
    so the page uses this to sharpen that estimate when the two agree."""
    if acct != str(c.OWNER_PLEX_ID):
        off = ((WS.meta(acct, item.rating_key) if WS.enabled() else None) or {}).get("viewOffset")
        return int(off) // 1000 if off else None
    try:
        md = _plex_json(f"/library/metadata/{item.rating_key}")
        meta = (md.get("MediaContainer", {}).get("Metadata") or [{}])[0]
        off = meta.get("viewOffset")
        return int(off) // 1000 if off else None
    except Exception:
        return None


def _own_row(acct, row_id, rating_key):
    """A history row is only opened by the account that watched it (rows
    are numbered, so anyone could count through them). 404 otherwise."""
    if acct == str(c.OWNER_PLEX_ID):
        return
    rows = MS.plays(user_id=acct, rating_key=rating_key, length=1000).get("data") or []
    if not any(str(r.get("row_id")) == str(row_id) for r in rows):
        raise c.ClipError("that play isn't in your history", status=404)


# ---------- library ----------
# Straight to Plex (the owner's token): search, a show's seasons and episodes. Tautulli
# is still used for an item's metadata once it's opened (inspect_library).

LIB_TYPES = ("show", "movie", "episode")
_EP_CODE = re.compile(r"^(.*?)[\s.]*(?:s(\d{1,2})\s*e(\d{1,4})|(\d{1,2})x(\d{1,4}))$", re.I)
_SEASON_CODE = re.compile(r"^(.*?)[\s.]+(?:s|season\s*)(\d{1,2})$", re.I)   # "harbor s1", "harbor season 1"
_shows = {}    # show rating key -> (time, seasons), so switching season is one Plex call
SHOWS_CAP = 200   # shows kept in _shows and _leaves


_removed_off_until = [0.0]


def _removed(keys):
    """Rating keys whose item is gone: not in Plex any more, or its file no
    longer on disk (a disposable library folder). Plex unreachable: none
    (never grey out a row on a guess). One call per 50 keys, cached a minute."""
    keys = [k for k in keys if k.isdigit()]
    if not keys:
        return set()
    now, out, need = time.time(), set(), []
    with _md_lock:
        for k in keys:
            hit = _md_cache.get(k)
            if hit and now - hit[0] < MD_TTL:
                out.add(k) if _file_gone(hit[1]) else None
            else:
                need.append(k)
    if time.time() < _removed_off_until[0]:
        return out                  # Plex failed a moment ago: don't make every History load wait
    for i in range(0, len(need), 50):
        chunk = need[i:i + 50]
        try:
            rows = _plex_json("/library/metadata/" + ",".join(chunk), timeout=3).get("MediaContainer", {}).get("Metadata") or []
        except Exception as e:
            # (A 404 while it doesn't answer at all is a proxy's in front of it.)
            if getattr(e, "status", None) != 404 or not MS.is_up():      # Plex down, slow or misconfigured: grey nothing out
                CM.log.warning("history: removed check skipped: %s", e)
                _removed_off_until[0] = time.time() + 60
                return out
            rows = []                                  # it has none of them
        got = {str(m.get("ratingKey")): m for m in rows}
        with _md_lock:
            if len(_md_cache) > 5000:
                _md_cache.clear()
            for m in rows:
                _md_cache[str(m["ratingKey"])] = (now, m)
        out |= {k for k in chunk if k not in got or _file_gone(got[k])}
    return out


def _file_gone(m):
    """Every version's every part is missing from a mounted, non-empty
    library root (an unmounted or empty root means "unknown", not gone)."""
    files = [p.get("file") for md in (m.get("Media") or []) for p in (md.get("Part") or []) if p.get("file")]
    if not files:
        return False
    try:
        roots = c.media_roots()
    except c.ClipError:
        return False
    for f in files:
        real = os.path.realpath(f)
        root = next((r for r in roots if real.startswith(r)), None)
        if root is None or not _root_ok(root) or os.path.exists(f):
            return False
    return True


_roots_seen = {}            # root -> (time, mounted and non-empty)


def _root_ok(root):
    hit = _roots_seen.get(root)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    try:
        ok = bool(os.listdir(root))
    except OSError:
        ok = False
    _roots_seen[root] = (time.time(), ok)
    return ok


def _md_list(path):
    return _plex_json(path).get("MediaContainer", {}).get("Metadata") or []


def _search(q, limit=10, acct=None):
    """Plex's own search. acct: only items in that account's libraries
    (libaccess.py); None = all (admin-only callers)."""
    hubs = _plex_json("/hubs/search?" + urllib.parse.urlencode(
        {"query": q, "limit": limit, "includeCollections": 0})).get("MediaContainer", {}).get("Hub") or []
    found = {t: [] for t in LIB_TYPES}
    for h in hubs:
        if h.get("type") in found:
            found[h["type"]] += [m for m in h.get("Metadata") or [] if m.get("type") == h["type"]
                                 and (acct is None or LA.ok(acct, m))]
    return found
_md_cache = {}                 # rating key -> (time, Plex metadata)
_md_lock = threading.Lock()
MD_TTL = 60
MD_STALE = 1800                # search may use details this old while they refresh in the background
_md_refreshing = set()         # keys a background refresh is fetching
_leaves = {}                   # show rating key -> (time, its episodes)
_lib_total = [0, None]         # [time, (movies, episodes)]
_lib_titles = [0, None]        # [time, [show and movie entries]] (_title_cache)
_md_gone = {}                  # rating key -> when the media server last answered without it


def _md_fetch(keys):
    """Plex metadata for keys, 50 per call, the calls side by side; into the
    cache. Returns {rating key: metadata}."""
    chunks = [keys[i:i + 50] for i in range(0, len(keys), 50)]

    def one(chunk):
        try:
            return _md_list("/library/metadata/" + ",".join(chunk))
        except c.ClipError as e:
            if e.status != 404:     # a removed item is normal: it's left out like any missing key
                CM.log.warning("search: metadata: %s", e)
            return []
    if len(chunks) > 1:
        with ThreadPoolExecutor(max_workers=min(4, len(chunks))) as ex:
            got = [m for rows in ex.map(one, chunks) for m in rows]
    else:
        got = one(chunks[0]) if chunks else []
    now, out = time.time(), {}
    with _md_lock:
        if len(_md_cache) > 5000:      # full metadata is several KB each (Media, Part, Stream)
            _md_cache.clear()
        for m in got:
            out[str(m["ratingKey"])] = m
            _md_cache[str(m["ratingKey"])] = (now, m)
        if len(_md_gone) > 5000:
            _md_gone.clear()
        for k in keys:                 # asked for and not there: gone from the server
            if str(k) not in out:
                _md_gone[str(k)] = now
            else:
                _md_gone.pop(str(k), None)
    return out


def _known_gone(k):
    """The media server answered without this item lately (deleted since it was indexed)."""
    t = _md_gone.get(str(k))
    return t is not None and time.time() - t < MD_STALE


def _md_refresh_later(keys):
    """Fetch keys again in the background (one fetch per key at a time)."""
    with _md_lock:
        keys = [k for k in keys if k not in _md_refreshing]
        _md_refreshing.update(keys)
    if not keys:
        return

    def run():
        try:
            _md_fetch(keys)
        finally:
            with _md_lock:
                _md_refreshing.difference_update(keys)
    threading.Thread(target=run, name="md-refresh", daemon=True).start()


def _metas(keys, stale_ok=False, fetch=True):
    """Plex metadata for many rating keys (calls of 50, side by side),
    cached a minute: watch state changes, titles don't. stale_ok (dialogue
    search, where fetching them is most of its "plex" stage, 190-620 ms):
    details up to MD_STALE old are used as they are and fetched again in
    the background, so the next search has them fresh. Watch state read
    that way can lag a few minutes: usually an episode just finished
    stays masked for a search; an item marked unwatched in the media
    server can show its lines for that long too (rare). fetch=False: only
    what's cached; the rest is fetched in the background for the next
    search or page."""
    now, out, need, later = time.time(), {}, [], []
    with _md_lock:
        for k in keys:
            hit = _md_cache.get(str(k))
            age = now - hit[0] if hit else None
            if hit and age < MD_TTL:
                out[str(k)] = hit[1]
            elif hit and stale_ok and age < MD_STALE:
                out[str(k)] = hit[1]
                later.append(str(k))
            else:
                need.append(str(k))
    if not fetch:
        # The caller reads these in the background, once, with the stale ones (a thread per 50 otherwise).
        out["_later"] = later + [k for k in need if not _known_gone(k)]
        later, need = [], []
    if later:
        _md_refresh_later(later)
    out.update(_md_fetch(need))
    return out


def _show_leaves(show_key):
    hit = _leaves.get(str(show_key))
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    eps = [m for m in _md_list(f"/library/metadata/{show_key}/allLeaves") if m.get("type") == "episode"]
    _trim(_leaves, SHOWS_CAP, 60)
    _leaves[str(show_key)] = (time.time(), eps)
    return eps


def _library_totals():
    """(movies, episodes) in Plex's movie and show libraries, for "Dialogue
    read for N of M"; cached 10 minutes."""
    if _lib_total[1] and time.time() - _lib_total[0] < 600:
        return _lib_total[1]
    movies = episodes = 0
    for d in _plex_json("/library/sections").get("MediaContainer", {}).get("Directory") or []:
        kind = {"movie": 1, "show": 4}.get(d.get("type"))
        if not kind:
            continue
        mc = _plex_json(f"/library/sections/{d['key']}/all?type={kind}"
                        "&X-Plex-Container-Start=0&X-Plex-Container-Size=0").get("MediaContainer", {})
        n = int(mc.get("totalSize") or mc.get("size") or 0)
        if kind == 1:
            movies += n
        else:
            episodes += n
    _lib_total[:] = [time.time(), (movies, episodes)]
    return movies, episodes
