"""Routes: sign-in, /api/me, telemetry from the page."""
from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
import auth as AU
import limits as LM
import telemetry as T
from fastapi import APIRouter
from web import common as CM
from web import access as AC


router = APIRouter()


# ---------- sign-in ----------

@router.post("/api/auth/pin")
def auth_pin_start(request: Request):
    """Start Plex sign-in: a plex.tv PIN tied to this browser by a 10-minute
    cookie. Returns the app.plex.tv URL for the page to open."""
    # A browser on an HTTPS page says so in Origin. If the app saw plain
    # HTTP anyway, a proxy in front ended HTTPS without saying so: no
    # cookie is handed out that the browser would also send unencrypted.
    if AC.transport(request) != AC.HTTPS and (request.headers.get("origin") or "").lower().startswith("https://"):
        AC.proxy_unclear_once()
        return JSONResponse({"error": AC.NEEDS_PROXY_HEADER, "code": "https_needed"}, status_code=403)
    try:
        pre, url = AU.start_pin(AC.client_ip(request))
    except AU.AuthError as e:
        return JSONResponse({"error": str(e)}, status_code=e.status)
    r = JSONResponse({"url": url})
    r.set_cookie(AU.PIN_COOKIE, pre, max_age=AU.PIN_MINUTES * 60, **AC.cookie_opts(request))
    return r


@router.get("/api/auth/pin")
def auth_pin_poll(request: Request):
    """Poll about once a second: {state: pending | expired | denied | signed_in}.
    signed_in sets the session cookie and returns the user."""
    try:
        state, detail = AU.poll_pin(request.cookies.get(AU.PIN_COOKIE), AC.client_ip(request),
                                    request.headers.get("user-agent"))
    except AU.AuthError as e:
        return JSONResponse({"error": str(e)}, status_code=e.status)
    if state == "pending":
        return {"state": state}
    if state != "signed_in":
        r = JSONResponse({"state": state, "error": detail})
        r.delete_cookie(AU.PIN_COOKIE, path="/")
        return r
    session, user = detail
    r = JSONResponse({"state": state, "user": _me_view(user)})
    r.delete_cookie(AU.PIN_COOKIE, path="/")
    r.set_cookie(AU.SESSION_COOKIE, session, max_age=AU.SESSION_DAYS * 86400, **AC.cookie_opts(request))
    return r


@router.post("/api/auth/logout")
def auth_logout(request: Request):
    AU.end_session(request.cookies.get(AU.SESSION_COOKIE))
    r = JSONResponse({"ok": True})
    r.delete_cookie(AU.SESSION_COOKIE, path="/")
    return r


@router.get("/api/auth/me")
def auth_me(request: Request):
    """What the page asks as it opens: who is signed in, or that nobody is.
    Always 200. A signed-out page load is not a failed sign-in, and a 401
    for each one is what a proxy's fail2ban counts (SWAG's
    nginx-unauthorized): a few reloads of the sign-in screen could ban the
    owner's own address. /api/me, behind the sign-in, stays for everything
    else."""
    user = getattr(request.state, "user", None)
    if not user:
        return {"signed_in": False}
    return {"signed_in": True, **_me_view(user)}


def _me_view(user):
    return {"id": user["id"], "username": user["username"], "thumb": user["thumb"],
            "admin": user["admin"], "limits": LM.effective(str(user["id"])),
            "server": CM.SERVER_NAME,                                     # the connected server's name in UI text
            "usage": T.usage_on(), "errors": T.errors_on()}           # what the page sends (telemetry.py)


@router.get("/api/me")
def me(request: Request):
    """Who is signed in, with their limits (the page's avatar menu)."""
    return _me_view(request.state.user)


@router.post("/api/telemetry")
async def telemetry(request: Request):
    """Usage events and phone-side errors from the page (telemetry.py).
    Sent in batches; anything over the size or rate caps is dropped."""
    try:            # size: _BodyLimit (256 KB here), counted as it arrives
        batch = await request.json()
    except ValueError:
        return JSONResponse({"error": "Not JSON."}, status_code=400)
    if not isinstance(batch, dict):
        return JSONResponse({"error": "Not a batch."}, status_code=400)
    got = await run_in_threadpool(T.ingest, AC.account(request), batch, request.headers.get("user-agent"))
    return {**got, "usage": T.usage_on(), "errors": T.errors_on()}
