"""libaccess.py - which Plex libraries an account may see.

    LA.sections(acct)      # None = everything (the server owner), else a frozenset of section IDs
    LA.ok(acct, meta)      # a Plex metadata dict is in one of them
    LA.require(acct, meta) # 404 otherwise (so a user can't tell the item exists)

A Plex share can cover only selected libraries (allLibraries=0). Search,
library browse and clip-from-library read Plex with the owner's token, so
without this a user could reach any library. A user's libraries come from
their own server token (plex.tv shared_servers, the same token watch sync
uses; watchstate.token_for): /library/sections read with it lists only
what's shared with them. Cached 10 minutes, so a change in Plex's sharing
applies within that.

Fails closed: no token (not shared, a Plex Home user) or Plex/plex.tv
unreachable = no libraries, retried after a minute. An item whose
metadata carries no librarySectionID is treated as outside them.
"""
import json
import logging
import threading
import time
import urllib.request

import clipper as c
import limits as LM
import watchstate as WS

log = logging.getLogger("uvicorn.error")

TTL = 600
FAIL_TTL = 60
_lock = threading.Lock()
_cache = {}              # acct -> (time, ttl, frozenset of section IDs)


class NotVisible(c.ClipError):
    def __init__(self):
        super().__init__("not found", status=404)


def _fetch(acct):
    tok = WS.token_for(acct)
    if not tok:
        return None
    req = urllib.request.Request(f"{c.PLEX_URL}/library/sections",
                                 headers={"X-Plex-Token": tok, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        dirs = (json.load(r).get("MediaContainer") or {}).get("Directory") or []
    return frozenset(str(d["key"]) for d in dirs if d.get("key") is not None)


def sections(acct):
    acct = str(acct)
    if LM.is_admin(acct):
        return None
    now = time.time()
    with _lock:
        hit = _cache.get(acct)
    if hit and now - hit[0] < hit[1]:
        return hit[2]
    ttl = TTL
    try:
        got = _fetch(acct)
        if got is None:
            got, ttl = frozenset(), FAIL_TTL
    except Exception as e:
        log.warning("library access: %s's libraries unreadable (%s); showing none", acct, type(e).__name__)
        got, ttl = frozenset(), FAIL_TTL
    with _lock:
        if len(_cache) > 500:
            _cache.clear()
        _cache[acct] = (now, ttl, got)
    return got


def ok(acct, meta):
    s = sections(acct)
    if s is None:
        return True
    sid = (meta or {}).get("librarySectionID")
    return sid is not None and str(sid) in s


def require(acct, meta):
    if not ok(acct, meta):
        raise NotVisible()
    return meta


def forget(acct=None):
    with _lock:
        if acct is None:
            _cache.clear()
        else:
            _cache.pop(str(acct), None)
