"""limits.py - what one account may do.

    L = effective(acct, test)  # {"admin", "max_height", "max_clip_seconds", "confirm_above_seconds", "max_jobs", "max_temp_clips", "vault"}
    check(acct, length, height, active_jobs, held=0, test=None)   # raises clipper.ClipError with the reason

The server owner (OWNER_PLEX_ID) has
no limits unless Apply to owner is on (the default limits) or they set
limits of their own in User management: resolution, length, confirm and
the held-clip cap, never the job cap. The owner's Dev panel test values
win while it's on (test: {"max_clip_seconds", "confirm_above_seconds"}).
Every other user gets the default limits from settings.py, overridden per
user from /admin's User management (auth.user_limits; 0 = Unlimited /
Never ask), and one export at a time.
Enforced here, on the server; the page only mirrors these values (the
resolution picker, Export's length cap).
"""
import time

import auth as AU
import clipper as c
import settings as S

HEIGHTS = sorted(c.HEIGHTS)


def snap_height(h):
    """The highest offered resolution at or below h (480 at least)."""
    ok = [x for x in HEIGHTS if x <= int(h or 0)]
    return ok[-1] if ok else HEIGHTS[0]


def is_admin(acct):
    """The server owner (OWNER_PLEX_ID)."""
    return str(acct) == c.OWNER_PLEX_ID


def _defaults():
    return {"max_height": S.get("default_max_height"), "max_clip_seconds": S.get("default_max_clip_seconds"),
            "confirm_above_seconds": S.get("default_confirm_above_seconds"), "max_temp_clips": S.get("default_max_temp_clips")}


NO_LIMITS = {"max_height": HEIGHTS[-1], "max_clip_seconds": 0, "confirm_above_seconds": 0, "max_temp_clips": 0}


def _owner_own():
    """The owner's own limits (their row in User management)."""
    try:
        return {k: v for k, v in AU.user_limits(c.OWNER_PLEX_ID).items() if k in AU.OWNER_KEYS}
    except Exception:
        return {}


def owner_base():
    """What an owner's limit not set on their row falls back to: the default
    limits with Apply to owner on, else no limit (one own limit must not
    pull in the defaults for the rest)."""
    return {k: v for k, v in _defaults().items() if k in AU.OWNER_KEYS} if S.get("apply_to_owner") else dict(NO_LIMITS)


def owner_source(acct=None):
    """Where the owner's limits come from: "own" (their row in User
    management), "default" (Apply to owner), or None (no limits)."""
    if _owner_own():
        return "own"
    return "default" if S.get("apply_to_owner") else None


def effective(acct, test=None):
    if is_admin(acct):
        # No limits unless Apply to owner is on or the owner set limits of
        # their own: then all four, the temporary-clip cap too (the switch
        # says "default limits", so the cap has to apply). Never the job
        # cap; the vault stays. The Dev panel's test values win, each
        # on its own.
        t = test or {}
        L = {"admin": True, "max_height": HEIGHTS[-1], "max_clip_seconds": 0, "confirm_above_seconds": 0,
             "max_jobs": 0, "max_temp_clips": 0, "vault": c.vault_on(), "source": owner_source(acct)}
        if L["source"]:
            o, b = _owner_own(), owner_base()
            L.update(max_height=snap_height(o.get("max_height", b["max_height"])),
                     max_clip_seconds=int(o.get("max_clip_seconds", b["max_clip_seconds"]) or 0),
                     confirm_above_seconds=int(o.get("confirm_above_seconds", b["confirm_above_seconds"]) or 0),
                     max_temp_clips=int(o.get("max_temp_clips", b["max_temp_clips"]) or 0))
        for k in ("max_clip_seconds", "confirm_above_seconds"):
            if t.get(k) is not None:
                L[k] = int(t[k] or 0)
        return L
    try:
        o = AU.user_limits(acct)
    except Exception:
        # Overrides unreadable: the strictest values, never the looser default.
        o = {"max_height": HEIGHTS[0], "max_clip_seconds": 60, "confirm_above_seconds": 0, "max_temp_clips": 1}
    d = _defaults()
    return {"admin": False,
            "max_height": snap_height(o.get("max_height", d["max_height"])),
            "max_clip_seconds": o.get("max_clip_seconds", d["max_clip_seconds"]) or 0,
            "confirm_above_seconds": o.get("confirm_above_seconds", d["confirm_above_seconds"]),
            "max_jobs": S.MANAGED_MAX_JOBS,
            "max_temp_clips": o.get("max_temp_clips", d["max_temp_clips"]),
            "vault": False,
            "source": "own" if o else "default"}


def fmt_left(epoch):
    """Time until epoch as the page's fmtLeft words: `2 h`, `14 min`, `under a minute`."""
    s = epoch - time.time()
    if s >= 3600:
        return f"{int(s // 3600)} h"
    if s >= 60:
        return f"{int(s // 60)} min"
    return "under a minute"


def held_text(cap, next_free=None):
    """The temporary-clip cap's line, on the Clip screen and in the refusal.
    No "delete one": users don't manage their temporary clips, they wait."""
    head = f"Temporary clip limit reached ({cap})."
    return f"{head} The oldest expires in {fmt_left(next_free)}." if next_free else head


def held_error(cap, next_free=None):
    return c.ClipError(held_text(cap, next_free), status=429)


def check(acct, length, height, active_jobs, held=0, L=None, test=None, next_free=None):
    """Refuse an export over this account's limits (403, or 429 for the job
    and held-clip caps). held: temporary clips on disk plus exports queued
    or encoding (Jobs.held)."""
    L = L or effective(acct, test)
    if L["max_clip_seconds"] and length > L["max_clip_seconds"] + 1e-6:
        raise c.ClipError(f"Clips are limited to {c.short_time(L['max_clip_seconds'])} for your account.", status=403)
    if int(height) > L["max_height"]:
        raise c.ClipError(f"Resolution is limited to {L['max_height']}p for your account.", status=403)
    if L["max_jobs"] and active_jobs >= L["max_jobs"]:
        raise c.ClipError("Wait for your current export to finish." if L["max_jobs"] == 1
                          else f"Wait for one of your {active_jobs} exports to finish.", status=429)
    if L.get("max_temp_clips") and held >= L["max_temp_clips"]:
        raise held_error(L["max_temp_clips"], next_free)
    return L
