"""app.py - Media Clips backend + the page.

Main endpoints:
    GET /api/health                       container can reach everything it needs
    GET /api/history                      the account's recent plays (movie + episode)
    GET /api/now-playing                  the account's playing/paused sessions
    GET /api/play/{row_id}?rating_key=    Clip screen details for a history row
    GET /api/now-playing/{session_key}    same, for a live session, with the range preset
    GET /api/now-playing/{sk}/frame/{s}   History's big card: the session's frame at s (?rk=)
    GET /api/library/show/{rk}?season=    a show's seasons and one season's episodes
    GET /api/library/item/{rating_key}    Clip screen details for a library item (no viewing)
    GET /api/thumb/{part_id}/{seconds}    Plex preview thumbnail for the slider
    GET /api/poster/{rating_key}          poster, resized by the media server
    GET /api/still?t=&<item>              full-res JPEG at t seconds
    GET /api/cuts?start=&end=&<item>      shot cuts for the Refine bar's snap points (cuts.py)
    GET /api/sub-lines?sub_id=&lang=&<item>  text subtitle lines (Dialogue mode) + the rules' analysis; 202 + progress while read
    POST /api/clips                       queue an encode (202), 409 = confirm long clip
    GET /api/jobs/{id}                    state, queue position, progress
    GET /api/jobs/{id}/file               the finished MP4 (?download=1 for a download)
    POST /api/jobs/{id}/keep              keep a share-only clip in the vault
    DELETE /api/jobs/{id}                 Cancel export (queued/encoding) or Adjust clip (a finished share-only clip)
    GET /api/recent                       Recent clips (in progress, temporary, recently kept)
    GET /api/admin/settings               admin page: every tunable, its default and range
    PUT /api/admin/settings               admin page: save changed values (null = default)
    PUT /api/admin/setup                  admin page: answer a Set up card row
    GET /admin                            the admin page (static/admin.html)
    POST /api/auth/pin                    Plex sign-in: start (PIN cookie, returns the app.plex.tv URL)
    GET /api/auth/pin                     Plex sign-in: poll (pending | expired | denied | signed_in)
    POST /api/auth/logout                 end this session
    GET /api/me                           the signed-in user (id, username, thumb, admin)
    GET /                                 static/ (index.html, manifest, icon), mounted last
<item> is row_id + rating_key (a history row), session_key (now playing) or
library_key (an item picked from the library).
Clip logic lives in clipper.py (shared with the CLI). Tunables (expiry,
history window, confirm threshold, lengths, quality) live in settings.py,
edited from /admin and read live, so a change needs no restart.
Opening a Clip screen reads the file's subtitle tracks in the background:
indexer.py reads them once, ingest.py's rules pick Dialogue mode's
track, the raw tracks stay in /config/dialogue-raw/ and the lines go into
the dialogue index (/config/dialogue-index.db).

Sign-in (auth.py) is always on: every path needs a Plex session except
the page, its manifest and icons and /api/auth/*; admin paths are the
owner's only; POSTs, PUTs and DELETEs carry X-Media-Clips: 1. Over plain
HTTP the API answers only on the owner's own network (web/access.py).

A start-up problem (no owner set, a folder missing or not writable) doesn't
end the process: the app stays up in setup mode and every path answers 503
with the problem named (web/setupmode.py).

Accounts: everything per user (history, sessions, opened items, clips and
their records) is keyed by an account ID from web/access.py's account():
the signed-in Plex account (the Plex account ID).
Episode titles and thumbnails go through spoilers.py before they leave.
"""
import os
import threading
import traceback
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware
from starlette.concurrency import run_in_threadpool
import auth as AU
import clipper as c
import encoders as E
import index_db as IX
import settings as S
import vocab as VOC
# Every part of the web app, in layer order (each imports only from above it). Tests and
# tools reach a part's names as app.PX._get_item and so on.
from web import common as CM
from web import setupmode as SM
from web import access as AC
from web import replaced as RL
from web import plex as PX   # noqa: F401
from web import titles as TT
from web import variant as VR
from web import library as LB   # noqa: F401
from web import indexwork as IW
from web import readopen as RO
from web import previews as PV   # noqa: F401
from web import jobs as JB
from web import dialogue as DL   # noqa: F401
from web import api_signin as ASI   # noqa: F401
from web import api_play as APL   # noqa: F401
from web import api_clips as ACL   # noqa: F401
from web import api_search as ASR   # noqa: F401
from web import api_library as ALB   # noqa: F401
from web import api_system as ASY
from web import api_admin_index as AIX   # noqa: F401
from web import api_admin as ADM   # noqa: F401


@asynccontextmanager
async def lifespan(app):
    """Finished clips come back from their records, then the
    background threads start: the single encoder and the share
    sweeper (which runs at once, so anything that expired while the app was
    down is cleared before Recent clips is first asked for)."""
    problems = ASY.start_problems()
    if problems:
        # Setup mode: each problem logged once, nothing started, every
        # request answered by SM.Outermost until the container is recreated.
        for _key, text in problems:
            CM.log.error("can't start: %s", text)
        SM.enter([key for key, _text in problems])
        yield
        return
    S.get("quality")    # open the settings database now (and do the one-time .env import)
    ASY._gpu_first_run()
    try:
        CM.log.info("auth: %s", AU.check())
    except Exception as e:   # sign-in fails loudly later (503 from the guard)
        CM.log.error("auth: database not usable: %s", e)
    note = AU.old_setting_note()
    if note:
        CM.log.warning(note)
    try:
        con = IX.open_index()
        CM.log.info("dialogue index: schema %d at %s", IX.version(con), IX.DB_PATH)
        con.close()
        VOC.VOCAB.start(IX.open_index)   # typo correction's word list, in the background
        IW._worker.start()      # the background lane; picks up the scope saved on /admin (default Off)
        threading.Thread(target=IW._label_backfill, name="gap-labels", daemon=True).start()
    except Exception as e:   # not fatal: Dialogue mode works without the index
        CM.log.warning("dialogue index: %s", e)
    threading.Thread(target=IW._startup_checks, name="startup-checks", daemon=True).start()
    TT._refresh_titles_soon()   # the show and movie list for title search, ready before the first search
    JB._clear_staging()
    E.warm()                 # the hardware encoder tests, before the first export
    JB._jobs.load()
    threading.Thread(target=JB._jobs.run, name="encoder", daemon=True).start()
    threading.Thread(target=JB._sweeper, name="sweeper", daemon=True).start()
    threading.Thread(target=AC._access_rechecker, name="access-recheck", daemon=True).start()
    threading.Thread(target=RL.follower, name="replaced-files", daemon=True).start()
    yield
    # Stopping on purpose (a deploy, a restart): a read in progress isn't a crash.
    try:
        IW._worker.shutdown()
    except Exception as e:
        CM.log.warning("index worker: shutdown: %s", e)


# No /docs, /redoc or /openapi.json: FastAPI's docs page loads its script
# from a public CDN onto this origin.
app = FastAPI(title="Media Clips", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.exception_handler(c.ClipError)
def clip_error(request: Request, exc: c.ClipError):
    """Plain message to the UI, same message to the container log.
    Anyone but the owner gets it without file paths."""
    CM.log.warning("%s %s -> %s: %s", request.method, request.url.path, exc.status, exc)
    if exc.status >= 500:      # Plex/Tautulli down, a broken file: worth a report (4xx is someone's input)
        # A Tautulli failure is one problem whichever screen asked (History,
        # Now playing): grouped by its reason, not the request path, so an
        # outage is one row in Problems.
        where = f"tautulli:{exc.reason}" if isinstance(exc, c.TautulliError) else ""
        CM._report_server(request, str(exc), getattr(exc, "diag", None), where=where)
    msg = str(exc) if AC.is_admin(request) else (getattr(exc, "public", None) or CM.scrub(str(exc)))
    return JSONResponse({"error": msg}, status_code=exc.status)


@app.exception_handler(RequestValidationError)
def invalid_request(request: Request, exc: RequestValidationError):
    """A request whose fields don't check out: 422 with where and why only,
    never the values sent (FastAPI's own answer echoes the input, and a NaN
    in it can't be written as JSON, so the request would end in a 500 and
    an error report)."""
    errs = [{"loc": [str(x) for x in e.get("loc", ())], "msg": str(e.get("msg", ""))} for e in exc.errors()]
    msg = "; ".join(dict.fromkeys(e["msg"] for e in errs)) or "Invalid request."
    return JSONResponse({"error": msg[:300], "detail": errs[:20]}, status_code=422)


@app.exception_handler(Exception)
def unexpected_error(request: Request, exc: Exception):
    """A bug: a plain message to the phone, the traceback to the log and to
    /admin's Problems."""
    tb = traceback.format_exception(type(exc), exc, exc.__traceback__)
    CM.log.error("%s %s -> 500: %s", request.method, request.url.path, "".join(tb).rstrip())
    frame = traceback.extract_tb(exc.__traceback__)[-1] if exc.__traceback__ else None
    CM._report_server(request, f"{type(exc).__name__}: {exc}", {"traceback": "".join(tb)[-6000:]},
                   where=f"{frame.filename.rsplit('/', 1)[-1]}:{frame.name}" if frame else "")
    # Sent from outside every middleware, so the security headers are added here.
    return JSONResponse({"error": "Something went wrong on the server. It's been reported."}, status_code=500,
                        headers={k.decode(): v.decode() for k, v in SM.SECURITY_HEADERS})


# Request bodies are small (a few KB of JSON): anything over these is
# refused before it's read into memory (a 300 MB one takes the server past
# 1 GB). Counted as it arrives, so a missing or false Content-Length (a
# chunked body has none) doesn't get round it.
BODY_LIMIT = 1_000_000
BODY_LIMITS = {"/api/telemetry": 256_000}


class _TooLarge(Exception):
    pass


class _BodyLimit:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        limit = BODY_LIMITS.get(scope.get("path"), BODY_LIMIT)
        too_large = JSONResponse({"error": "Request too large."}, status_code=413)
        for k, v in scope.get("headers") or ():
            if k == b"content-length":
                try:
                    if int(v) <= limit:
                        continue
                except ValueError:
                    pass
                return await too_large(scope, receive, send)
        seen, over, started = 0, False, False

        async def counted():
            nonlocal seen, over
            msg = await receive()
            if msg.get("type") == "http.request":
                seen += len(msg.get("body") or b"")
                if seen > limit:
                    over = True
                    raise _TooLarge()
            return msg

        replaced = False

        async def sending(msg):
            nonlocal started, replaced
            if replaced:
                return                     # the route's own answer, already swapped for the 413
            if msg.get("type") == "http.response.start":
                started = True
                if over:                   # FastAPI turned the stopped read into "error parsing the body"
                    replaced = True
                    await too_large(scope, receive, send)
                    return
            await send(msg)
        try:
            await self.app(scope, counted, sending)
        except BaseException:
            if not over:
                raise
            if not started:       # a route that was reading the body itself (telemetry): answer here
                await too_large(scope, receive, send)


@app.middleware("http")
async def sign_in_guard(request: Request, call_next):
    """Puts the signed-in user on request.state.user: 401 without a
    session (outside the public paths), 403 on admin paths for anyone but
    the owner, and every state-changing /api call must carry
    X-Media-Clips: 1 (CSRF: a form on another site can't send a custom
    header).

    Plain HTTP: the API answers only on the owner's own network. From
    anywhere else it's refused whole, and a session cookie that arrived
    that way is ended: it crossed the internet unencrypted, so it may have
    been copied. Through a proxy that doesn't say whether the browser's
    side is HTTPS, the API is refused too (no session is ended: nothing
    shows the cookie was exposed)."""
    path = request.url.path          # as the router and file server see it (decoded once)
    if AC._odd_path(path):
        return JSONResponse({"error": "Not found."}, status_code=404)
    how = AC.transport(request)
    untrusted = how in (AC.OUTSIDE, AC.PROXY_UNCLEAR) and not _loopback_health(request, path)
    token = request.cookies.get(AU.SESSION_COOKIE)
    if untrusted and how == AC.OUTSIDE and token:
        try:
            if await run_in_threadpool(AU.end_session, token):
                CM.log.warning("auth: a session arrived over plain HTTP from outside the network (%s); "
                               "signed out, since it may have been copied on the way", AC.client_ip(request))
        except Exception as e:
            CM.log.error("auth: ending an exposed session failed: %s", e)
    if untrusted and path.startswith("/api/"):
        if how == AC.PROXY_UNCLEAR:
            AC.proxy_unclear_once()
        # 401 so the page shows its sign-in screen, where the sign-in
        # endpoints' own answer (403) is shown as the reason.
        r = JSONResponse({"error": AC.NEEDS_PROXY_HEADER if how == AC.PROXY_UNCLEAR else AC.NEEDS_HTTPS,
                          "code": "https_needed"}, status_code=403 if path.startswith("/api/auth/") else 401)
        if how == AC.OUTSIDE and token:
            r.delete_cookie(AU.SESSION_COOKIE, path="/")
        return r
    if (request.method not in ("GET", "HEAD", "OPTIONS") and path.startswith("/api/")
            and request.headers.get("x-media-clips") != "1"):
        return JSONResponse({"error": "Missing request header."}, status_code=403)
    try:
        # No session is honoured over a connection that isn't trusted: the page's public files only.
        user = None if untrusted else await run_in_threadpool(AU.session_user, token)
    except Exception as e:
        CM.log.error("auth: session lookup failed: %s", e)
        return JSONResponse({"error": "Sign-in is unavailable right now."}, status_code=503)
    request.state.user = user
    if AC._public(path):
        return await call_next(request)
    if _loopback_health(request, path):
        return await call_next(request)    # docker exec … curl localhost (not a proxy or tunnel on loopback)
    if user is None:
        if path in ("/admin", "/admin.html"):
            return RedirectResponse("/")
        # Images answer 404, not 401: a page full of posters with an expired
        # session would otherwise send dozens of 401s, and SWAG's fail2ban
        # (nginx-unauthorized) bans the IP for it.
        if path.startswith(("/api/poster/", "/api/thumb/")):
            return Response(status_code=404)
        # Only the API answers 401 (the page reads it to show sign-in). Any
        # other path signed out is a 404: something fetching a file without
        # the cookie (iPhone's icon fetches, 9 at once) must not
        # look like failed sign-ins to fail2ban.
        if not path.startswith("/api/"):
            return Response(status_code=404)
        # A page still open when its sign-in ended has several requests
        # refused at once, in every tab. Those carry a cookie that was real,
        # so they get a 409, which ban tools don't count (fail2ban counts 401, CrowdSec
        # also 400, 403 and 404). Any other cookie, or none, is a 401.
        try:
            was_real = await run_in_threadpool(AU.ended, token)
        except Exception as e:
            CM.log.error("auth: ended-session lookup failed: %s", e)
            was_real = False
        return JSONResponse({"error": "Sign in to continue.", "code": "signed_out"},
                            status_code=409 if was_real else 401)
    if AC._admin_path(path) and not user["admin"]:
        return JSONResponse({"error": "Not allowed."}, status_code=403)
    return await call_next(request)


def _loopback_health(request: Request, path):
    return (path == "/api/health" and request.client and request.client.host in ("127.0.0.1", "::1")
            and not any(request.headers.get(h) for h in AC._PROXY_HEADERS))


# Whisper Identify changed a show's matches: the files it cleaned again drop
# their remembered results (looked up when called).
IW._worker.on_relabel = lambda path: RO._forget_results(path)
# The routes, in a fixed order (Starlette matches in order), then the page
# below, mounted last.
app.include_router(ASI.router)
app.include_router(APL.router)
app.include_router(PV.router)
app.include_router(RO.router)
app.include_router(ACL.router)
app.include_router(ASR.router)
app.include_router(ALB.router)
app.include_router(ASY.router)
app.include_router(AIX.router)
app.include_router(ADM.router)



# ---------- the page ----------
# Mounted last: Starlette matches routes in order, so every /api/... route
# above wins and anything else falls through to static/ (index.html at /).
# Every file is "no-cache", as the page is many modules: the browser keeps its
# copy but asks each time whether it changed (a 304 when it hasn't), so after
# an update a phone never runs a new index.html with old cached modules, or
# the reverse.
app.add_middleware(_BodyLimit)     # before the sign-in guard reads anything
app.add_middleware(SM.Outermost)   # outermost: the security headers, and setup mode's answer to everything


# The build stamp: the gear shows the version, and a page older than the
# server (a phone holding an old index.html) is told apart by comparing the
# id index.html was served with to this one.
import diagnostics as _D
_ROOT = os.path.dirname(CM.STATIC_DIR)


_label = None


def _build_label():
    """The page's build label, worked out once. Without the database a
    value of this run only: pages then read Update ready after a restart."""
    global _label
    if _label is None:
        try:
            secret = AU.install_secret()
        except Exception as e:
            CM.log.warning("version: no install secret (%s); the build label lasts until the next restart", e)
            secret = os.urandom(32).hex()
        _label = _D.build_label(_ROOT, secret)
    return _label


@app.get("/api/version")
def api_version(request: Request):
    """{version, id, dev}, and built for a development build or the owner
    (/admin → Diagnostics). A release shows users its version alone."""
    b = _D.build_info(_ROOT)
    out = {"version": b["version"], "id": _build_label(), "dev": b["dev"]}
    if b["dev"] or request.state.user["admin"]:
        out["built"] = b["built"]
    return out


@app.get("/")
@app.get("/index.html")
def page_index():
    with open(os.path.join(CM.STATIC_DIR, "index.html"), encoding="utf-8") as f:
        html = f.read()
    html = VR.page(html).replace('<meta name="mc-build" content="">', f'<meta name="mc-build" content="{_build_label()}">', 1)
    return Response(html, media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-cache"})


@app.get("/manifest.json")
def page_manifest():
    m = VR.manifest()                  # a second copy's own name (APP_VARIANT)
    headers = {"Cache-Control": "no-cache"}
    if m is None:
        return FileResponse(os.path.join(CM.STATIC_DIR, "manifest.json"), media_type="application/json", headers=headers)
    return JSONResponse(m, headers=headers)


# The Home Screen icon under the other names iPhone asks for
# (apple-touch-icon-precomposed.png, apple-touch-icon-180x180.png, …): the
# one icon, rather than a miss for each.
@app.get("/apple-touch-icon{variant}.png")
def apple_touch_icon(variant: str):
    name = "apple-touch-icon.png"
    return FileResponse(os.path.join(CM.STATIC_DIR, VR.icon_path(name) or name), media_type="image/png",
                        headers={"Cache-Control": "public, max-age=86400"})


class _Static(StaticFiles):
    def lookup_path(self, path):
        return super().lookup_path(VR.icon_path(path) or path)

    def file_response(self, *args, **kwargs):
        resp = super().file_response(*args, **kwargs)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


# Compressed when the browser takes gzip: 1.07 MB of page on a
# first visit is about 0.34 MB, for installs with no proxy or one that
# doesn't compress. Only the page's files: API answers and media stay as
# they are (Starlette also never compresses images, audio or video).
app.mount("/", GZipMiddleware(_Static(directory=CM.STATIC_DIR, html=True), minimum_size=1000), name="static")
