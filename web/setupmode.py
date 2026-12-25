"""Setup mode: the app is running but can't start, and says so on every path.

If a start-up problem (no owner set, a folder missing or not writable) ended
the process, Docker would restart it for ever under `restart: unless-stopped`
and the browser would see only the proxy's 502. So the app stays up with
nothing running behind it, and every request gets a 503 that names the
problem in a fixed short line.

The lines come from a fixed set (LINES): never a value from the environment
or the request, so the page can't reflect anything. The full text (the bad
value, the folder's owner, the command to run) goes to the log, once.
"""
import html
import json

problems = []       # keys into LINES, set once by the lifespan; empty = started normally

LINES = {
    "owner_unset": "OWNER_PLEX_ID isn't set.",
    "owner_not_number": "OWNER_PLEX_ID must be a number.",
    "config_missing": "/config is missing.",
    "config_not_writable": "/config isn't writable by the app.",
    "share_missing": "/share is missing.",
    "share_not_writable": "/share isn't writable by the app.",
    "clips_not_writable": "/clips isn't writable by the app.",
}
TITLE = "Media Clips can't start"

# Sent with every answer, setup mode or not: the app is never shown inside
# another site's frame, a file is never read as another type than the one
# it's served as, and its addresses don't travel to other sites in Referer.
SECURITY_HEADERS = (
    (b"x-frame-options", b"DENY"),
    (b"content-security-policy", b"frame-ancestors 'none'"),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"same-origin"),
)


def enter(keys):
    problems[:] = [k for k in keys if k in LINES]


def lines():
    return [LINES[k] for k in problems]


def page():
    rows = "\n".join(f"  <p><code>{html.escape(x, quote=False)}</code></p>" for x in lines())
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="robots" content="noindex">
<title>{TITLE}</title>
<style>
  :root {{ --bg: #f6f6f4; --text: #16181c; --muted: #6b6f76; --box: #e9e9e6; }}
  @media (prefers-color-scheme: dark) {{ :root {{ --bg: #121417; --text: #eceef1; --muted: #9aa0a8; --box: #1d2025; }} }}
  body {{ margin: 0; min-height: 100vh; display: grid; place-items: center; background: var(--bg); color: var(--text);
         font: 16px/1.45 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }}
  main {{ padding: 24px; max-width: 34rem; }}
  h1 {{ font-size: 20px; margin: 0 0 14px; }}
  p {{ margin: 0 0 10px; overflow-wrap: anywhere; }}
  p.how {{ margin-top: 18px; color: var(--muted); }}
  code {{ font: 14px/1.4 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; background: var(--box);
          padding: 2px 6px; border-radius: 6px; }}
</style>
</head>
<body>
<main>
  <h1>{TITLE}</h1>
{rows}
  <p class="how">Fix it, then recreate the container. Details: <code>docker logs media-clips</code></p>
</main>
</body>
</html>
""".encode()


class Outermost:
    """The first thing every request meets. Adds the security headers to
    every answer; in setup mode answers everything itself, so no route, file
    or other middleware is reached."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            if problems:                       # nothing else (a websocket) is served in setup mode
                if scope["type"] == "websocket":
                    await receive()
                    await send({"type": "websocket.close", "code": 1013})
                return
            return await self.app(scope, receive, send)
        if problems:
            return await self._blocked(scope, send)

        async def with_headers(msg):
            if msg.get("type") == "http.response.start":
                have = {k.lower() for k, _ in msg.get("headers") or ()}
                msg = {**msg, "headers": list(msg.get("headers") or ()) +
                       [(k, v) for k, v in SECURITY_HEADERS if k not in have]}
            await send(msg)
        await self.app(scope, receive, with_headers)

    async def _blocked(self, scope, send):
        if (scope.get("path") or "").startswith("/api/"):
            body = json.dumps({"error": TITLE + ".", "problems": lines()}).encode()
            ctype = b"application/json"
        else:
            body, ctype = page(), b"text/html; charset=utf-8"
        if scope.get("method") == "HEAD":
            body_out = b""
        else:
            body_out = body
        await send({"type": "http.response.start", "status": 503, "headers": [
            (b"content-type", ctype), (b"content-length", str(len(body)).encode()),
            (b"cache-control", b"no-store"), (b"retry-after", b"60"), *SECURITY_HEADERS]})
        await send({"type": "http.response.body", "body": body_out})
