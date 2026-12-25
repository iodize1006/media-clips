"""seen.py - Seen marks: an account's own "watched elsewhere / spoilers
don't matter" marks.

    set_mark(acct, "500", "show")                       # the whole show, episodes added later too
    set_mark(acct, "5013", "season")
    set_mark(acct, "506", "episode")                    # or "movie"
    set_mark(acct, "500", "through", season=3, index=6) # S3E06 and every earlier episode
    set_mark(acct, "506", "episode", on=False)          # unmark
    covers(acct, plex_meta)                             # True when any mark covers the item

Seen counts as watched in the spoiler rules (web/library.py's _watch).
Stored in Media Clips' own database (/config/media-clips.db, table
seen_marks), per account; never written to Plex, so Continue Watching and
Plex's watch state are untouched. A lost mark (an item re-matched in Plex
gets a new rating key) only re-hides, which is the safe direction.
"""
import sqlite3
import threading
import time

import settings as S

LEVELS = ("show", "season", "episode", "movie", "through")
MAX_MARKS = 5000             # per account

_lock = threading.Lock()
_cache = {}            # acct -> Marks
_ready = False


class SeenError(ValueError):
    pass


class Marks:
    def __init__(self, rows=()):
        self.items, self.seasons, self.shows, self.through = set(), set(), set(), {}
        for rk, level, season, idx in rows:
            if level in ("episode", "movie"):
                self.items.add(rk)
            elif level == "season":
                self.seasons.add(rk)
            elif level == "show":
                self.shows.add(rk)
            elif level == "through":
                self.through[rk] = (season or 0, idx or 0)

    def how(self, m):
        """Which mark covers a Plex item: "item", "season", "show",
        "through" or None. m: a Plex metadata dict (ratingKey,
        parentRatingKey, grandparentRatingKey, parentIndex, index, type)."""
        rk = str(m.get("ratingKey") or "")
        if rk in self.items:
            return "item"
        if rk in self.shows:
            return "show"
        episode = m.get("type") == "episode"
        if episode and str(m.get("parentRatingKey") or "") in self.seasons:
            return "season"
        gp = str(m.get("grandparentRatingKey") or "")
        if gp and gp in self.shows:
            return "show"
        if episode and gp in self.through:
            s, i = self.through[gp]
            si = (int(m.get("parentIndex") or 0), int(m.get("index") or 0))
            if si[0] > 0 and si <= (s, i):
                return "through"
        return None

    def covers(self, m):
        return self.how(m) is not None

    def view(self, show_key=None):
        """For the page: what's marked, optionally only for one show."""
        return {"shows": sorted(self.shows), "seasons": sorted(self.seasons), "items": sorted(self.items),
                "through": {k: {"season": v[0], "index": v[1]} for k, v in self.through.items()
                            if show_key is None or k == str(show_key)}}


def _connect():
    global _ready
    con = sqlite3.connect(S.DB_PATH, timeout=5)
    if not _ready:
        con.execute("""CREATE TABLE IF NOT EXISTS seen_marks (
            account    TEXT NOT NULL,
            rating_key TEXT NOT NULL,
            level      TEXT NOT NULL,
            season     INTEGER,
            idx        INTEGER,
            created    REAL NOT NULL,
            PRIMARY KEY (account, rating_key, level))""")
        con.commit()
        _ready = True
    return con


def marks(acct):
    acct = str(acct)
    with _lock:
        hit = _cache.get(acct)
    if hit is not None:
        return hit
    try:
        con = _connect()
        try:
            rows = con.execute("SELECT rating_key, level, season, idx FROM seen_marks WHERE account = ?",
                               (acct,)).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return Marks()             # no database: nothing marked (stricter); not cached, so it recovers
    m = Marks(rows)
    with _lock:
        if len(_cache) > 200:
            _cache.clear()
        _cache[acct] = m
    return m


def covers(acct, meta):
    return marks(acct).covers(meta)


def set_mark(acct, rating_key, level, on=True, season=None, index=None):
    acct, rating_key = str(acct), str(rating_key)
    if level not in LEVELS:
        raise SeenError("unknown level")
    if not rating_key.isdigit():
        raise SeenError("bad item")
    if level == "through" and on and (season is None or index is None or int(season) < 1):
        raise SeenError("Seen through here needs a season and episode")
    con = _connect()
    try:
        if on:
            n = con.execute("SELECT COUNT(*) FROM seen_marks WHERE account = ?", (acct,)).fetchone()[0]
            if n >= MAX_MARKS:
                raise SeenError("too many Seen marks; clear some first")
            con.execute("INSERT OR REPLACE INTO seen_marks (account, rating_key, level, season, idx, created)"
                        " VALUES (?,?,?,?,?,?)", (acct, rating_key, level, season, index, time.time()))
        else:
            con.execute("DELETE FROM seen_marks WHERE account = ? AND rating_key = ? AND level = ?",
                        (acct, rating_key, level))
        con.commit()
    finally:
        con.close()
    with _lock:
        _cache.pop(acct, None)
    return marks(acct)
