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
Plex's watch state are untouched. A mark also covers its title under another
item number, by the title's own ID (itemids.py): a replaced file, or the same
film in a second library. A lost mark only re-hides, which is the safe
direction.
"""
import sqlite3
import threading
import time

import itemids as ID
import settings as S

LEVELS = ("show", "season", "episode", "movie", "through")
MAX_MARKS = 5000             # per account

_lock = threading.Lock()
_cache = {}            # acct -> Marks
_ready = False


class SeenError(ValueError):
    pass


class Marks:
    def __init__(self, rows=(), ids=None):
        """ids: {rating key: the title's own ID}, for the ones known."""
        self.items, self.seasons, self.shows, self.through = set(), set(), set(), {}
        self.guids = {}              # (level, title ID) -> the rating key marked
        for rk, level, season, idx in rows:
            if (ids or {}).get(rk):
                self.guids[("item" if level in ("episode", "movie") else level, ids[rk])] = rk
            if level in ("episode", "movie"):
                self.items.add(rk)
            elif level == "season":
                self.seasons.add(rk)
            elif level == "show":
                self.shows.add(rk)
            elif level == "through":
                self.through[rk] = (season or 0, idx or 0)

    def _at(self, level, held, rk, guid):
        """The rating key marked at this level for an item: its own, or the
        one its title was marked under. None: not marked."""
        rk = str(rk or "")
        return rk if rk and rk in held else self.guids.get((level, guid)) if ID.lasting(guid) else None

    def show_mark(self, rk, guid=None): return self._at("show", self.shows, rk, guid)
    def season_mark(self, rk, guid=None): return self._at("season", self.seasons, rk, guid)
    def item_mark(self, rk, guid=None): return self._at("item", self.items, rk, guid)

    def through_mark(self, rk, guid=None):
        """(season, episode) seen up to in this show, or None."""
        return self.through.get(self._at("through", self.through, rk, guid))

    def how(self, m):
        """Which mark covers a Plex item: "item", "season", "show",
        "through" or None. m: a Plex metadata dict (ratingKey,
        parentRatingKey, grandparentRatingKey, parentIndex, index, type)."""
        rk, guid = m.get("ratingKey"), m.get("guid")
        if self.item_mark(rk, guid):
            return "item"
        if self.show_mark(rk, guid):
            return "show"
        episode = m.get("type") == "episode"
        if episode and self.season_mark(m.get("parentRatingKey"), m.get("parentGuid")):
            return "season"
        gp, gguid = m.get("grandparentRatingKey"), m.get("grandparentGuid")
        if self.show_mark(gp, gguid):
            return "show"
        th = self.through_mark(gp, gguid) if episode else None
        if th:
            s, i = th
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
        ids = {k: v["guid"] for k, v in ID.known({r[0] for r in rows}).items()} if rows else {}
    except sqlite3.Error:
        return Marks()             # no database: nothing marked (stricter); not cached, so it recovers
    m = Marks(rows, ids)
    with _lock:
        if len(_cache) > 200:
            _cache.clear()
        _cache[acct] = m
    return m


def covers(acct, meta):
    return marks(acct).covers(meta)


def forget_cached():
    with _lock:
        _cache.clear()


def keys():
    """Every item number marked, by anyone."""
    con = _connect()
    try:
        return {r[0] for r in con.execute("SELECT DISTINCT rating_key FROM seen_marks")}
    finally:
        con.close()


def rekey(old, new):
    """Everyone's marks on an item that was replaced, onto the copy there
    now. One made on that copy since is the newer choice: it stays."""
    con = _connect()
    try:
        con.execute("UPDATE OR IGNORE seen_marks SET rating_key = ? WHERE rating_key = ?", (str(new), str(old)))
        con.execute("DELETE FROM seen_marks WHERE rating_key = ?", (str(old),))
        con.commit()
    finally:
        con.close()
    forget_cached()


def _drop_twins(con, acct, rating_key, level, guid):
    if ID.lasting(guid):
        con.execute("DELETE FROM seen_marks WHERE account = ? AND level = ? AND rating_key != ? AND rating_key IN"
                    " (SELECT rating_key FROM item_ids WHERE guid = ?)", (acct, level, rating_key, guid))


def set_mark(acct, rating_key, level, on=True, season=None, index=None, guid=None):
    """guid: the item's title ID. The same title's mark at this level under
    another number (a replaced file, a second library) goes with an unmark,
    and gives way to a new mark: one title, one mark."""
    acct, rating_key = str(acct), str(rating_key)
    if level not in LEVELS:
        raise SeenError("unknown level")
    if not rating_key.isdigit():
        raise SeenError("bad item")
    if level == "through" and on and (season is None or index is None or int(season) < 1):
        raise SeenError("Seen through here needs a season and episode")
    ID.connect().close()             # its table, which _drop_twins reads
    con = _connect()
    try:
        if on:
            _drop_twins(con, acct, rating_key, level, guid)
            n = con.execute("SELECT COUNT(*) FROM seen_marks WHERE account = ?", (acct,)).fetchone()[0]
            if n >= MAX_MARKS:
                raise SeenError("too many Seen marks; clear some first")
            con.execute("INSERT OR REPLACE INTO seen_marks (account, rating_key, level, season, idx, created)"
                        " VALUES (?,?,?,?,?,?)", (acct, rating_key, level, season, index, time.time()))
        else:
            con.execute("DELETE FROM seen_marks WHERE account = ? AND rating_key = ? AND level = ?", (acct, rating_key, level))
            _drop_twins(con, acct, rating_key, level, guid)
        con.commit()
    finally:
        con.close()
    with _lock:
        _cache.pop(acct, None)
    return marks(acct)
