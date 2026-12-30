"""The dialogue index's one background worker, and its start-up jobs."""
import time
import clipper as c
import index_db as IX
import servers as MS
import worker as WK
from web import common as CM
from web import plex as PX


# ---------- dialogue index: the background worker (/admin) ----------
# worker.py reads library files into the index in the scope chosen here:
# Off (default; only opened Clip screens are read), one show, one library
# folder, or Everything (only after an estimate of Everything). Stop takes
# effect after the current file. Admin only, like the settings.

_worker = WK.Worker(WK.PlexSource(lambda path: PX._plex_json(path)))


STARTUP_TRIES = 6        # Tautulli is often still starting when the stack comes up
STARTUP_WAIT = 30        # seconds between tries


def _startup_checks(sleep=time.sleep):
    """The start-up log's checks, in their own thread: Tautulli, then the
    library folders (whatever Tautulli's answer)."""
    _tautulli_startup_check(sleep)
    _media_folders_check()


def _tautulli_startup_check(sleep=time.sleep):
    """Tautulli is optional. Set up, say plainly in the log what's wrong with it,
    at start, rather than leaving it to the first History load. And one
    warning when OWNER_PLEX_ID isn't one of its users: the app runs, but
    nobody is the owner (no /admin, no vault) until the ID is put right.
    Never a stop. While Tautulli can't be reached the check tries again
    for a few minutes, then gives up without the warning."""
    if not MS.tracker():
        CM.log.info("tautulli: not set up; History comes from Plex")
        e = c.tautulli_check()
        if e:
            CM.log.warning("%s", e)
        return
    for attempt in range(STARTUP_TRIES):
        e = c.tautulli_check()
        if e is None:
            CM.log.info("tautulli: ok at %s", MS.CFG.TAUTULLI_URL)
            return
        if e.reason == "bad_user":
            CM.log.warning("OWNER_PLEX_ID %s isn't a user on this Tautulli. Nobody will have /admin until it's the "
                           "server owner's Plex account ID (open yourself in Tautulli → Users; the number after user_id= in the address).", c.OWNER_PLEX_ID)
            return
        if attempt == 0:
            CM.log.error("tautulli: %s History needs it while it's set up.", e)
        if attempt + 1 < STARTUP_TRIES:
            sleep(STARTUP_WAIT)
    CM.log.info("tautulli: still not answering; the owner ID wasn't checked against its users")


def _media_folders_check():
    """One warning line per library folder the container can't clip from,
    at start (the same list as /admin's warning)."""
    try:
        bad = c.unmounted_folders()
    except Exception as e:
        CM.log.warning("media folders: can't read the media server's libraries (%s)", e)
        return
    try:
        c.media_roots()     # the allowlist read now, so log scrubbing knows the folders from the start
    except c.ClipError:
        pass
    for title, folder, why in bad:
        CM.log.warning("media folders: %s · %s is %s. No clips from it until it's mounted under "
                       "volumes in compose, at the same path the media server uses.", title, folder, why)


LABEL_NOW = 200     # unnamed gap rows the gaps call names itself (4 media server calls)


def _label_fetch(keys):
    return PX._md_list("/library/metadata/" + ",".join(keys))


def _label_backfill():
    """Name the index's files rows that have no title yet (written by an older
    index schema; worker.backfill_labels), once at start; a failed media
    server call tries again in 5 minutes."""
    for attempt in range(12):
        con = None
        try:
            con = IX.open_index()
            n = WK.backfill_labels(con, _label_fetch)
            if n:
                CM.log.info("index: named %d file row(s) for /admin's gaps", n)
            return
        except Exception as e:
            CM.log.warning("index: naming file rows: %s (try %d)", e, attempt + 1)
        finally:
            if con is not None:
                con.close()
        time.sleep(300)
