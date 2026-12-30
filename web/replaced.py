"""A past play whose file was replaced: the copy the library has now.

An upgraded file can come back as a new item with a new number, and the
tracker's plays keep the old one. A title's own ID (guid) stays, so each such
play is pointed at the copy there now: its poster, and what it opens.

    current(acct, rows)      # {old rating key: Plex metadata of the copy}, for plays whose item is gone
"""
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import clipper as c
import libaccess as LA
import servers as MS
import watchstate as WS
from web import common as CM
from web import plex as PX

FOUND_TTL = 600
NONE_TTL = 300             # none yet: a replacement may still be on its way in
OFF_S = 60                 # after a failure: no looking for a minute, History doesn't wait on a slow server
PAGE_S = 5                 # a page's time for looking; what's left is looked for on the next load
CAP = 5000
_found = {}                # old rating key -> (time, [metadata])
_off_until = [0.0]
_lock = threading.Lock()


def _known(key):
    with _lock:
        hit = _found.get(key)
    return hit[1] if hit and time.time() - hit[0] < (FOUND_TTL if hit[1] else NONE_TTL) else None


def _look(row, until, ask):
    """The copies ask() finds, or None when it couldn't be asked."""
    if time.time() > until or time.time() < _off_until[0]:
        return None
    try:
        got = ask(row)
    except (c.ClipError, OSError, ValueError) as e:
        if getattr(e, "status", None) != 404:       # (a show removed meanwhile is just no copy)
            CM.log.warning("history: looking for a replaced title: %s", e)
            _off_until[0] = time.time() + OFF_S
            return None
        got = []
    return [m for m in got if m.get("type") == row["media_type"] and str(m.get("ratingKey")) != str(row["rating_key"])]


def _can_open(acct, m):
    """In a library shared with the account, not hidden from it by a
    restriction (its own access has to find it), and the file is there."""
    if not LA.ok(acct, m) or PX._file_gone(m):
        return False
    return acct == str(c.OWNER_PLEX_ID) or bool(WS.enabled() and WS.meta(acct, m["ratingKey"]))


def current(acct, rows, now=False):
    """now: one row being opened, looked for even just after a failure."""
    todo = {str(r["rating_key"]): r for r in rows if r.get("rating_key")}
    got = {k: v for k, v in ((k, _known(k)) for k in todo) if v is not None}
    need = [k for k in todo if k not in got]
    if need:
        if now:
            _off_until[0] = 0.0
        until = time.time() + PAGE_S
        by_id = lambda r: MS.copies(str(r.get("guid") or ""), r["media_type"])
        with ThreadPoolExecutor(max_workers=min(6, len(need))) as ex:
            new = dict(zip(need, ex.map(lambda k: _look(todo[k], until, by_id), need)))
        shows = {}                                  # one after another: a show is read once for all its plays
        for k in need:
            if new[k] == []:
                new[k] = _look(todo[k], until, lambda r: MS.copies_by_name(r, shows))
        with _lock:
            if len(_found) > CAP:
                _found.clear()
            _found.update({k: (time.time(), v) for k, v in new.items() if v is not None})
        got.update({k: v for k, v in new.items() if v})
    out = {}
    for k, ms in got.items():
        m = next((m for m in ms if _can_open(acct, m)), None)
        if m:
            out[k] = m
    return out
