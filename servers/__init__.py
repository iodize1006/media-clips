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

def item(item_id, show_year=True):
    """An item's details, {} when the media server doesn't have it.
    show_year=False leaves out grandparent_year (one question fewer)."""
    return plex.item(item_id, show_year)


def poster(item_id, width, height):
    """(bytes, content type). Raises HTTPError (none) or OSError (no answer)."""
    return plex.poster(item_id, width, height)


def thumb_spacing(part_id):
    """Seconds between a file's preview thumbnails; None when it has none.
    Raises OSError when the server doesn't answer."""
    return plex.thumb_spacing(part_id)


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

def sessions(owner_id):
    """Every session playing or paused now, any account. owner_id: the
    owner's account ID, given back as the user_id of their own sessions."""
    return plex.sessions(owner_id)


def session_tracks(session, details):
    """The version and tracks a session is playing (details: its item)."""
    return plex.session_tracks(session, details)


def session_count():
    """How many there are, any media."""
    return plex.session_count()


# ---------- accounts ----------

def tracker_users():
    """Everyone the tracker knows, as rows with user_id."""
    d = tautulli.call("get_users")
    return d if isinstance(d, list) else (d or {}).get("data") or []


def shared_with(machine):
    """{account ID: its access token}: who the server is shared with now."""
    return plex.shared_with(machine)


# ---------- is it there ----------

def is_up():
    """The media server answers."""
    try:
        plex.version()
        return True
    except (OSError, ValueError, KeyError):
        return False


def machine_id():
    return plex.machine_id()


def token_account():
    """The account the server's token belongs to (its owner's, set up right).
    Raises OSError or ValueError."""
    return plex.token_account()


# ---------- play history ----------

def tracker():
    """Is there a play tracker (Tautulli) set up? Half set up counts: what's
    missing is then said, rather than History quietly changing its source."""
    return bool(CFG.TAUTULLI_URL or CFG.TAUTULLI_API_KEY)


def last_watched(kinds, starts, size, token=plex.OWNER, search=""):
    """An account's titles by when each was last watched, newest first, from
    the media server alone: [(library, position in it, row)], and {library:
    how many it has}. starts: {library: position to go on from}."""
    return plex.last_watched(kinds, starts, size, token, search)


def copies(guid, kind):
    """The items the library has now for a title, by the ID that outlives
    its file: a replaced file's old plays point at an item that's gone."""
    return plex.copies(guid, kind)


def copies_by_name(row, shows=None):
    """The same for a play recorded under an older kind of ID: by title and
    year, or show, season and episode, checked against what that ID or the
    air date says. [] unless exactly one title fits. shows: a dict to keep
    between the calls for one page of plays."""
    return plex.copies_by_name(row, shows)


def selected_tracks(item_id, token):
    """IDs of the tracks an account has selected on an item."""
    return plex.selected_tracks(item_id, token)


def plays(**params):
    """{"data": rows, "recordsFiltered": total}, by the tracker's own filters."""
    return tautulli.call("get_history", **params)


def play_tracks(row_id):
    """How a past play went: its version, audio and subtitle tracks."""
    return tautulli.call("get_stream_data", row_id=row_id)


def tracker_version():
    return tautulli.call("get_tautulli_info").get("tautulli_version", "?")
