"""Who is asking and what they may see: accounts, the admin check, image grants, public paths."""
import ipaddress
import re
import threading
import time
from fastapi import Request
import auth as AU
import clipper as c
from web import common as CM


def shared_user_ids():
    """Who the media server is shared with now: Tautulli get_users, active
    rows only (Tautulli keeps users it saw before, marked inactive)."""
    d = c.tautulli("get_users")
    rows = d if isinstance(d, list) else (d or {}).get("data") or []
    return [str(u["user_id"]) for u in rows if u.get("user_id") is not None and u.get("is_active", 1) not in (0, "0")]


def access_recheck_once():
    try:
        out = AU.recheck(shared_user_ids())
        if out:
            CM.log.info("auth: signed out %d account(s) no longer shared with: %s", len(out), ", ".join(out))
        return out
    except Exception as e:     # Tautulli down or an empty list: try again next time, sign nobody out
        CM.log.warning("auth: access re-check skipped: %s", e)
        return None


def _access_rechecker():
    """Daily: an account removed from Plex sharing loses Media Clips within a
    day, not when its 30-day session runs out."""
    time.sleep(300)
    while True:
        access_recheck_once()
        time.sleep(AU.RECHECK_SECONDS)


# ---------- accounts ----------

# Every path needs a session except these: the page itself (it shows the
# sign-in screen on a 401) with its stylesheet and modules, its manifest
# and icons, and the sign-in endpoints.
PUBLIC_PATHS = {"/", "/index.html", "/app.css", "/manifest.json", "/favicon.ico", "/signed-in.html"}   # signed-in.html: where Plex sends its sign-in window
# /apple-touch-icon…: iPhone fetches the Home Screen icon under several names
# without the sign-in cookie (link previews, Share, Add to Home Screen); a
# 401 for each can trip SWAG's fail2ban (nginx-unauthorized) and ban the
# owner's own address.
PUBLIC_PREFIXES = ("/api/auth/", "/icon-", "/js/", "/apple-touch-icon")

# Tailscale's addresses (100.64.0.0/10, the shared range its tailnets use).
# Traffic inside a tailnet is encrypted by Tailscale itself, and people use
# it as their own network, so plain HTTP from one counts as local.
_TAILNET = ipaddress.ip_network("100.64.0.0/10")


def _addr(host):
    """An IP address from text, or None. An IPv4 address written inside an
    IPv6 one (::ffff:1.2.3.4) is read as the IPv4 address it is."""
    try:
        a = ipaddress.ip_address((host or "").strip().split("%", 1)[0])
    except ValueError:
        return None
    return getattr(a, "ipv4_mapped", None) or a


# Named ranges, not ipaddress's is_private: that also counts ranges that
# route across the internet (6to4, Teredo, NAT64) and reserved blocks.
_PRIVATE_NETS = tuple(ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "169.254.0.0/16",
    "::1/128", "fc00::/7", "fe80::/10"))


def _in(a, nets):
    return any(a.version == n.version and a in n for n in nets)


def _private(host):
    """A private or loopback address: where a reverse proxy on the same
    network connects from. Decides whether a proxy's headers are believed."""
    a = _addr(host)
    return bool(a and _in(a, _PRIVATE_NETS))


def _local(host):
    """The server owner's own network: private, loopback or a tailnet."""
    a = _addr(host)
    return bool(a and (_in(a, _PRIVATE_NETS) or _in(a, (_TAILNET,))))


def _header_values(request: Request, name):
    """Every value of a header, across repeated lines and commas, in order."""
    h = request.headers
    lines = h.getlist(name) if hasattr(h, "getlist") else [h.get(name) or ""]
    return [v.strip() for line in lines for v in (line or "").split(",") if v.strip()]


def _forwarded_for(request: Request) -> str:
    """The browser's address as the nearest proxy saw it, or "" when the
    headers don't settle it.

    X-Real-IP (SWAG, Nginx Proxy Manager), or the last entry of
    X-Forwarded-For (Caddy, Traefik, Cloudflare Tunnel): the entry that
    proxy added itself, after anything the browser sent, on whichever line
    it came. A proxy that sets only one of the two passes the other through
    from the browser untouched, so when both are there and disagree neither
    is believed: a browser can't then pick its own address by sending the
    header its proxy doesn't set."""
    real = _header_values(request, "x-real-ip")
    xff = _header_values(request, "x-forwarded-for")
    last = xff[-1] if xff else ""
    if last.startswith("["):                       # [2001:db8::1]:1234
        last = last[1:].split("]", 1)[0]
    elif last.count(":") == 1:                     # 203.0.113.9:1234
        last = last.split(":", 1)[0]
    found = {str(a) for a in (_addr(v) for v in real + ([last] if xff else [])) if a}
    if len(found) != 1 or len(real) > 1 or (real and not _addr(real[0])) or (xff and not _addr(last)):
        return ""
    return found.pop()


def client_ip(request: Request) -> str:
    """The browser's IP, for the sign-in limit and the session list. Behind
    a reverse proxy it's the address the proxy's headers give
    (_forwarded_for), believed only when the request itself came from a
    private address (the proxy on the same network), else anyone could pick
    their own IP and skip the sign-in limit. Headers that don't settle it:
    the proxy's own address, so such requests share one limit."""
    peer = request.client.host if request.client else ""
    return (_forwarded_for(request) or peer) if _private(peer) else peer


# Headers a proxy or tunnel adds: a request carrying one came from outside,
# even when it reaches the app from 127.0.0.1 (a sidecar sharing the network).
_PROXY_HEADERS = ("x-real-ip", "x-forwarded-for", "x-forwarded-proto", "forwarded", "x-forwarded-host", "via",
                  "cf-connecting-ip", "true-client-ip", "tailscale-user-login")

# How a request reached the app, for the sign-in cookie and the plain-HTTP rules.
HTTPS, LOCAL, OUTSIDE, PROXY_UNCLEAR = "https", "local", "outside", "proxy-unclear"
NEEDS_HTTPS = "Sign-in needs HTTPS from outside your network."
NEEDS_PROXY_HEADER = "Sign-in needs the reverse proxy to send X-Forwarded-Proto."
_proxy_warned = False


def transport(request: Request) -> str:
    """HTTPS, or plain HTTP from the owner's own network (LOCAL), from
    anywhere else (OUTSIDE), or through a proxy that doesn't say which
    (PROXY_UNCLEAR).

    HTTPS: the connection itself, or a proxy's X-Forwarded-Proto: https,
    believed only from a private address like the other proxy headers. A
    browser on the network can send that header too, but only about its own
    connection: it gains nothing (its own cookie is then marked Secure and
    dropped by the browser).

    Plain HTTP through a proxy that sends no X-Forwarded-Proto can't be told
    from HTTPS ended at the proxy, so it's neither trusted as local nor given
    a cookie: PROXY_UNCLEAR. A proxy whose headers don't settle the
    browser's address (none sent, or two that disagree) leaves it unknown:
    OUTSIDE, not LOCAL."""
    if request.url.scheme == "https":
        return HTTPS
    peer = request.client.host if request.client else ""
    if not _private(peer):
        return LOCAL if _local(peer) else OUTSIDE
    h = request.headers
    proto = (h.get("x-forwarded-proto") or "").split(",", 1)[0].strip().lower()
    if proto == "https":
        return HTTPS
    if not any(h.get(x) for x in _PROXY_HEADERS):
        return LOCAL
    if not proto:
        return PROXY_UNCLEAR
    return LOCAL if _local(_forwarded_for(request)) else OUTSIDE


def proxy_unclear_once():
    """One log line, the first time a proxy leaves the scheme out."""
    global _proxy_warned
    if not _proxy_warned:
        _proxy_warned = True
        CM.log.error("sign-in refused: the reverse proxy in front of Media Clips doesn't send X-Forwarded-Proto, "
                     "so the app can't tell HTTPS from plain HTTP. nginx: proxy_set_header X-Forwarded-Proto $scheme; "
                     "(SWAG, Nginx Proxy Manager, Caddy and Traefik send it as shipped).")


def cookie_opts(request: Request) -> dict:
    """Sign-in cookies: never readable by scripts, never sent cross-site, and
    HTTPS-only (Secure) whenever the request came over HTTPS. Over plain HTTP
    on the owner's own network a Secure cookie would be dropped by the
    browser, so it's left off there and nowhere else."""
    return dict(httponly=True, secure=transport(request) == HTTPS, samesite="lax", path="/")


def _odd_path(path):
    """A path no browser sends: a leftover %-escape (double-encoded), a
    backslash, an empty, "." or ".." segment, a NUL, or a trailing slash.
    Refused outright, so the guard and the file server can't read one path
    two ways (decoding a second time would let /js%252f…/../admin.html
    through signed out)."""
    if path == "/":
        return False
    if any(ch in path for ch in ("%", "\\", "\x00")) or path.endswith("/"):
        return True
    return any(seg in ("", ".", "..") for seg in path[1:].split("/"))


def _public(path):
    return path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES)


def _admin_path(path):
    return path in ("/admin", "/admin.html") or path.startswith("/api/admin/") or path == "/api/health"


def account(request: Request) -> str:
    """The account a request acts for: the signed-in Plex account (the
    owner's is OWNER_PLEX_ID). Every per-user lookup and record goes
    through this. No one signed in (a public path that reached
    a route anyway): 401, never a crash and an error report."""
    user = getattr(request.state, "user", None)
    if not user:
        raise c.ClipError("Sign in to continue.", status=401)
    return str(user["id"])


def is_admin(request: Request) -> bool:
    user = getattr(request.state, "user", None)
    return bool(user and user["admin"])


# ---------- what images an account may fetch ----------
# Posters and preview thumbnails come by rating key / part ID, which anyone
# could count through. So any account but the owner's may only fetch the
# ones the server has already shown it: rows of its own history, sessions,
# library results and opened items. Every route that hands out image URLs
# passes its answer through granted(). In memory: after a restart the page
# reloads its lists, which grants them again.

_grants = {}            # acct -> {("poster"|"part", key): time}
_grants_lock = threading.Lock()
GRANT_SECONDS = 24 * 3600
_POSTER_RE = re.compile(r"^/api/poster/(\d+)")


_IMAGE_KEYS = ("poster", "thumb")


def granted(acct, payload):
    """Grant acct every poster URL and part_id in payload; returns payload."""
    if acct == str(c.OWNER_PLEX_ID):
        return payload
    found = []

    def walk(v, key=None):
        if isinstance(v, dict):
            for k, x in v.items():
                walk(x, k)
        elif isinstance(v, list):
            for x in v:
                walk(x, key)
        elif isinstance(v, str) and key in _IMAGE_KEYS:
            # Only the fields that carry image URLs: answers echo typed text
            # ("q"), so searching "/api/poster/700" would otherwise grant that
            # poster from a library not shared with the account.
            m = _POSTER_RE.match(v)
            if m:
                found.append(("poster", m.group(1)))
        if key == "part_id" and v is not None and not isinstance(v, (dict, list)):
            found.append(("part", str(v)))
    walk(payload)
    now = time.time()
    with _grants_lock:
        g = _grants.setdefault(acct, {})
        if len(g) > 20000:
            for k in [k for k, t in g.items() if now - t > GRANT_SECONDS]:
                del g[k]
        for f in found:
            g[f] = now
    return payload


def may_see(acct, kind, key):
    if acct == str(c.OWNER_PLEX_ID):
        return True
    with _grants_lock:
        t = _grants.get(acct, {}).get((kind, str(key)))
    return t is not None and time.time() - t < GRANT_SECONDS


def _owned(job, acct):
    """A job is only visible to the account that made it. 404, not 403, so
    another account can't tell a job exists."""
    if not job or str(job["meta"].get("owner")) != str(acct):
        raise c.ClipError("unknown clip (deleted, expired, or over a day old)", status=404)
    return job
