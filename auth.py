"""auth.py - Plex sign-in, users and sessions.

Sign-in is Plex's PIN flow, as Seerr does it: the page asks for a PIN, the
user approves it on app.plex.tv, the page polls until the PIN carries a
token. That token is used once to read the account and check it can see
this server, then dropped: no user's Plex token is ever stored, logged or
sent to the page.

    import auth as AU
    AU.session_user(token)            # cookie value -> user dict, or None
    AU.start_pin(ip)                  # -> (pre-auth token, auth URL)
    AU.poll_pin(pre_token)            # -> ("pending"|"denied"|"expired"|"signed_in", detail)

Storage: users, sessions and open PINs live in /config/media-clips.db next
to the settings, as PRAGMA user_version migrations (this module owns that
number for the file). Session IDs and pre-auth tokens are stored hashed.

Sign-in is always on: no setting turns it off. Every request needs a Plex
session except the public paths in web/access.py. An AUTH_MODE left in the
environment from an older version is ignored (one log line at start).
"""
import hashlib
import json
import logging
import os
import secrets
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import clipper as c
import settings as S

log = logging.getLogger("uvicorn.error")

DB_PATH = S.DB_PATH
PRODUCT = "Media Clips"
SESSION_COOKIE = "mc_session"
PIN_COOKIE = "mc_pin"
SESSION_DAYS = 30             # a session ends this long after sign-in: the cookie's own lifetime, held on the server too
PIN_MINUTES = 10
PINS_PER_IP = 10              # PINs one IP may open in PIN_MINUTES
TOUCH_SECONDS = 600           # write a session's last_seen at most this often

MIGRATIONS = [
    # 1: users, sessions and PINs waiting for approval
    """
    CREATE TABLE users (
        plex_id     TEXT PRIMARY KEY,
        username    TEXT NOT NULL,
        thumb       TEXT,
        blocked     INTEGER NOT NULL DEFAULT 0,
        first_seen  REAL NOT NULL,
        last_seen   REAL NOT NULL,
        last_check  REAL
    );
    CREATE TABLE sessions (
        id_hash     TEXT PRIMARY KEY,
        plex_id     TEXT NOT NULL REFERENCES users(plex_id) ON DELETE CASCADE,
        created     REAL NOT NULL,
        last_seen   REAL NOT NULL,
        ip          TEXT,
        user_agent  TEXT
    );
    CREATE INDEX sessions_user ON sessions(plex_id);
    CREATE TABLE pins (
        pre_hash    TEXT PRIMARY KEY,
        pin_id      INTEGER NOT NULL,
        code        TEXT NOT NULL,
        ip          TEXT,
        created     REAL NOT NULL
    );
    CREATE INDEX pins_ip ON pins(ip, created);
    """,
    # 2: per-user limit overrides. NULL = the default limits' value.
    """
    CREATE TABLE user_limits (
        plex_id               TEXT PRIMARY KEY REFERENCES users(plex_id) ON DELETE CASCADE,
        max_height            INTEGER,
        max_clip_seconds      INTEGER,
        confirm_above_seconds INTEGER,
        max_temp_clips        INTEGER,
        updated               REAL NOT NULL
    )
    """,
]
# Every session that ends, however it ends, leaves its hash here for as long
# as a browser may still hold the cookie (ended()). Outside the numbered
# migrations: an older version of the app runs on the same file unharmed.
ENDED = (
    "CREATE TABLE IF NOT EXISTS ended_sessions (id_hash TEXT PRIMARY KEY, at REAL NOT NULL)",
    f"""CREATE TRIGGER IF NOT EXISTS session_ended AFTER DELETE ON sessions BEGIN
        DELETE FROM ended_sessions WHERE at < CAST(strftime('%s', 'now') AS REAL) - {SESSION_DAYS * 86400};
        INSERT OR REPLACE INTO ended_sessions(id_hash, at) VALUES (OLD.id_hash, CAST(strftime('%s', 'now') AS REAL));
    END""",
)
_lock = threading.Lock()
_ready = False
_touched = {}                 # id_hash -> last time last_seen was written
_machine_id = None


class AuthError(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


def old_setting_note():
    """The line to log at start when AUTH_MODE is still in the environment, else None."""
    if os.environ.get("AUTH_MODE") is not None:
        return "AUTH_MODE is ignored: sign-in is always on."
    return None


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _connect():
    """Open the database, applying any migrations once per process."""
    global _ready
    con = sqlite3.connect(DB_PATH, timeout=5)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    if not _ready:
        with _lock:
            if not _ready:
                _migrate(con)
                _ready = True
    return con


def _migrate(con):
    have = con.execute("PRAGMA user_version").fetchone()[0]
    if have > len(MIGRATIONS):
        raise RuntimeError(f"{DB_PATH} is schema {have}, newer than this app ({len(MIGRATIONS)})")
    con.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    for n in range(have, len(MIGRATIONS)):
        try:
            con.execute("BEGIN")
            for stmt in MIGRATIONS[n].split(";"):
                if stmt.strip():
                    con.execute(stmt)
            con.execute(f"PRAGMA user_version = {n + 1}")
            con.execute("COMMIT")
            log.info("auth: database schema %d", n + 1)
        except Exception:
            if con.in_transaction:          # a full disk can end it first
                con.execute("ROLLBACK")
            raise
    for stmt in ENDED:
        con.execute(stmt)
    con.commit()


def client_id():
    """The fixed X-Plex-Client-Identifier, made once and kept in meta."""
    con = _connect()
    try:
        row = con.execute("SELECT value FROM meta WHERE key='plex_client_id'").fetchone()
        if row:
            return row[0]
        cid = "media-clips-" + secrets.token_hex(12)
        con.execute("INSERT INTO meta(key, value) VALUES('plex_client_id', ?)", (cid,))
        con.commit()
        return cid
    finally:
        con.close()


def install_secret():
    """A random value of this install, made once and kept in meta. Never
    sent anywhere: a key for labels that must not be guessable (the page's
    build label, diagnostics.build_label)."""
    con = _connect()
    try:
        row = con.execute("SELECT value FROM meta WHERE key='install_secret'").fetchone()
        if row:
            return row[0]
        s = secrets.token_hex(32)
        con.execute("INSERT OR IGNORE INTO meta(key, value) VALUES('install_secret', ?)", (s,))
        con.commit()
        return con.execute("SELECT value FROM meta WHERE key='install_secret'").fetchone()[0]
    finally:
        con.close()


# ---------- plex.tv ----------

def _plex_tv(path, method="GET", token=None, data=None):
    headers = {"Accept": "application/json", "X-Plex-Product": PRODUCT,
               "X-Plex-Client-Identifier": client_id()}
    if token:
        headers["X-Plex-Token"] = token
    body = urllib.parse.urlencode(data).encode() if data else None
    req = urllib.request.Request("https://plex.tv" + path, method=method, headers=headers, data=body)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        log.warning("plex.tv %s %s -> %s", method, path.split("?")[0], e.code)
        raise AuthError("Plex didn't answer. Try again.", status=502)
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        log.warning("plex.tv %s %s: %s", method, path.split("?")[0], e)
        raise AuthError("Can't reach Plex. Try again.", status=502)


def machine_id():
    """This server's machineIdentifier (cached; it never changes)."""
    global _machine_id
    if _machine_id is None:
        req = urllib.request.Request(f"{c.PLEX_URL}/identity", headers={
            "X-Plex-Token": c.PLEX_TOKEN, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                _machine_id = json.load(r)["MediaContainer"]["machineIdentifier"]
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.warning("auth: can't read the media server's identity at %s: %s", c.PLEX_URL, e)
            raise AuthError("Can't reach the media server. Try again.", status=502)
    return _machine_id


def _has_access(token, owner=False):
    """The account's own plex.tv resources list this server. Works for
    users who haven't watched anything yet (Tautulli wouldn't). owner: the
    entry must also not be marked as someone else's server (owned false),
    so an OWNER_PLEX_ID mistyped as another account's ID can't sign in as
    the owner."""
    mine = machine_id()
    res = _plex_tv("/api/v2/resources?includeHttps=1", token=token) or []
    for r in res:
        if r.get("clientIdentifier") == mine:
            return not (owner and r.get("owned") in (False, 0, "0", "false"))
    return False


# ---------- PIN flow ----------

def start_pin(ip):
    """Create a plex.tv PIN for this browser. Returns (pre_token, auth URL);
    the caller sets pre_token as the short-lived PIN cookie."""
    now = time.time()
    con = _connect()
    try:
        con.execute("DELETE FROM pins WHERE created < ?", (now - PIN_MINUTES * 60,))
        n = con.execute("SELECT COUNT(*) FROM pins WHERE ip = ?", (ip,)).fetchone()[0]
        con.commit()
        if n >= PINS_PER_IP:
            raise AuthError("Too many sign-in attempts. Wait a few minutes.", status=429)
        pin = _plex_tv("/api/v2/pins", "POST", data={"strong": "true"})
        if not pin or "id" not in pin:
            raise AuthError("Plex didn't answer. Try again.", status=502)
        pre = secrets.token_urlsafe(32)
        con.execute("INSERT INTO pins(pre_hash, pin_id, code, ip, created) VALUES(?,?,?,?,?)",
                    (_hash(pre), pin["id"], pin["code"], ip, now))
        con.commit()
    finally:
        con.close()
    url = "https://app.plex.tv/auth#?" + urllib.parse.urlencode(
        {"clientID": client_id(), "code": pin["code"], "context[device][product]": PRODUCT})
    return pre, url


def poll_pin(pre, ip=None, user_agent=None):
    """Check the PIN tied to this browser. Returns (state, detail):
    pending, expired, denied (detail = message) or signed_in (detail =
    (session token, user))."""
    now = time.time()
    con = _connect()
    try:
        row = con.execute("SELECT * FROM pins WHERE pre_hash = ?", (_hash(pre or ""),)).fetchone()
        if not row or row["created"] < now - PIN_MINUTES * 60:
            return "expired", "Sign-in timed out. Try again."
        pin = _plex_tv(f"/api/v2/pins/{row['pin_id']}")
        token = (pin or {}).get("authToken")
        if not pin:
            con.execute("DELETE FROM pins WHERE pre_hash = ?", (row["pre_hash"],))
            con.commit()
            return "expired", "Sign-in timed out. Try again."
        if not token:
            return "pending", None
        # Everyone's access check needs this server's own ID. Asked for
        # before the PIN is used up, so with the media server down the same
        # approval still signs in once it's back (AuthError: 502, try again).
        machine_id()
        # Claimed: the PIN is used up whatever happens next.
        con.execute("DELETE FROM pins WHERE pre_hash = ?", (row["pre_hash"],))
        con.commit()
        acct = _plex_tv("/api/v2/user", token=token)
        if not acct or not acct.get("id"):
            return "denied", "Plex didn't say who signed in. Try again."
        plex_id = str(acct["id"])
        name = acct.get("username") or acct.get("title") or "Plex user"
        is_owner_id = plex_id == c.OWNER_PLEX_ID
        if not _has_access(token, owner=is_owner_id):
            if is_owner_id:
                log.warning("auth: %s (%s) is OWNER_PLEX_ID, but plex.tv doesn't list this server as that "
                            "account's own. Check OWNER_PLEX_ID (Tautulli → Users → the server owner's row → User ID).",
                            name, plex_id)
            else:
                log.info("auth: %s (%s) has no access to this server", name, plex_id)
            return "denied", "This Plex account doesn't have access to this server."
        token = None    # never kept
        user = con.execute("SELECT * FROM users WHERE plex_id = ?", (plex_id,)).fetchone()
        if user and user["blocked"]:
            log.info("auth: blocked user %s (%s) tried to sign in", name, plex_id)
            return "denied", "This account is blocked from Media Clips."
        if user:
            con.execute("UPDATE users SET username=?, thumb=?, last_seen=?, last_check=? WHERE plex_id=?",
                        (name, acct.get("thumb"), now, now, plex_id))
        else:
            con.execute("INSERT INTO users(plex_id, username, thumb, first_seen, last_seen, last_check) "
                        "VALUES(?,?,?,?,?,?)", (plex_id, name, acct.get("thumb"), now, now, now))
        session = secrets.token_urlsafe(32)
        con.execute("INSERT INTO sessions(id_hash, plex_id, created, last_seen, ip, user_agent) "
                    "VALUES(?,?,?,?,?,?)", (_hash(session), plex_id, now, now, ip, (user_agent or "")[:300]))
        con.commit()
        log.info("auth: %s (%s) signed in", name, plex_id)
        return "signed_in", (session, _user_view(con, plex_id))
    finally:
        con.close()


# ---------- sessions ----------

def _user_view(con, plex_id):
    u = con.execute("SELECT plex_id, username, thumb, blocked FROM users WHERE plex_id = ?",
                    (plex_id,)).fetchone()
    if not u:
        return None
    return {"id": u["plex_id"], "username": u["username"], "thumb": u["thumb"],
            "admin": u["plex_id"] == c.OWNER_PLEX_ID, "blocked": bool(u["blocked"])}


def session_user(token):
    """Cookie value -> the signed-in user, or None. A session ends
    SESSION_DAYS after sign-in whether or not it's in use (the browser
    drops its cookie then too, so a copied one can't outlive it); a blocked
    user or an ended session gets None."""
    if not token:
        return None
    h, now = _hash(token), time.time()
    con = _connect()
    try:
        row = con.execute("SELECT plex_id, created, last_seen FROM sessions WHERE id_hash = ?", (h,)).fetchone()
        if not row:
            return None
        if min(row["created"], row["last_seen"]) < now - SESSION_DAYS * 86400:
            con.execute("DELETE FROM sessions WHERE id_hash = ?", (h,))
            con.commit()
            return None
        user = _user_view(con, row["plex_id"])
        if not user or user["blocked"]:
            return None
        if now - _touched.get(h, 0) > TOUCH_SECONDS:
            _touched[h] = now
            con.execute("UPDATE sessions SET last_seen = ? WHERE id_hash = ?", (now, h))
            con.execute("UPDATE users SET last_seen = ? WHERE plex_id = ?", (now, row["plex_id"]))
            con.commit()
        return user
    finally:
        con.close()


def end_session(token):
    """End the session a cookie value names. True when there was one."""
    if not token:
        return False
    h = _hash(token)
    _touched.pop(h, None)
    con = _connect()
    try:
        n = con.execute("DELETE FROM sessions WHERE id_hash = ?", (h,)).rowcount
        con.commit()
        return bool(n)
    finally:
        con.close()


def ended(token):
    """Whether a cookie value names a session that was real and has ended
    (signed out, by the owner too, blocked or run out). Grants nothing: it
    only tells a browser left open from someone guessing."""
    if not token:
        return False
    con = _connect()
    try:
        return con.execute("SELECT 1 FROM ended_sessions WHERE id_hash = ? AND at > ?",
                           (_hash(token), time.time() - SESSION_DAYS * 86400)).fetchone() is not None
    finally:
        con.close()


def usernames(ids):
    """{plex id: username} for the given IDs (reports and other admin lists)."""
    ids = [str(i) for i in ids if i]
    if not ids:
        return {}
    try:
        con = _connect()
        try:
            rows = con.execute(f"SELECT plex_id, username FROM users WHERE plex_id IN ({','.join('?' * len(ids))})",
                               ids).fetchall()
            out = {r["plex_id"]: r["username"] for r in rows}
        finally:
            con.close()
    except sqlite3.Error as e:
        log.warning("auth: usernames: %s", e)
        out = {}
    if c.OWNER_PLEX_ID in ids and c.OWNER_PLEX_ID not in out:
        out[c.OWNER_PLEX_ID] = "admin"
    return out


# ---------- daily access re-check ----------

RECHECK_SECONDS = 24 * 3600
RECHECK_GRACE = 2 * 24 * 3600       # accounts first seen this recently aren't signed out


def recheck(shared_ids):
    """Signs out everyone (not the admin) whose account isn't in shared_ids,
    the server's own list of who it's shared with (Tautulli get_users).
    Not a block: if they're shared with again, they can sign in again (the
    sign-in checks access itself). Returns the IDs signed out. An empty
    list is refused: a broken lookup must not sign everyone out."""
    shared = {str(i) for i in shared_ids}
    if not shared:
        raise AuthError("empty share list; not re-checking")
    now, out = time.time(), []
    con = _connect()
    try:
        for r in con.execute("SELECT plex_id, first_seen FROM users").fetchall():
            pid = r["plex_id"]
            if pid == c.OWNER_PLEX_ID or pid in shared:
                con.execute("UPDATE users SET last_check = ? WHERE plex_id = ?", (now, pid))
            elif r["first_seen"] > now - RECHECK_GRACE:
                continue        # newly shared: Tautulli may not have imported them yet (sign-in checked plex.tv)
            elif con.execute("DELETE FROM sessions WHERE plex_id = ?", (pid,)).rowcount:
                out.append(pid)
        con.commit()
    finally:
        con.close()
    return out


# ---------- admin: users ----------

LIMIT_KEYS = ("max_height", "max_clip_seconds", "confirm_above_seconds", "max_temp_clips")
OWNER_KEYS = LIMIT_KEYS   # all four, the temporary-clip cap too; never the job cap


def list_users():
    """Everyone who has signed in, with sessions and limit overrides, newest first."""
    con = _connect()
    try:
        rows = con.execute(
            "SELECT u.plex_id, u.username, u.thumb, u.blocked, u.first_seen, u.last_seen, u.last_check,"
            " (SELECT COUNT(*) FROM sessions s WHERE s.plex_id = u.plex_id) AS sessions,"
            " l.max_height, l.max_clip_seconds, l.confirm_above_seconds, l.max_temp_clips"
            " FROM users u LEFT JOIN user_limits l ON l.plex_id = u.plex_id ORDER BY u.last_seen DESC").fetchall()
    finally:
        con.close()
    return [{"id": r["plex_id"], "username": r["username"], "thumb": r["thumb"], "blocked": bool(r["blocked"]),
             "admin": r["plex_id"] == c.OWNER_PLEX_ID, "first_seen": r["first_seen"], "last_seen": r["last_seen"],
             "last_check": r["last_check"], "sessions": r["sessions"],
             "limits": {k: r[k] for k in LIMIT_KEYS}} for r in rows]


def user_limits(plex_id):
    """{key: value} overrides for one account (only the ones set). Raises
    sqlite3.Error when the database can't be read: limits.effective then
    falls back to the strictest values rather than the defaults."""
    con = _connect()
    try:
        r = con.execute("SELECT * FROM user_limits WHERE plex_id = ?", (str(plex_id),)).fetchone()
    finally:
        con.close()
    return {k: r[k] for k in LIMIT_KEYS if r and r[k] is not None}


def is_owner(plex_id):
    return str(plex_id) == c.OWNER_PLEX_ID


def update_user(plex_id, blocked=None, limits=None, reset=False):
    """Block or unblock, and set or clear (None) limit overrides; reset
    drops them all (back to the default limits, which then reach this user
    again). Blocking ends every session at once. The owner can't be
    blocked; their own limits are OWNER_KEYS."""
    plex_id = str(plex_id)
    owner = is_owner(plex_id)
    if owner and blocked is not None:
        raise AuthError("The server owner can't be blocked.")
    con = _connect()
    try:
        if not con.execute("SELECT 1 FROM users WHERE plex_id = ?", (plex_id,)).fetchone():
            if not owner:
                raise AuthError("No such user.", status=404)
            # The owner hasn't signed in through Plex yet: a row so their
            # limits have somewhere to live.
            now = time.time()
            con.execute("INSERT INTO users (plex_id, username, first_seen, last_seen) VALUES (?,?,?,?)",
                        (plex_id, "owner", now, now))
        if blocked is not None:
            con.execute("UPDATE users SET blocked = ? WHERE plex_id = ?", (1 if blocked else 0, plex_id))
            if blocked:
                con.execute("DELETE FROM sessions WHERE plex_id = ?", (plex_id,))
        if reset:
            con.execute("DELETE FROM user_limits WHERE plex_id = ?", (plex_id,))
        if limits:
            keys = OWNER_KEYS if owner else LIMIT_KEYS
            unknown = set(limits) - set(keys)
            if unknown:
                raise AuthError(f"unknown limit: {', '.join(sorted(unknown))}")
            row = con.execute("SELECT * FROM user_limits WHERE plex_id = ?", (plex_id,)).fetchone()
            vals = {k: (row[k] if row else None) for k in LIMIT_KEYS}
            vals.update(limits)
            if all(v is None for v in vals.values()):
                con.execute("DELETE FROM user_limits WHERE plex_id = ?", (plex_id,))
            else:
                con.execute("INSERT OR REPLACE INTO user_limits (plex_id, max_height, max_clip_seconds,"
                            " confirm_above_seconds, max_temp_clips, updated) VALUES (?,?,?,?,?,?)",
                            (plex_id, *(vals[k] for k in LIMIT_KEYS), time.time()))
        con.commit()
    finally:
        con.close()


def end_user_sessions(plex_id):
    con = _connect()
    try:
        n = con.execute("DELETE FROM sessions WHERE plex_id = ?", (str(plex_id),)).rowcount
        con.commit()
        return n
    finally:
        con.close()


def check():
    """For /api/health: schema version and counts."""
    con = _connect()
    try:
        return {"schema": con.execute("PRAGMA user_version").fetchone()[0],
                "users": con.execute("SELECT COUNT(*) FROM users").fetchone()[0],
                "sessions": con.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]}
    finally:
        con.close()
