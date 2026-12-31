"""itemids.py - a title's lasting ID beside the media server's item number.

A replaced or upgraded file can come back as a new item with a new number,
and what's stored by number (Seen marks, open reports) would be left on the
old one. The title's own ID (guid) stays, so it's kept here while the item is
still there, and web/replaced.py moves what's stored once it isn't.

    remember([plex_meta, ...])
    known(["506"])             # {"506": {"guid": ..., "kind": "episode", "section": "2"}}
    moved("506", "912")        # what was on 506 is on 912 now
    moves(["912"])             # {"912": when}

Stored in Media Clips' own database (/config/media-clips.db).
"""
import sqlite3
import time

import settings as S

# IDs made from a file or an item number, not from the title.
NOT_LASTING = ("local://", "com.plexapp.agents.none://", "com.plexapp.agents.localmedia://", "tv.plex.agents.none://")
_ready = None


def lasting(guid):
    """The ID, or None when it says nothing about the title."""
    g = str(guid or "")
    return g if "://" in g and not g.startswith(NOT_LASTING) else None


def connect():
    global _ready
    con = sqlite3.connect(S.DB_PATH, timeout=5)
    if _ready != S.DB_PATH:
        con.execute("CREATE TABLE IF NOT EXISTS item_ids (rating_key TEXT PRIMARY KEY, guid TEXT NOT NULL, kind TEXT, section TEXT)")
        con.execute("CREATE TABLE IF NOT EXISTS item_moves (rating_key TEXT PRIMARY KEY, moved_at REAL NOT NULL)")
        con.commit()
        _ready = S.DB_PATH
    return con


def remember(metas):
    rows = [(str(m["ratingKey"]), lasting(m.get("guid")), m.get("type"), str(m.get("librarySectionID") or ""))
            for m in metas if m and m.get("ratingKey") and lasting(m.get("guid"))]
    if not rows:
        return
    con = connect()
    try:
        con.executemany("INSERT OR REPLACE INTO item_ids (rating_key, guid, kind, section) VALUES (?,?,?,?)", rows)
        con.commit()
    finally:
        con.close()


def _in(con, sql, keys):
    keys = [str(k) for k in keys]
    for i in range(0, len(keys), 500):
        part = keys[i:i + 500]
        yield from con.execute(sql.format(",".join("?" * len(part))), part)


def known(keys):
    con = connect()
    try:
        return {k: {"guid": g, "kind": t, "section": s}
                for k, g, t, s in _in(con, "SELECT rating_key, guid, kind, section FROM item_ids WHERE rating_key IN ({})", keys)}
    finally:
        con.close()


def moved(old, new):
    con = connect()
    try:
        con.execute("INSERT OR REPLACE INTO item_moves (rating_key, moved_at) VALUES (?,?)", (str(new), time.time()))
        con.execute("DELETE FROM item_ids WHERE rating_key = ?", (str(old),))
        con.commit()
    finally:
        con.close()


def moves(keys):
    con = connect()
    try:
        return dict(_in(con, "SELECT rating_key, moved_at FROM item_moves WHERE rating_key IN ({})", keys))
    finally:
        con.close()
