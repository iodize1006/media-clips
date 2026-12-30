"""reports.py - Report wrong dialogue, stored in the index database.

    add(con, rating_key=..., path=..., stream_id=..., reason="wrong_film", account=...)
    rows(con, state="open")                 # for /admin's Reports card
    resolve(con, report_id, "skip")         # skip | reread | dismiss

Someone in Dialogue mode taps ⓘ → Report wrong dialogue: the lines are
from another film (a wrong Bazarr .srt), out of sync, in the wrong
language, or garbled (bad OCR). /admin lists open reports with
these actions:

    skip     the rules never use that track for that file again
             (track_skips); the file is re-done from stored tracks
    reread   stored tracks for the file are dropped and it's read again
             (a fixed sidecar or a re-muxed file)
    dismiss  nothing changes

The index can be rebuilt from the media, but a skip can't, so skips also
survive a re-index (keyed by path + track, not by the index rows).
"""
import os
import time

REASONS = {
    "wrong_film": "Lines are from something else",
    "out_of_sync": "Out of sync",
    "wrong_language": "Wrong language",
    "garbled": "Garbled or misspelled",
    "other": "Something else",
    # The commentary rules (ingest.find_commentary) got a track wrong, and a
    # request for subtitles on an item with none it can use.
    "is_commentary": "This is commentary",
    "not_commentary": "This isn't commentary",
    "missing_subs": "Subtitles requested",
    # No preview thumbnails for the item (Find's frames view).
    "missing_frames": "Frames requested",
}
ACTIONS = {"skip": "skipped", "reread": "reread", "dismiss": "dismissed",
           "mark_dialogue": "marked", "mark_commentary": "marked"}
MARKS = {"mark_dialogue": "dialogue", "mark_commentary": "commentary"}
MAX_OPEN_PER_ACCOUNT = 30


class ReportError(ValueError):
    pass


def add(con, rating_key, reason, account, path=None, stream_id=None, language=None, title=None,
        note=None, at_ms=None):
    """A new open report, or the same person's open report on the same
    track updated (a second tap doesn't make a second row). Returns its id."""
    if reason not in REASONS:
        raise ReportError("pick a reason")
    note = (note or "").strip()[:500] or None
    now = time.time()
    # A frames request is its own row: it doesn't replace (or get replaced
    # by) the same person's report about the item's dialogue.
    row = con.execute("SELECT id FROM reports WHERE state = 'open' AND rating_key = ? AND"
                      " IFNULL(stream_id, '') = IFNULL(?, '') AND account = ?"
                      " AND (reason = 'missing_frames') = ?",
                      (str(rating_key), stream_id, account, int(reason == "missing_frames"))).fetchone()
    if row:
        con.execute("UPDATE reports SET reason = ?, note = ?, at_ms = ?, created_at = ? WHERE id = ?",
                    (reason, note, at_ms, now, row[0]))
        return row[0]
    n = con.execute("SELECT COUNT(*) FROM reports WHERE state = 'open' AND account = ?", (account,)).fetchone()[0]
    if n >= MAX_OPEN_PER_ACCOUNT:
        raise ReportError("too many open reports; thanks, they'll be looked at")
    cur = con.execute(
        "INSERT INTO reports (rating_key, path, stream_id, language, title, reason, note, account, at_ms,"
        " created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (str(rating_key), path, stream_id, language, title, reason, note, account, at_ms, now))
    return cur.lastrowid


def rows(con, state="open", limit=100, report_id=None):
    """Reports, newest first. state: open | done (anything resolved) | all."""
    where = {"open": "state = 'open'", "done": "state != 'open'"}.get(state, "1")
    args = [limit]
    if report_id is not None:
        where, args = "id = ?", [report_id, 1]
    out = []
    for r in con.execute(
            "SELECT id, rating_key, path, stream_id, language, title, reason, note, account, at_ms, created_at,"
            f" state, resolved_at FROM reports WHERE {where} ORDER BY created_at DESC LIMIT ?", args):
        d = dict(zip(("id", "rating_key", "path", "stream_id", "language", "title", "reason", "note",
                      "account", "at_ms", "created_at", "state", "resolved_at"), r))
        d["reason_label"] = REASONS.get(d["reason"], d["reason"])
        # Only while it still applies: the file unchanged since.
        mt = _mtime(d["path"]) if d["path"] else -1
        d["skipped"] = bool(d["path"] and d["stream_id"] and con.execute(
            "SELECT 1 FROM track_skips WHERE path = ? AND stream_id = ? AND (mtime_ns IS NULL OR mtime_ns = ?)",
            (d["path"], d["stream_id"], mt)).fetchone())
        m = d["path"] and d["stream_id"] and con.execute(
            "SELECT role FROM track_roles WHERE path = ? AND stream_id = ? AND (mtime_ns IS NULL OR mtime_ns = ?)",
            (d["path"], d["stream_id"], mt)).fetchone()
        d["marked"] = m[0] if m else None
        out.append(d)
    return out


def count_open(con):
    return con.execute("SELECT COUNT(*) FROM reports WHERE state = 'open'").fetchone()[0]


def _mtime(path):
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return -1


def get(con, report_id):
    r = rows(con, report_id=report_id)
    return r[0] if r else None


def resolve(con, report_id, action):
    """Apply an action; returns the report as it was (the caller re-reads
    the file for skip and reread). Other open reports on the same track
    are resolved with it."""
    if action not in ACTIONS:
        raise ReportError("unknown action")
    rep = get(con, report_id)
    if rep is None:
        raise ReportError("no such report")
    if rep["reason"] == "missing_frames" and action != "dismiss":
        raise ReportError("a frames request can only be dismissed (the media server makes thumbnails)")
    now = time.time()
    try:
        mtime = os.stat(rep["path"]).st_mtime_ns if rep["path"] else None   # the file this applies to
    except OSError:
        mtime = None
    if action == "skip":
        if not (rep["path"] and rep["stream_id"]):
            raise ReportError("this report doesn't name a track, so there's nothing to skip")
        con.execute("INSERT OR REPLACE INTO track_skips (path, stream_id, reason, created_at, mtime_ns) VALUES (?,?,?,?,?)",
                    (rep["path"], rep["stream_id"], rep["reason"], now, mtime))
    elif action in MARKS:
        if not (rep["path"] and rep["stream_id"]):
            raise ReportError("this report doesn't name a track, so there's nothing to mark")
        con.execute("INSERT OR REPLACE INTO track_roles (path, stream_id, role, created_at, mtime_ns) VALUES (?,?,?,?,?)",
                    (rep["path"], rep["stream_id"], MARKS[action], now, mtime))
    con.execute("UPDATE reports SET state = ?, resolved_at = ? WHERE state = 'open' AND (id = ? OR"
                " (rating_key = ? AND IFNULL(stream_id, '') = IFNULL(?, '')"
                " AND (reason = 'missing_frames') = ?))",      # frames requests and dialogue reports close apart
                (ACTIONS[action], now, report_id, rep["rating_key"], rep["stream_id"],
                 int(rep["reason"] == "missing_frames")))
    return rep


def open_keys(con):
    """Item numbers with an open report."""
    return {r[0] for r in con.execute("SELECT DISTINCT rating_key FROM reports WHERE state = 'open'")}


def rekey(con, old, new, path):
    """Open reports on an item whose file was replaced, onto the copy there
    now. The track they named was the old file's, so it's dropped: Skip and
    Mark aren't offered, Read again reads the new file."""
    con.execute("UPDATE reports SET rating_key = ?, path = ?, stream_id = NULL WHERE state = 'open' AND rating_key = ?",
                (str(new), path, str(old)))


def unskip(con, path, stream_id):
    """Use a skipped track again."""
    return con.execute("DELETE FROM track_skips WHERE path = ? AND stream_id = ?", (path, stream_id)).rowcount


def unmark(con, path, stream_id):
    """Let the rules decide about a track again."""
    return con.execute("DELETE FROM track_roles WHERE path = ? AND stream_id = ?", (path, stream_id)).rowcount


def requested(con, rating_key, account, reason="missing_subs"):
    """This account has an open subtitles (or frames) request for the item."""
    return bool(con.execute("SELECT 1 FROM reports WHERE state = 'open' AND reason = ? AND rating_key = ?"
                            " AND account = ?", (reason, str(rating_key), account)).fetchone())


def marks(con, limit=500):
    """Every skip and mark, newest first, for /admin's list (each can be
    undone): {kind: skip | role, path, stream_id, what, created_at, mtime_ns}.
    what: the report's reason for a skip, the role for a mark."""
    out = [dict(zip(("path", "stream_id", "what", "created_at", "mtime_ns"), r), kind="skip") for r in con.execute(
        "SELECT path, stream_id, reason, created_at, mtime_ns FROM track_skips")]
    out += [dict(zip(("path", "stream_id", "what", "created_at", "mtime_ns"), r), kind="role") for r in con.execute(
        "SELECT path, stream_id, role, created_at, mtime_ns FROM track_roles")]
    out.sort(key=lambda r: -(r["created_at"] or 0))
    return out[:limit]
