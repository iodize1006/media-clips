"""speeds.py - export speeds learnt from this server's own exports.

The Clip screen's "about a minute to export" word comes from a speed (clip
seconds per second of waiting). The page has a fixed table (measured on
one server with Quick Sync); once this server has finished enough
exports of a kind on an encoder, the page uses those instead, so a slow CPU
or a slower GPU encoder gets an honest word.

    import speeds as V
    V.record(plan, seconds)        # after a finished export
    V.learnt("h264_qsv")           # {"sdr": 8.1, ...} for the classes with enough exports

Kept in /config/media-clips.db (table export_speeds). Nothing leaves this
server.

Only exports of MIN_SECONDS or more are counted: every export has a fixed
start (opening the file, fonts, the audio measure, the encoder starting),
which would make short clips look slow; the word only matters for long
clips anyway (anything under ~45 s of waiting reads "under a minute").
"""
import logging
import sqlite3
import statistics
import time

import settings as S

log = logging.getLogger("uvicorn.error")

MIN_SECONDS = 20     # clips shorter than this aren't counted (start-up cost)
KEEP = 5             # the median of the last KEEP exports per encoder and class
NEED = 3             # fewer than this: the page keeps its table
CLASSES = ("sdr", "hdr", "image", "hdr4k")


def klass(hdr, image_sub, height):
    """The page's classes, in its order (tracks.js estimate): 4K HDR, image
    subtitles burned in, HDR, else SDR."""
    if hdr and height >= 2160:
        return "hdr4k"
    if image_sub:
        return "image"
    return "hdr" if hdr else "sdr"


def _connect():
    con = sqlite3.connect(S.DB_PATH, timeout=5)
    con.execute("CREATE TABLE IF NOT EXISTS export_speeds (encoder TEXT NOT NULL, class TEXT NOT NULL,"
                " speed REAL NOT NULL, at REAL NOT NULL)")
    return con


def record(p, seconds):
    """A finished export of plan p that took `seconds` from leaving the queue
    to its file being in place. GIFs and short clips aren't counted."""
    length = p.end - p.start
    if p.fmt != "mp4" or length < MIN_SECONDS or seconds <= 0:
        return
    k = klass(bool(p.item.hdr), bool(p.sub is not None and p.image_sub), p.height)
    try:
        with _connect() as con:
            con.execute("INSERT INTO export_speeds VALUES (?, ?, ?, ?)", (p.encoder, k, length / seconds, time.time()))
            con.execute("DELETE FROM export_speeds WHERE encoder = ? AND class = ? AND rowid NOT IN"
                        " (SELECT rowid FROM export_speeds WHERE encoder = ? AND class = ? ORDER BY at DESC LIMIT ?)",
                        (p.encoder, k, p.encoder, k, KEEP))
    except sqlite3.Error as e:
        log.warning("export speeds: couldn't record: %s", e)


def learnt(encoder):
    """{class: speed} for the classes with at least NEED recent exports on
    this encoder (median of the last KEEP). {} when none, or no database."""
    try:
        with _connect() as con:
            rows = con.execute("SELECT class, speed FROM export_speeds WHERE encoder = ? ORDER BY at DESC",
                               (encoder,)).fetchall()
    except sqlite3.Error:
        return {}
    by = {}
    for k, v in rows:
        by.setdefault(k, []).append(v)
    return {k: round(statistics.median(v[:KEEP]), 2) for k, v in by.items() if len(v) >= NEED and k in CLASSES}
