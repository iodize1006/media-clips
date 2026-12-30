"""Plex Media Server and plex.tv."""
import json
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from servers import config as CFG
from servers.errors import ClipError

PLEX_TV = "https://plex.tv"
OWNER = object()        # "with the owner's token": said outright, never what an empty token falls back to


# ---------- the server ----------

def _open(path, token=OWNER, timeout=10, accept="application/json"):
    if token is not OWNER and not token:
        raise ValueError("no token for this account")
    headers = {"X-Plex-Token": CFG.PLEX_TOKEN if token is OWNER else token}
    if accept:
        headers["Accept"] = accept
    return urllib.request.urlopen(urllib.request.Request(f"{CFG.PLEX_URL}{path}", headers=headers), timeout=timeout)


def get(path, token=OWNER, timeout=10):
    """A JSON reply as it is, with the owner's token or an account's own.
    Raises OSError or ValueError."""
    with _open(path, token, timeout) as r:
        return json.load(r)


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
        raise ClipError(f"Plex answered HTTP {e.code} ({where})", status=502) from e
    except (OSError, ValueError) as e:
        raise ClipError(f"Plex unreachable ({where}): {e}", status=502) from e


def libraries(token=OWNER, timeout=15):
    """The library list as the owner, or the token's account, sees it."""
    return (get("/library/sections", token, timeout).get("MediaContainer") or {}).get("Directory") or []


def subtitle_file(stream_id, timeout=20):
    """A subtitle file beside the video, exactly as it's stored."""
    with _open(f"/library/streams/{stream_id}", timeout=timeout, accept=None) as r:
        return r.read()


def preview_thumb(part_id, ms, timeout=5):
    """(bytes, content type) of the preview thumbnail nearest to ms.
    Raises HTTPError when the file has none, OSError when there's no answer."""
    with _open(f"/library/parts/{part_id}/indexes/sd/{ms}", timeout=timeout, accept=None) as r:
        return r.read(), r.headers.get("Content-Type", "image/jpeg")


def machine_id(timeout=10):
    return get("/identity", timeout=timeout)["MediaContainer"]["machineIdentifier"]


def version(timeout=5):
    """The server's version. /identity answers without a token, so none is
    sent: this says it's up, not that the token works."""
    req = urllib.request.Request(f"{CFG.PLEX_URL}/identity", headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)["MediaContainer"].get("version", "?")


# ---------- plex.tv ----------

def tv(path, client_id, product, method="GET", token=None, data=None, timeout=15):
    """A plex.tv API call for sign-in. Raises HTTPError, OSError or ValueError."""
    headers = {"Accept": "application/json", "X-Plex-Product": product, "X-Plex-Client-Identifier": client_id}
    if token:
        headers["X-Plex-Token"] = token
    body = urllib.parse.urlencode(data).encode() if data else None
    req = urllib.request.Request(PLEX_TV + path, method=method, headers=headers, data=body)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def shared_with(machine, timeout=15):
    """{account ID: its access token for this server}: everyone the owner
    shares the server with (plex.tv shared_servers, XML)."""
    req = urllib.request.Request(f"{PLEX_TV}/api/servers/{machine}/shared_servers",
                                 headers={"X-Plex-Token": CFG.PLEX_TOKEN, "Accept": "application/xml"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        root = ET.fromstring(r.read())
    out = {}
    for s in root.iter("SharedServer"):
        uid, tok = s.get("userID"), s.get("accessToken")
        if uid and tok:
            out[str(uid)] = tok
    return out
