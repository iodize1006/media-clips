"""Plex Media Server and plex.tv."""
import http.client
import json
import re
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from servers import config as CFG
from servers.errors import ClipError, ServerError

PLEX_TV = "https://plex.tv"
# Refusals that are about the server, not the thing asked for: a token it
# doesn't take, too many requests, still starting up.
AWAY = {401, 403, 429, 503}
OWNER = object()        # "with the owner's token": said outright, never what an empty token falls back to


# ---------- the server ----------

def _fetch(req, timeout):
    """(body, content type). Raises HTTPError or OSError: a reply cut short
    (the server restarting) is http.client's own error, an outage like any other."""
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read(), getattr(r, "headers", {}).get("Content-Type", "image/jpeg")
    except http.client.HTTPException as e:
        raise ConnectionError(f"the reply was cut short ({type(e).__name__})") from e


def _read(path, token=OWNER, timeout=10, accept="application/json"):
    if token is not OWNER and not token:
        raise ValueError("no token for this account")
    headers = {"X-Plex-Token": CFG.PLEX_TOKEN if token is OWNER else token}
    if accept:
        headers["Accept"] = accept
    return _fetch(urllib.request.Request(f"{CFG.PLEX_URL}{path}", headers=headers), timeout)


def get(path, token=OWNER, timeout=10):
    """A JSON reply as it is, with the owner's token or an account's own.
    Raises OSError or ValueError."""
    return json.loads(_read(path, token, timeout)[0])


def query(path, timeout=10):
    """get() with the owner's token, its failures as ClipErrors."""
    where = path.split('?')[0]
    try:
        return get(path, timeout=timeout)
    except urllib.error.HTTPError as e:
        # It answered: a 404 is an item it doesn't have (removed, or replaced
        # under a new number), anything else its own refusal.
        if e.code == 404:
            raise ClipError(f"Not on the media server ({where}): HTTP 404", status=404) from e
        raise ServerError(f"Plex answered HTTP {e.code} ({where})", "unreachable" if e.code in AWAY else "failed") from e
    except OSError as e:
        slow = isinstance(e, TimeoutError) or isinstance(getattr(e, "reason", None), TimeoutError)
        raise ServerError(f"Plex unreachable ({where}): {e}", "timeout" if slow else "unreachable") from e
    except ValueError as e:
        raise ServerError(f"Plex sent an unreadable answer ({where}): {e}", "failed") from e


def libraries(token=OWNER, timeout=15):
    """The library list as the owner, or the token's account, sees it."""
    return (get("/library/sections", token, timeout).get("MediaContainer") or {}).get("Directory") or []


def subtitle_file(stream_id, timeout=20):
    """A subtitle file beside the video, exactly as it's stored."""
    return _read(f"/library/streams/{stream_id}", timeout=timeout, accept=None)[0]


def preview_thumb(part_id, ms, timeout=5):
    """(bytes, content type) of the preview thumbnail nearest to ms.
    Raises HTTPError when the file has none, OSError when there's no answer."""
    return _read(f"/library/parts/{part_id}/indexes/sd/{ms}", timeout=timeout, accept=None)


def poster(item_id, width, height, timeout=10):
    """(bytes, content type): the item's picture, resized by Plex to fill
    the box. Raises HTTPError when it has none, OSError when there's no answer."""
    q = urllib.parse.urlencode({"url": f"/library/metadata/{int(item_id)}/thumb", "width": width, "height": height,
                                "minSize": 1, "upscale": 1})
    return _read(f"/photo/:/transcode?{q}", timeout=timeout, accept=None)


# ---------- items ----------

_show_years = {}          # show ID -> (time, its year)
_years_lock = threading.Lock()
YEAR_TTL = 3600


def _s(v):
    """Values as the app's item details carry them: text, "" for none."""
    return "" if v is None else str(v)


def _flag(v):
    return 1 if v in (True, 1, "1") else 0


def _show_year(show_id):
    """An episode's own details don't carry its show's year (the vault
    folder's name has it), so the show is read too, once an hour."""
    if not show_id:
        return ""
    now = time.time()
    with _years_lock:
        hit = _show_years.get(show_id)
    if hit and now - hit[0] < YEAR_TTL:
        return hit[1]
    try:
        rows = query(f"/library/metadata/{show_id}").get("MediaContainer", {}).get("Metadata") or [{}]
    except ClipError as e:
        if e.status != 404:
            raise
        rows = [{}]
    year = _s(rows[0].get("year"))
    with _years_lock:
        if len(_show_years) > 5000:
            _show_years.clear()
        _show_years[show_id] = (now, year)
    return year


def _range(s):
    """A video track's dynamic range by name, for display: its transfer
    curve, with Dolby Vision before the base layer it sits on."""
    base = {"smpte2084": "HDR10", "arib-std-b67": "HLG"}.get(_s(s.get("colorTrc")).lower(), "")
    if s.get("DOVIPresent"):
        return "Dolby Vision" + (f"/{base}" if base else "")
    return base or "SDR"


def _stream(s):
    """A track. title stays empty: the app reads the file's own titles
    where it needs them, and Plex fills this one in for its own use ("Stereo")."""
    kind = s.get("streamType")
    out = {"id": _s(s.get("id")), "type": _s(kind), "title": "", "selected": _flag(s.get("selected")),
           "extended_display_title": _s(s.get("extendedDisplayTitle"))}
    if kind == 1:
        out["video_dynamic_range"] = _range(s)
    elif kind == 2:
        out.update(audio_language_code=_s(s.get("languageCode")), audio_codec=_s(s.get("codec")),
                   audio_channels=_s(s.get("channels")))
    elif kind == 3:
        out.update(subtitle_language_code=_s(s.get("languageCode")), subtitle_codec=_s(s.get("codec")),
                   subtitle_forced=_flag(s.get("forced")), subtitle_location="external" if s.get("key") else "embedded")
    return out


def _resolution(media):
    """1080p, 480i, 4K, SD."""
    res = _s(media.get("videoResolution"))
    if not res.isdigit():
        return res.upper()
    video = next((s for p in media.get("Part") or [] for s in p.get("Stream") or [] if s.get("streamType") == 1), {})
    return res + ("i" if video.get("scanType") == "interlaced" else "p")


def _titles(m):
    return {"media_type": _s(m.get("type")), "rating_key": _s(m.get("ratingKey")), "title": _s(m.get("title")),
            "year": _s(m.get("year")), "duration": _s(m.get("duration")), "section_id": _s(m.get("librarySectionID")),
            "parent_rating_key": _s(m.get("parentRatingKey")), "parent_media_index": _s(m.get("parentIndex")),
            "media_index": _s(m.get("index")), "grandparent_rating_key": _s(m.get("grandparentRatingKey")),
            "grandparent_title": _s(m.get("grandparentTitle"))}


def item(item_id, show_year=True):
    """An item's details, {} when Plex doesn't have it (or it isn't a
    library item: live TV has no number). show_year=False: without an
    episode's show's year, which takes a second question."""
    if not str(item_id).isascii() or not str(item_id).isdigit():
        return {}
    try:
        rows = query(f"/library/metadata/{int(item_id)}").get("MediaContainer", {}).get("Metadata") or []
    except ClipError as e:
        if e.status == 404:
            return {}
        raise
    if not rows:
        return {}
    m = rows[0]
    out = _titles(m)
    if show_year and out["media_type"] == "episode":
        out["grandparent_year"] = _show_year(out["grandparent_rating_key"])
    out["media_info"] = [{
        "id": _s(media.get("id")), "video_full_resolution": _resolution(media),
        "parts": [{"id": _s(p.get("id")), "file": _s(p.get("file")),
                   "streams": [_stream(s) for s in p.get("Stream") or [] if s.get("streamType") in (1, 2, 3)]}
                  for p in media.get("Part") or []]} for media in m.get("Media") or []]
    return out


def selected_tracks(item_id, token):
    """Raises OSError or ValueError."""
    rows = (get(f"/library/metadata/{int(item_id)}", token).get("MediaContainer") or {}).get("Metadata") or []
    return {_s(s.get("id")) for m in rows for media in m.get("Media") or [] for p in media.get("Part") or []
            for s in p.get("Stream") or [] if _flag(s.get("selected"))}


THUMB_HEAD, THUMB_LOOK = 64, 64      # the file's header, and how many entries of its index are read


def thumb_spacing(part_id, timeout=5):
    """Seconds between a file's preview thumbnails, None when it has none.
    They're one file on the server: a 64-byte header, then an index of
    (time, place) pairs, 8 bytes each. Only the start of it is read. The
    header's own number is the index's unit, not the spacing."""
    n = THUMB_HEAD + 8 * THUMB_LOOK
    req = urllib.request.Request(f"{CFG.PLEX_URL}/library/parts/{int(part_id)}/indexes/sd",
                                 headers={"X-Plex-Token": CFG.PLEX_TOKEN, "Range": f"bytes=0-{n - 1}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            b = r.read(n)                      # no more, even from a server that sends the whole file
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    except http.client.HTTPException as e:
        raise ConnectionError(f"the reply was cut short ({type(e).__name__})") from e
    if b[:8] != b"\x89BIF\r\n\x1a\n" or len(b) < THUMB_HEAD + 16:
        return None
    count, unit = struct.unpack("<II", b[12:20])
    at = [t for t, _place in struct.iter_unpack("<II", b[THUMB_HEAD:THUMB_HEAD + (len(b) - THUMB_HEAD) // 8 * 8])][:count]
    gaps = sorted(y - x for x, y in zip(at, at[1:]) if y > x)
    return gaps[len(gaps) // 2] * (unit or 1000) / 1000 if gaps else None


# ---------- a title's items ----------

KINDS = {"movie": 1, "show": 2, "season": 3, "episode": 4}
SECTIONS = {"movie": "movie", "show": "show", "season": "show", "episode": "show"}      # which libraries hold them


LOOKUP_S = 4              # one look for a title's copies: History waits on it
_kinds = (0, None)        # (time, the owner's library list), for the copy lookups


def _section_rows(key, **q):
    """A library listing's rows, each with its library's number (a listing
    gives that once, on the whole answer)."""
    mc = query(f"/library/sections/{key}/all?" + urllib.parse.urlencode(q), LOOKUP_S).get("MediaContainer") or {}
    return [{"librarySectionID": key, **m} for m in mc.get("Metadata") or []]


def _of_kind(kind, token=OWNER):
    return [str(d["key"]) for d in libraries(token) if d.get("type") == SECTIONS[kind]]


def _owners(kind):
    """_of_kind as the owner, the list kept a minute: a page of old plays asks for each."""
    global _kinds
    at, dirs = _kinds
    if dirs is None or time.time() - at > 60:
        dirs = libraries(timeout=LOOKUP_S)
        _kinds = (time.time(), dirs)
    return [str(d["key"]) for d in dirs if d.get("type") == SECTIONS[kind]]


def copies(guid, kind):
    if kind not in KINDS or not guid or len(guid) > 300 or not guid.isascii() or not guid.isprintable():
        return []
    return [m for key in _owners(kind) for m in _section_rows(key, type=KINDS[kind], guid=guid) if m.get("guid") == guid]


_OLD_ID = re.compile(r"com\.plexapp\.agents\.(imdb|themoviedb|thetvdb)://([^/?]+)")
_PROVIDER = {"imdb": "imdb", "themoviedb": "tmdb", "thetvdb": "tvdb"}


def _says(old_guid, m):
    """Is m the title an older agent's ID names? True or False by the ID
    both know (IMDb, TMDB, TVDB), None when there's none to compare."""
    hit = _OLD_ID.match(old_guid)
    if not hit:
        return None
    same = _OLD_ID.match(m.get("guid") or "")
    if same and same.group(1) == hit.group(1):
        return same.group(2) == hit.group(2)
    theirs = {g.get("id", "").split("://")[-1] for g in m.get("Guid") or [] if g.get("id", "").startswith(_PROVIDER[hit.group(1)] + "://")}
    return hit.group(2) in theirs if theirs else None


def copies_by_name(row, shows=None):
    """shows: a dict kept between the calls for one page, so a show's
    episodes are read once for all its plays."""
    guid, kind = _s(row.get("guid")), row.get("media_type")
    if guid.startswith("plex://"):         # this library's own kind of ID: another one is another title
        return []
    same = lambda a, b: _s(a).strip().casefold() == _s(b).strip().casefold()
    if kind == "movie" and row.get("title") and row.get("year"):
        found = [m for key in _owners(kind) for m in _section_rows(key, type=1, title=row["title"], includeGuids=1)
                 if same(m.get("title"), row["title"]) and _s(m.get("year")) == _s(row["year"]) and _says(guid, m) is not False]
        found = [m for m in found if _says(guid, m)] or found
        return found if len({m.get("guid") for m in found}) == 1 else []
    if kind == "episode" and row.get("grandparent_title") and _s(row.get("media_index")) and _s(row.get("parent_media_index")):
        shows = {} if shows is None else shows
        name = _s(row["grandparent_title"]).strip().casefold()
        if name not in shows:
            shows[name] = [(s, [{"librarySectionID": s["librarySectionID"], **m} for m in
                                query(f"/library/metadata/{int(s['ratingKey'])}/allLeaves", LOOKUP_S).get("MediaContainer", {}).get("Metadata") or []])
                           for key in _owners(kind) for s in _section_rows(key, type=2, title=row["grandparent_title"], includeGuids=1)
                           if same(s.get("title"), row["grandparent_title"])]
        # Shows share names (a remake, two countries' versions): the old ID
        # has to name this one, or the episode has to have aired that day.
        aired = _s(row.get("originally_available_at"))
        found = [(s, m) for s, eps in shows[name] for m in eps
                 if _s(m.get("parentIndex")) == _s(row["parent_media_index"]) and _s(m.get("index")) == _s(row["media_index"])
                 and (_says(guid, s) or (_says(guid, s) is None and aired and aired == _s(m.get("originallyAvailableAt"))))]
        return [m for _s2, m in found] if len({s.get("guid") for s, _m in found}) == 1 else []
    return []


def last_watched(kinds, starts, size, token=OWNER, search=""):
    """Raises OSError or ValueError. Plex keeps one time per title and
    account, by the title's own ID, so a replaced file keeps its place."""
    out, totals = [], {}
    for kind in kinds:
        for key in _of_kind(kind, token):
            start = int(starts.get(key, 0))
            q = {"type": KINDS[kind], "sort": "lastViewedAt:desc", "X-Plex-Container-Start": start, "X-Plex-Container-Size": size}
            if search:
                q["title" if kind == "movie" else "show.title"] = search
            mc = get(f"/library/sections/{key}/all?" + urllib.parse.urlencode(q), token).get("MediaContainer") or {}
            rows = mc.get("Metadata") or []
            seen = [m for m in rows if m.get("lastViewedAt")]       # never watched: sorted last
            out += [(key, start + i, {"librarySectionID": key, **m}) for i, m in enumerate(seen)]
            totals[key] = start + len(seen) + (1 if len(seen) == len(rows) == size else 0)      # at least: another page may follow
    return out, totals


# ---------- now playing ----------

LOCAL_OWNER = "1"        # the server's own number for its owner, whatever their plex.tv account ID


def _sessions():
    return query("/status/sessions").get("MediaContainer", {}).get("Metadata") or []


def session_count():
    return len(_sessions())


def sessions(owner_id):
    """Every session, with user_id the plex.tv account ID. One whose account
    isn't given has "" there, which matches nobody."""
    out = []
    for m in _sessions():
        user, player = _s((m.get("User") or {}).get("id")), m.get("Player") or {}
        # The version being played, when more than one is listed.
        versions = m.get("Media") or []
        version = next((x for x in versions if _flag(x.get("selected"))), versions[0] if versions else {})
        playing = [s for p in version.get("Part") or [] for s in p.get("Stream") or [] if _flag(s.get("selected"))]
        out.append({**_titles(m), "session_key": _s(m.get("sessionKey")),
                    "user_id": str(owner_id) if user == LOCAL_OWNER else user,
                    "state": _s(player.get("state")), "player": _s(player.get("title")), "product": _s(player.get("product")),
                    "view_offset": _s(m.get("viewOffset") or 0),
                    "media_id": _s(version.get("id")),
                    "stream_ids": [_s(s.get("id")) for s in playing if s.get("id")]})
    return out


def session_tracks(session, details):
    """What a session is playing, as play_tracks gives a past play's: the
    file's own version and tracks, found by their IDs (a session being
    converted describes what the player gets, not what's in the file)."""
    versions = details.get("media_info") or []
    ids = set(session.get("stream_ids") or ())

    def tracks(v):
        return [s for p in v["parts"][:1] for s in p["streams"]]
    version = next((v for v in versions if any(s["id"] in ids for s in tracks(v))), None) \
        or next((v for v in versions if v["id"] == session.get("media_id")), None)
    if version is None:
        return {}
    audio = next((s for s in tracks(version) if s["type"] == "2" and s["id"] in ids), None)
    sub = next((s for s in tracks(version) if s["type"] == "3" and s["id"] in ids), None)
    out = {"version_id": version["id"], "video_full_resolution": version["video_full_resolution"], "subtitles": 1 if sub else 0}
    out.update({k: (audio or {}).get(k, "") for k in ("audio_language_code", "audio_codec", "audio_channels")})
    out.update({k: (sub or {}).get(k, "") for k in ("subtitle_language_code", "subtitle_codec", "subtitle_forced")})
    return out


# ---------- the server itself ----------

def machine_id(timeout=10):
    return get("/identity", timeout=timeout)["MediaContainer"]["machineIdentifier"]


def version(timeout=5):
    """The server's version. /identity answers without a token, so none is
    sent: this says it's up, not that the token works."""
    req = urllib.request.Request(f"{CFG.PLEX_URL}/identity", headers={"Accept": "application/json"})
    return json.loads(_fetch(req, timeout)[0])["MediaContainer"].get("version", "?")


# ---------- plex.tv ----------

def tv(path, client_id, product, method="GET", token=None, data=None, timeout=15):
    """A plex.tv API call for sign-in. Raises HTTPError, OSError or ValueError."""
    headers = {"Accept": "application/json", "X-Plex-Product": product, "X-Plex-Client-Identifier": client_id}
    if token:
        headers["X-Plex-Token"] = token
    body = urllib.parse.urlencode(data).encode() if data else None
    req = urllib.request.Request(PLEX_TV + path, method=method, headers=headers, data=body)
    return json.loads(_fetch(req, timeout)[0])


def token_account(timeout=10):
    """The plex.tv account number PLEX_TOKEN belongs to: the server owner's,
    when it's set up right. Raises OSError or ValueError."""
    if not CFG.PLEX_TOKEN:
        raise ValueError("PLEX_TOKEN is empty")
    try:
        return str(int(tv("/api/v2/user", "media-clips", "Media Clips", token=CFG.PLEX_TOKEN, timeout=timeout)["id"]))
    except (KeyError, TypeError) as e:
        raise ValueError("plex.tv's answer has no account number") from e


def shared_with(machine, timeout=15):
    """{account ID: its access token for this server}: everyone the owner
    shares the server with (plex.tv shared_servers, XML), the owner not
    among them. {} only when plex.tv says outright that there's nobody;
    an answer that isn't the list raises ValueError."""
    req = urllib.request.Request(f"{PLEX_TV}/api/servers/{machine}/shared_servers",
                                 headers={"X-Plex-Token": CFG.PLEX_TOKEN, "Accept": "application/xml"})
    try:
        root = ET.fromstring(_fetch(req, timeout)[0])
    except ET.ParseError as e:
        raise ValueError(f"plex.tv's shared list can't be read: {e}") from e
    if root.tag != "MediaContainer":
        raise ValueError("plex.tv's answer isn't the shared list")
    out = {}
    for s in root.iter("SharedServer"):
        uid, tok = s.get("userID"), s.get("accessToken")
        if uid and tok:
            out[str(uid)] = tok
    if not out and root.get("size") != "0":
        raise ValueError("plex.tv's shared list came back empty without saying so")
    return out
