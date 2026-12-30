"""The media-server layer: everything the app asks a media server, or the
tracker beside it, goes through here. No other file calls Plex, plex.tv or
Tautulli (tests/test_servers_only.py).

    import servers as MS
    MS.item(id)          # an item's details: title, files, versions, tracks
    MS.sessions()        # what's playing now
    MS.plays(...)        # play history

The shapes returned are the ones the app has always used (Tautulli's names
for items and sessions, Plex's for library listings); another server's
adapter fills in the same ones. Plex and plex.tv: plex.py. Tautulli:
tautulli.py. Addresses and keys: config.py.
"""
from servers import config as CFG
from servers import plex, tautulli


def configured():
    """The media server's address and token are both set."""
    return bool(CFG.PLEX_URL and CFG.PLEX_TOKEN)


# ---------- items ----------

def item(item_id):
    """An item's details, {} when the media server doesn't have it."""
    return tautulli.call("get_metadata", rating_key=item_id)


def poster(item_id, width, height, fallback="poster"):
    """(bytes, content type). Raises OSError."""
    return tautulli.poster(item_id, width, height, fallback)


def preview_thumb(part_id, ms):
    return plex.preview_thumb(part_id, ms)


def subtitle_file(stream_id, timeout=20):
    return plex.subtitle_file(stream_id, timeout)


# ---------- the library ----------

def query(path, timeout=10):
    """A library listing or search, as the owner. Raises ClipError."""
    return plex.query(path, timeout)


def query_as(path, token):
    """The same as one account sees it. Raises OSError or ValueError."""
    return plex.get(path, token)


def library_list(token=plex.OWNER, timeout=15):
    """The libraries the owner has, or the ones shared with a token's account."""
    return plex.libraries(token, timeout)


# ---------- now playing ----------

def sessions():
    """Every session playing or paused now, any account."""
    return tautulli.call("get_activity").get("sessions") or []


def session_count():
    """How many there are, any media."""
    d = tautulli.call("get_activity")
    return int(d.get("stream_count") or len(d.get("sessions") or []))


# ---------- accounts ----------

def users():
    """Everyone the tracker knows, as rows with user_id and is_active."""
    d = tautulli.call("get_users")
    return d if isinstance(d, list) else (d or {}).get("data") or []


def shared_with(machine):
    """{account ID: its access token}: who the server is shared with now."""
    return plex.shared_with(machine)


# ---------- is it there ----------

def is_up():
    """The media server is connected (to the tracker, which reads it)."""
    return bool((tautulli.call("server_status") or {}).get("connected"))


def machine_id():
    return plex.machine_id()


# ---------- play history ----------

def plays(**params):
    """{"data": rows, "recordsFiltered": total}, by the tracker's own filters."""
    return tautulli.call("get_history", **params)


def play_tracks(row_id):
    """How a past play went: its version, audio and subtitle tracks."""
    return tautulli.call("get_stream_data", row_id=row_id)


def tracker_version():
    return tautulli.call("get_tautulli_info").get("tautulli_version", "?")
