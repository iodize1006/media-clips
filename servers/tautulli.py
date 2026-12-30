"""Tautulli's API: play history, how each play went and, for now, item
details, posters, Now playing and the users list."""
import json
import urllib.error
import urllib.parse
import urllib.request

from servers import config as CFG
from servers.errors import TautulliError


def call(cmd, **params):
    """One Tautulli API command. Raises TautulliError, naming what to check."""
    if not CFG.TAUTULLI_API_KEY or not CFG.TAUTULLI_URL:
        raise TautulliError("Tautulli isn't set up. TAUTULLI_URL and TAUTULLI_API_KEY are both needed in media-clips.env.",
                            "unset", status=503)
    q = urllib.parse.urlencode({"apikey": CFG.TAUTULLI_API_KEY, "cmd": cmd, **params})
    try:
        with urllib.request.urlopen(f"{CFG.TAUTULLI_URL}/api/v2?{q}", timeout=20) as r:
            resp = json.load(r)["response"]
    except urllib.error.HTTPError as e:
        # Tautulli answers every API error with a 4xx and its usual JSON
        # body (400 for a failed command, 401 for a wrong key), so the body
        # is read before blaming the address: only a reply that isn't
        # Tautulli's means TAUTULLI_URL is wrong.
        resp = _body(e)
        if resp is None:
            raise TautulliError(f"No Tautulli API at {CFG.TAUTULLI_URL} (HTTP {e.code}). Check TAUTULLI_URL in media-clips.env.",
                                "not_tautulli") from e
    except OSError as e:
        why = "no reply in 20 s" if isinstance(getattr(e, "reason", e), TimeoutError) or isinstance(e, TimeoutError) \
            else str(getattr(e, "reason", e))
        raise TautulliError(f"Can't reach Tautulli at {CFG.TAUTULLI_URL} ({why}). Check it's running and TAUTULLI_URL in media-clips.env.",
                            "unreachable") from e
    except (ValueError, KeyError, TypeError) as e:
        raise TautulliError(f"{CFG.TAUTULLI_URL} isn't answering as Tautulli. Check TAUTULLI_URL in media-clips.env.",
                            "not_tautulli") from e
    if resp.get("result") != "success":
        m = str(resp.get("message") or "")
        if "apikey" in m.lower().replace(" ", ""):
            raise TautulliError("Tautulli refused the API key. Check TAUTULLI_API_KEY in media-clips.env.", "bad_key")
        if cmd == "get_metadata" and "unable to retrieve metadata" in m.lower():
            return {}       # no such item on the media server: the callers' "not found"
        raise TautulliError(f"Tautulli {cmd} failed: {m}", "failed")
    return resp["data"]


def _body(err):
    """The "response" object of an HTTP error from Tautulli's API, or None
    when the body isn't Tautulli's JSON (another service at that address)."""
    try:
        resp = json.loads(err.read(65536))["response"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return resp if isinstance(resp, dict) and "result" in resp else None


def poster(rating_key, width, height, fallback):
    """(bytes, content type) through Tautulli's image proxy. Raises OSError."""
    q = urllib.parse.urlencode({
        "apikey": CFG.TAUTULLI_API_KEY, "cmd": "pms_image_proxy",
        "img": f"/library/metadata/{rating_key}/thumb", "rating_key": rating_key,
        "width": width, "height": height, "fallback": fallback})
    with urllib.request.urlopen(f"{CFG.TAUTULLI_URL}/api/v2?{q}", timeout=10) as r:
        return r.read(), r.headers.get("Content-Type", "image/jpeg")
