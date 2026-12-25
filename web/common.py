"""Constants, the log, and small helpers every part of the web app uses."""
import logging
import logging.handlers
import os
import re
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import clipper as c
import settings as S
import telemetry as T

ITEM_TTL_SECONDS = 1800        # how long an opened Clip screen's item stays cached
JOB_TTL_SECONDS = 24 * 3600    # vault jobs and errors are forgotten after a day
RECORDS_DIR = os.path.join(c.SHARE, ".records")   # one JSON per finished clip
HISTORY_PAGE = 25
RENDER_NODE = c.RENDER_NODE      # RENDER_NODE in .env picks another GPU
CLIP_TYPES = ("movie", "episode")
STATIC_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static")   # web/ -> the app folder

log = logging.getLogger("uvicorn.error")   # lands in `docker compose logs`


class _QuietQueries(logging.Filter):
    """uvicorn's access log would print every account's search text
    (GET /api/search?q=...). Blanked there; the search log line names the
    query for the server owner only."""
    _RE = re.compile(r"([?&](?:q|search)=)[^&\s]*")

    def filter(self, record):
        try:
            if isinstance(record.args, tuple) and len(record.args) >= 3 and isinstance(record.args[2], str):
                args = list(record.args)
                args[2] = self._RE.sub(r"\1…", args[2])
                record.args = tuple(args)
        except Exception:
            pass
        return True


logging.getLogger("uvicorn.access").addFilter(_QuietQueries())


def _file_log():
    """The app's log kept on disk too, as the container's own log goes with a
    rebuild: /config/logs/media-clips.log, 5 MB, three older ones kept
    (~100,000 lines). The access log isn't written there. Off with
    LOG_FILE=0."""
    if os.environ.get("LOG_FILE", "1") == "0":
        return
    try:
        folder = os.path.join(S.CONFIG_DIR, "logs")
        os.makedirs(folder, exist_ok=True)
        h = logging.handlers.RotatingFileHandler(os.path.join(folder, "media-clips.log"), maxBytes=5_000_000, backupCount=3,
                                                 encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S"))
        log.addHandler(h)
    except OSError as e:
        log.warning("log file: not kept (%s)", e)


_file_log()


def ttl_seconds():
    return S.get("temp_clip_expiry_hours") * 3600


def sweep_seconds():
    """Sweep 4x per expiry window, between 1 and 30 minutes."""
    return max(60, min(1800, int(ttl_seconds() / 4)))


_PLAIN_VALUE = re.compile(r"-?\d+(?:\.\d+)?|true|false|on|off|[0-9a-f]{6,64}|[0-9a-f-]{36}", re.I)


def _report_query(qs):
    """A failed request's query string for its error report. Values that
    are numbers, flags or IDs stay; any other value (search words, a clip's
    file name, attribution text, notes) is replaced by its length: the
    report and Copy for bug report must not carry what a user typed."""
    if not qs:
        return None
    parts = []
    for kv in str(qs).split("&"):
        k, eq, v = kv.partition("=")
        raw = urllib.parse.unquote_plus(v)
        parts.append(kv if not eq or not raw or _PLAIN_VALUE.fullmatch(raw) else f"{k}=<{len(raw)} chars>")
    return scrub("&".join(parts))[:300]


def _report_server(request, message, extra=None, where=""):
    user = getattr(request.state, "user", None)
    detail = {"request": f"{request.method} {request.url.path}",
              "query": _report_query(request.url.query), **(extra or {})}
    T.error("server", message, account=user and user["id"], detail=detail,
            user_agent=request.headers.get("user-agent"),
            where=where or re.sub(r"\d+", "#", request.url.path))


# A path, spaces and all (titles have them): from a known root to the end of
# a file name with an extension, or of the line. The roots are this
# install's own (the media folders known so far, the clips, share, config
# and temp folders) plus the usual top-level folders, so a library under
# /media, /srv or /volume1 goes too.
def _path_roots(media=()):
    tops = {"data", "share", "clips", "config", "tmp", "app", "tank", "home", "mnt", "media",
            "srv", "volume1", "volume2", "storage", "opt", "var", "root", "Users"}
    for p in (*media, c.CLIPS, c.SHARE, S.CONFIG_DIR, tempfile.gettempdir()):
        first = str(p or "").strip("/").split("/", 1)[0]
        if first:
            tops.add(first)
    return "|".join(sorted((re.escape(t) for t in tops), key=len, reverse=True))


_path_re = {}       # the media folders it was built for -> pattern


def _known_media_roots():
    """The allowlist as known now, without asking the media server."""
    return c.MEDIA_ROOTS or c._lib_roots["roots"] or ()


def scrub(msg):
    """An error without file paths, and without ffmpeg's log lines (which
    are full of paths and stream details), for anyone but the owner."""
    if not msg:
        return msg
    msg = msg.split("\n", 1)[0]
    media = _known_media_roots()
    rx = _path_re.get(media)
    if rx is None:
        _path_re.clear()
        rx = _path_re[media] = re.compile(r"/(?:" + _path_roots(media) + r")/.*?(?:\.[A-Za-z0-9]{2,4}\b|$)")
    return rx.sub("…", msg)


# ---------- shared formatting ----------

def _episode_label(d):
    """'S01E005 · Episode title' for episodes, the year for movies."""
    if d.get("media_type") == "episode":
        s, e = int(d.get("parent_media_index") or 0), int(d.get("media_index") or 0)
        return f"S{s:02d}E{e:03d} · {d.get('title') or ''}"
    return str(d.get("year") or "")


def _show_title(d):
    return d.get("grandparent_title") if d.get("media_type") == "episode" else d.get("title")


def _poster_key(d):
    """Show poster for episodes, the movie's own poster for movies."""
    if d.get("media_type") == "episode":
        return d.get("grandparent_rating_key") or d.get("rating_key")
    return d.get("rating_key")
SERVER_NAME = os.environ.get("MEDIA_SERVER_NAME", "Plex")   # the connected server's name in UI text


def _ms(t0):
    return round((time.perf_counter() - t0) * 1000)
