"""Routes: users and limits, settings, diagnostics, problems, usage, the /admin page."""
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from fastapi import Path, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field, field_validator
import auth as AU
import clipper as c
import diagnostics as D
import index_db as IX
import settings as S
import limits as LM
import telemetry as T
from fastapi import APIRouter
from web import common as CM
from web import indexwork as IW
from web import jobs as JB
from web import api_system as ASY


router = APIRouter()


# ---------- admin: users and their limits ----------

class UserLimits(BaseModel):
    # 0 = Unlimited (length, clips held) / Never ask (confirm).
    max_height: int | None = None
    max_clip_seconds: int | None = Field(None, ge=0, le=7200)
    confirm_above_seconds: int | None = Field(None, ge=0, le=7200)
    max_temp_clips: int | None = Field(None, ge=0, le=100)

    @field_validator("max_height")
    @classmethod
    def _height(cls, v):
        if v is not None and v not in c.HEIGHTS:
            raise ValueError(f"resolution must be one of {', '.join(map(str, sorted(c.HEIGHTS)))}")
        return v


class UserUpdate(BaseModel):
    blocked: bool | None = None
    limits: UserLimits | None = None
    clear: list[str] | None = None     # limit keys back to the default limits
    reset: bool = False                # Reset to default limits: every override dropped


def _auth_error(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except AU.AuthError as e:
        raise c.ClipError(str(e), status=e.status) from e


def _limit_defaults():
    return {"max_height": S.get("default_max_height"), "max_clip_seconds": S.get("default_max_clip_seconds"),
            "confirm_above_seconds": S.get("default_confirm_above_seconds"), "max_jobs": S.MANAGED_MAX_JOBS,
            "max_temp_clips": S.get("default_max_temp_clips")}


@router.get("/api/admin/users")
def admin_users():
    """User management: the owner first ("Server owner"), then everyone who has
    signed in. limits: their own overrides (null = the default); effective:
    what applies now; source: "own", "default", or null (the owner with no
    limits)."""
    users = AU.list_users()
    owner_ids = {c.OWNER_PLEX_ID}
    owner = next((u for u in users if u["id"] in owner_ids), None)
    users = [u for u in users if u["id"] not in owner_ids]
    if owner is None:
        try:
            ov = AU.user_limits(c.OWNER_PLEX_ID)
        except Exception:
            ov = {}
        owner = {"id": c.OWNER_PLEX_ID, "username": "owner", "thumb": None, "blocked": False, "admin": True,
                 "first_seen": None, "last_seen": None, "last_check": None, "sessions": 0,
                 "limits": {k: ov.get(k) for k in AU.LIMIT_KEYS}}
    owner["admin"] = True
    owner["limits"] = {k: owner["limits"].get(k) for k in AU.OWNER_KEYS}
    owner["base"] = LM.owner_base()        # what an unset row on the owner's own row means
    for u in [owner] + users:
        u["effective"] = LM.effective(u["id"])
        u["source"] = u["effective"].get("source")
        u["active_jobs"] = JB._jobs.active(u["id"])
        u["held"] = JB._jobs.held(u["id"])
    return {"owner": owner, "users": users, "defaults": _limit_defaults(),
            "apply_to_owner": bool(S.get("apply_to_owner")), "server": CM.SERVER_NAME}


@router.put("/api/admin/users/{plex_id}")
def admin_user_update(plex_id: str = Path(pattern=r"^\d{1,12}$"), req: UserUpdate = None):
    req = req or UserUpdate()
    limits = None
    if req.limits is not None or req.clear:
        limits = {k: v for k, v in (req.limits.model_dump() if req.limits else {}).items() if v is not None}
        for k in [k for k in req.clear or [] if k != "max_jobs"]:   # an older /admin page may send it
            if k not in AU.LIMIT_KEYS:
                raise c.ClipError(f"unknown limit {k}")
            limits[k] = None
    if AU.is_owner(plex_id):
        plex_id = str(c.OWNER_PLEX_ID)    # the owner's limits live under one ID (limits._owner_own)
    _auth_error(AU.update_user, plex_id, blocked=req.blocked, limits=limits, reset=req.reset)
    CM.log.info("admin: user %s updated (%s)", plex_id, req.model_dump(exclude_none=True))
    return admin_users()


@router.post("/api/admin/users/{plex_id}/signout")
def admin_user_signout(plex_id: str = Path(pattern=r"^\d{1,12}$")):
    n = AU.end_user_sessions(plex_id)
    CM.log.info("admin: signed out %d session(s) of user %s", n, plex_id)
    return admin_users()


# ---------- admin settings ----------
# Admin only: the sign-in guard refuses /admin and /api/admin/* for anyone
# but the owner (403); a reverse proxy can put its own sign-in (Authelia) in
# front of them as well.

class SettingsUpdate(BaseModel):
    values: dict[str, float | str | None]   # str: Clip filename


@router.get("/api/admin/settings")
def admin_settings():
    return S.describe()


@router.put("/api/admin/settings")
def admin_settings_save(req: SettingsUpdate):
    try:
        S.update(req.values)
    except S.SettingsError as e:
        raise c.ClipError(str(e)) from e
    if "temp_clip_expiry_hours" in req.values:
        JB._sweep_now.set()   # a shorter expiry applies now, not after the old interval
    return S.describe()


# ---------- Diagnostics export (/admin → Diagnostics) ----------

def _owner_ids():
    return {c.OWNER_PLEX_ID}


@router.get("/api/admin/diagnostics/error/{fp}")
def admin_diag_error(fp: str = Path(pattern=r"^[0-9a-f]{12}$")):
    """Copy for bug report: one error group as scrubbed text."""
    try:
        people = [(u["id"], u["username"]) for u in AU.list_users()]
    except Exception:
        people = []
    t = D.error_text(fp, _owner_ids(), people=people, hosts=_diag_hosts())
    if t is None:
        raise c.ClipError("no reports with that fingerprint", status=404)
    return Response(t, media_type="text/plain; charset=utf-8")


@router.get("/api/admin/diagnostics")
def admin_diag_file():
    """The Diagnostics file: version, hardware checks, settings (no secrets:
    those stay in .env), background tasks, open errors, the last 200 log
    lines; Plex tokens, IPs, emails and accounts removed (diagnostics.scrub).
    Each part is read on its own: one failing writes its error in the file
    instead of failing the download."""
    def part(fn, dflt):
        try:
            return fn()
        except Exception as e:
            CM.log.warning("diagnostics: %s", e)
            return dflt(f"{type(e).__name__}: {e}")

    def hw():
        h = ASY._hw_view()
        return {"Decoding": h["decode"], "Encoding": h["encode"],
                "Hardware acceleration": {"ok": True, "detail": "on" if h["on"] else "off"}}
    hardware = part(hw, lambda e: {"Hardware checks": {"ok": False, "detail": e}})
    for name, fn in (("ffmpeg", ASY._ffmpeg), ("Settings database", S.writable), ("Dialogue index", IX.describe)):
        hardware[name] = ASY._run_check(fn)
    settings = part(lambda: {x["label"]: x["value"] for x in S.describe()["settings"]}, lambda e: {"Settings": f"unreadable ({e})"})
    errs = part(lambda: [r["fingerprint"] for r in T.problems("open")["rows"]], lambda e: [])
    worker = part(lambda: D.summary(IW._worker.view()), lambda e: {"Background tasks": f"unreadable ({e})"})
    people = part(lambda: [(u["id"], u["username"]) for u in AU.list_users()], lambda e: [])
    text = D.report(D.version_line(os.path.dirname(CM.STATIC_DIR)), hardware, settings, worker, errs,
                    os.path.join(S.CONFIG_DIR, "logs", "media-clips.log"), _owner_ids(), people=people,
                    hosts=_diag_hosts())
    name = f"media-clips-diagnostics-{time.strftime('%Y%m%d-%H%M')}.txt"
    return Response(text, media_type="text/plain; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


def _diag_hosts():
    """The server's own host names (Plex, Tautulli, this app's): removed from the file."""
    out = set()
    for u in (getattr(c, "PLEX_URL", ""), getattr(c, "TAUTULLI_URL", ""), os.environ.get("PUBLIC_URL", "")):
        h = urllib.parse.urlparse(u or "").hostname
        if h:
            out.add(h)
    return out


# ---------- Problems and Usage (telemetry.py) ----------

def _names(accounts):
    names = AU.usernames(accounts)
    return {a: names.get(a, a) for a in accounts}


@router.get("/api/admin/problems")
def admin_problems(state: str = Query("open", pattern="^(open|resolved|all)$")):
    d = T.problems(state)
    names = _names({a for r in d["rows"] for a in r["accounts"]})
    for r in d["rows"]:
        r["users"] = [names[a] for a in r["accounts"]]
    return {**d, "on": T.errors_on(), "keep_days": S.ERROR_KEEP_DAYS}


@router.get("/api/admin/problems/{fp}")
def admin_problem(fp: str = Path(pattern=r"^[0-9a-f]{12}$")):
    rows = T.problem(fp)
    if not rows:
        raise c.ClipError("no reports with that fingerprint", status=404)
    names = _names({r["account"] for r in rows if r["account"]})
    for r in rows:
        r["user"] = names.get(r["account"]) if r["account"] else None
    return {"rows": rows}


class ProblemAction(BaseModel):
    action: str = Field(pattern="^(resolve|reopen|delete)$")


@router.post("/api/admin/problems/{fp}")
def admin_problem_act(req: ProblemAction, fp: str = Path(pattern=r"^[0-9a-f]{12}$"),
                      state: str = Query("open", pattern="^(open|resolved|all)$")):
    T.act(fp, req.action)
    return admin_problems(state)


@router.get("/api/admin/usage")
def admin_usage(days: int = Query(7, ge=1, le=365), who: str | None = Query(None, pattern=r"^\d{1,12}$")):
    d = T.usage(days, who)
    names = _names({p["account"] for p in d["people"]})
    for p in d["people"]:
        p["user"] = names.get(p["account"])
    return {**d, "on": T.usage_on(), "keep_days": S.USAGE_KEEP_DAYS}


@router.get("/api/admin/usage/{who}")
def admin_usage_person(who: str = Path(pattern=r"^\d{1,12}$")):
    return {"user": _names({who})[who], "steps": T.recent(who)}


@router.get("/admin", include_in_schema=False)
def admin_page():
    return FileResponse(os.path.join(CM.STATIC_DIR, "admin.html"),
                        headers={"Cache-Control": "no-cache"})
