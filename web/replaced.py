"""What's kept by item number, once a file is replaced: past plays, Seen
marks and open reports, pointed at the copy the library has now.

An upgraded file can come back as a new item with a new number, and the
tracker's plays keep the old one. A title's own ID (guid) stays, so each such
play is pointed at the copy there now: its poster, and what it opens.

    current(acct, rows)      # {old rating key: Plex metadata of the copy}, for plays whose item is gone
"""
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import clipper as c
import libaccess as LA
import index_db as IX
import itemids as ID
import reports as RP
import seen as SN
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


# ---------- Seen marks and reports ----------

FOLLOW_EVERY = 6 * 3600
_no_copy = {}              # title ID -> when it was last looked for and not there
_follow_lock = threading.Lock()


def _there(keys):
    """{rating key: metadata} of the items the server has, asked now.
    Raises when it can't say (an outage never reads as "gone")."""
    out, keys = {}, sorted(keys)
    for i in range(0, len(keys), 50):
        try:
            rows = PX._md_list("/library/metadata/" + ",".join(keys[i:i + 50]))
        except c.ClipError as e:
            if e.status != 404 or not MS.is_up():
                raise
            rows = []                        # it has none of them
        out.update({str(m["ratingKey"]): m for m in rows})
    return out


def _path(m):
    try:
        return os.path.realpath(m["Media"][0]["Part"][0]["file"])
    except (KeyError, IndexError, TypeError):
        return None


def follow(only=None):
    """Notes the title's own ID for every item with a Seen mark or an open
    report, and moves those on an item that's gone to the copy there now.
    only: just these item numbers. Returns how many items were moved."""
    with _follow_lock:
        con = IX.open_index()
        try:
            marked, reported = SN.keys(), RP.open_keys(con)
            keys = (marked | reported) & {str(k) for k in only} if only is not None else marked | reported
            if not keys:
                return 0
            have = _there(keys)
            live = {k: m for k, m in have.items() if not PX._file_gone(m)}
            new_ids = set(live) - set(ID.known(live))
            ID.remember([live[k] for k in live])
            if new_ids & marked:
                SN.forget_cached()
            n = 0
            for old, it in ID.known(keys - set(live)).items():
                if time.time() - _no_copy.get(it["guid"], 0) < NONE_TTL:
                    continue
                # The item is still listed, its file not there (an upgrade under
                # way, perhaps): only a copy in its own library takes its place.
                now = [m for m in MS.copies(it["guid"], it["kind"]) if str(m["ratingKey"]) != old and not PX._file_gone(m)
                       and (old not in have or str(m.get("librarySectionID")) == it["section"])]
                if not now:
                    if len(_no_copy) > CAP:
                        _no_copy.clear()
                    _no_copy[it["guid"]] = time.time()
                    continue
                now.sort(key=lambda m: str(m.get("librarySectionID")) != it["section"])      # its own library first
                m = now[0]
                new = str(m["ratingKey"])
                ID.remember([m])
                if old in marked:
                    SN.rekey(old, new)
                if old in reported:
                    RP.rekey(con, old, new, _path(m))
                ID.moved(old, new)
                n += 1
            if n:
                CM.log.info("replaced files: marks and reports on %d item(s) moved to the copy there now", n)
            return n
        finally:
            con.close()


def follow_quietly(only=None):
    """follow(), for a page about to list them: a media server that doesn't
    answer leaves everything where it is."""
    try:
        return follow(only)
    except Exception as e:
        CM.log.warning("replaced files: marks and reports not checked: %s", e)
        return 0


def follower():
    time.sleep(60)
    while True:
        follow_quietly()
        time.sleep(FOLLOW_EVERY)
