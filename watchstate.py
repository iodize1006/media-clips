"""watchstate.py - other accounts' Plex watch state, without their tokens
(Plex is the source of truth for what's watched).

    if enabled():
        prefetch(acct, rating_keys)        # one call per 50 items, before a list is built
        m = meta(acct, rating_key)         # that account's view of the item: viewCount, viewOffset, ...

With the owner's token, plex.tv lists every account the server is shared
with and a server-scoped access token for each (shared_servers, as Tautulli
and Overseerr read it). Reading /library/metadata with that token returns
the item as that account sees it: their viewCount (marked watched by hand
counts, plays from before Tautulli too) and their viewOffset. Nobody types
or uploads a token; the tokens stay in this process's memory (never on
disk, never sent to the page or logged).

Always on: core, not a setting. It fails safe: plex.tv unreachable or
changed means Tautulli plays decide for that minute, then it retries.
WATCH_SYNC=0 turns it off, an undocumented escape hatch for debugging.
Managed (Plex Home) users aren't in shared_servers; they fall back to
Tautulli plays.
"""
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

import clipper as c

log = logging.getLogger("uvicorn.error")

TOKENS_TTL = 3600          # the shared-users list, re-read hourly
RETRY_TTL = 60             # ... or a minute after plex.tv failed, or for an account not on it
KEEP = ("ratingKey", "viewCount", "viewOffset", "duration", "viewedLeafCount", "leafCount", "lastViewedAt")
META_TTL = 60              # one account's item states
META_STALE = 1800          # prefetch(stale_ok): states this old used while they refresh in the background
_refreshing = set()        # (acct, rating key) a background prefetch is reading
_lock = threading.Lock()
_tokens = (0, None)        # (time, {plex user id: access token})
_meta = {}                 # (acct, rating key) -> (time, metadata dict)


def enabled():
    return os.environ.get("WATCH_SYNC", "1") != "0" and bool(c.PLEX_TOKEN)


def _machine_id():
    import auth as AU
    return AU.machine_id()


def _fetch_shared():
    """{user id: server access token} from plex.tv shared_servers (XML)."""
    url = f"https://plex.tv/api/servers/{_machine_id()}/shared_servers"
    req = urllib.request.Request(url, headers={"X-Plex-Token": c.PLEX_TOKEN, "Accept": "application/xml"})
    with urllib.request.urlopen(req, timeout=15) as r:
        root = ET.fromstring(r.read())
    out = {}
    for s in root.iter("SharedServer"):
        uid, tok = s.get("userID"), s.get("accessToken")
        if uid and tok:
            out[str(uid)] = tok
    return out


def token_for(acct):
    """The account's server-scoped token, or None (not shared, a Home user, or plex.tv unreachable).
    An account missing from the list may have been shared with since it was
    read: the list is read again for it, at most once a minute."""
    global _tokens
    now = time.time()
    with _lock:
        at, toks, ttl = _tokens if len(_tokens) == 3 else (*_tokens, TOKENS_TTL)
    if toks is None or now - at > (ttl if str(acct) in toks else RETRY_TTL):
        ttl = TOKENS_TTL
        try:
            toks = _fetch_shared()
        except Exception as e:      # plex.tv or the identity call: never fail a page over it
            log.warning("watch sync: shared users unreadable (%s); using Tautulli plays", type(e).__name__)
            toks, ttl = toks or {}, RETRY_TTL
        with _lock:
            _tokens = (now, toks, ttl)
    return toks.get(str(acct))


def _pms(path, token):
    req = urllib.request.Request(f"{c.PLEX_URL}{path}", headers={"X-Plex-Token": token, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)


def prefetch(acct, rating_keys, stale_ok=False, fetch=True):
    """Reads many items as acct sees them (50 per call), into the cache.
    stale_ok (dialogue search): states up to META_STALE old stay as they
    are for now and are read again in the background.
    fetch=False: nothing read in the foreground; the keys with no state yet
    are read in the background and returned (the search leaves them out for
    now)."""
    tok = token_for(acct)
    if not tok:
        return set()
    now = time.time()
    need, later = [], []
    with _lock:
        for k in dict.fromkeys(str(x) for x in rating_keys):
            hit = _meta.get((acct, k))
            age = now - hit[0] if hit else None
            if hit and age < META_TTL:
                continue
            if hit and stale_ok and age < META_STALE:
                if (acct, k) not in _refreshing:
                    _refreshing.add((acct, k))
                    later.append(k)
                continue
            need.append(k)
        if not fetch:
            missing = set(need)
            for k in need:
                if (acct, k) not in _refreshing:
                    _refreshing.add((acct, k))
                    later.append(k)
            need = []
    if later:
        def run():
            try:
                _read(acct, tok, later)
            finally:
                with _lock:
                    _refreshing.difference_update((acct, k) for k in later)
        threading.Thread(target=run, name="ws-refresh", daemon=True).start()
    _read(acct, tok, need)
    return set() if fetch else missing


def _read(acct, tok, need):
    for i in range(0, len(need), 50):
        chunk = need[i:i + 50]
        try:
            rows = _pms("/library/metadata/" + ",".join(chunk), tok).get("MediaContainer", {}).get("Metadata") or []
        except Exception as e:
            # Remember the miss too, so a list doesn't retry item by item.
            log.warning("watch sync: metadata for %s unreadable (%s)", acct, type(e).__name__)
            rows = []
        now = time.time()
        with _lock:
            if len(_meta) > 20000:
                _meta.clear()
            # Only the watch fields: full metadata (media, streams) would be KBs each.
            got = {str(m.get("ratingKey")): {k: m[k] for k in KEEP if k in m} for m in rows}
            for k in chunk:
                # An item the account can't see (a library not shared with
                # them) comes back missing: remember that as "no state".
                _meta[(acct, k)] = (now, got.get(k))


def meta(acct, rating_key):
    """The item as acct sees it (dict with viewCount / viewOffset / viewedLeafCount), or None."""
    key = (acct, str(rating_key))
    with _lock:
        hit = _meta.get(key)
        refreshing = key in _refreshing
    age = time.time() - hit[0] if hit else None
    if hit and (age < META_TTL or (refreshing and age < META_STALE)):
        return hit[1]                   # (stale: a prefetch(stale_ok) is reading it again)
    prefetch(acct, [rating_key])
    with _lock:
        hit = _meta.get(key)
    return hit[1] if hit else None


def forget(acct=None):
    """Drop cached states (not called yet; for a sign-in or a manual refresh)."""
    with _lock:
        for k in [k for k in _meta if acct is None or k[0] == acct]:
            _meta.pop(k, None)
