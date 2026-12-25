"""telemetry.py - error reports and usage, stored in /config/media-clips.db.

    import telemetry as T
    T.error("export", "The encode ran out of memory…", account="123", detail={...})
    T.ingest(account, {"session": "…", "now": ms, "events": [...], "errors": [...]})
    T.problems("open")              # /admin's Problems: errors grouped by fingerprint
    T.usage(days=7)                 # /admin's Usage: per-screen trouble signs

Errors (kept settings.ERROR_KEEP_DAYS, always on): a failed export with the clip's
settings and the ffmpeg log tail, a server error with its traceback, a
script error or an unreachable server on someone's phone. Same problem,
same fingerprint (numbers and paths blanked), so ten tries of one bug are
one row with a count. Resolve hides a group until it happens again.

Usage (kept settings.USAGE_KEEP_DAYS while Keep usage is on; off by default): screen visits and time on each, taps
(by button name, never typed text), searches (counts, not the query),
server actions, and trouble signs: an error shown, an API refusal, three
quick taps on the same thing (rage), backing out of a screen within 3 s.

Everything stays on this server. Each error keeps the last steps of the
same session (the trail), so a report shows what led up to it.
"""
import hashlib
import json
import logging
import re
import sqlite3
import statistics
import threading
import time
from collections import Counter, defaultdict

import settings as S

log = logging.getLogger("uvicorn.error")

SOURCES = {"export": "Export", "server": "Server", "client": "Phone", "network": "Connection"}
KINDS = {"screen", "view", "tap", "rage", "search", "action", "api_error", "error_shown", "export",
         "share_file"}   # the Done screen's file download for Share: seconds, props first (first byte), bytes
SHARE_SLOW_S = 5        # a Share download this long is listed on Usage
QUICK_EXIT_S = 3.0
TRAIL = 15                     # steps kept before an error
MAX_BATCH = 100                # events per POST
# Browser notices that aren't faults: Chrome raises "ResizeObserver loop
# completed with undelivered notifications" (and the older "loop limit
# exceeded") when an observer's callback changes a size it observes; nothing
# is lost, the next frame catches up. Not recorded, so /admin → Problems
# shows only real errors.
NOT_FAULTS = re.compile(r"^ResizeObserver loop (completed with undelivered notifications|limit exceeded)")
EVENT_CAP = (600, 600)         # events per account per 10 min
ERROR_CAP = (60, 600)          # errors per account per 10 min (a loop of script errors)
MAX_TEXT = 2000
# A ceiling per account on what's kept, oldest dropped first: the 10-minute
# caps alone would let one account (or one phone stuck in a script-error
# loop) grow media-clips.db by GBs over the 90 days error reports are kept.
# Server reports with no account aren't capped.
ERRORS_PER_ACCOUNT = 500
EVENTS_PER_ACCOUNT = 20000
# Full reports kept per error group: past these, the oldest are
# folded into the oldest one kept (its `repeats` and `first_ts`), so one
# error in a loop can't push an account's other reports out, and reports
# with no account (server errors before sign-in) are bounded too. Counts
# and first seen stay right.
REPORTS_PER_GROUP = 20

_lock = threading.Lock()
_ready = False
_pruned = 0.0
_counts = {}                   # (account, "e"|"x") -> [window start, n]


# ---------- storage ----------

def _connect():
    global _ready
    con = sqlite3.connect(S.DB_PATH, timeout=5)
    con.row_factory = sqlite3.Row
    if not _ready:
        con.executescript("""
            CREATE TABLE IF NOT EXISTS error_reports (
                id          INTEGER PRIMARY KEY,
                ts          REAL NOT NULL,
                source      TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                account     TEXT,
                session     TEXT,
                screen      TEXT,
                message     TEXT NOT NULL,
                detail      TEXT,
                trail       TEXT,
                user_agent  TEXT,
                resolved    INTEGER NOT NULL DEFAULT 0);
            CREATE INDEX IF NOT EXISTS error_reports_fp ON error_reports (fingerprint, ts);
            CREATE INDEX IF NOT EXISTS error_reports_ts ON error_reports (ts);
            CREATE INDEX IF NOT EXISTS error_reports_account ON error_reports (account, id);
            CREATE TABLE IF NOT EXISTS usage_events (
                id       INTEGER PRIMARY KEY,
                ts       REAL NOT NULL,
                account  TEXT,
                session  TEXT,
                screen   TEXT,
                kind     TEXT NOT NULL,
                target   TEXT,
                value    REAL,
                props    TEXT);
            CREATE INDEX IF NOT EXISTS usage_events_ts ON usage_events (ts);
            CREATE INDEX IF NOT EXISTS usage_events_session ON usage_events (session, ts);
            CREATE INDEX IF NOT EXISTS usage_events_account ON usage_events (account, ts);
            CREATE INDEX IF NOT EXISTS usage_events_account_id ON usage_events (account, id);
        """)
        cols = {r[1] for r in con.execute("PRAGMA table_info(error_reports)")}
        if "repeats" not in cols:
            con.execute("ALTER TABLE error_reports ADD COLUMN repeats INTEGER NOT NULL DEFAULT 0")
        if "first_ts" not in cols:
            con.execute("ALTER TABLE error_reports ADD COLUMN first_ts REAL")
        con.commit()
        _ready = True
    return con


def _cap(con, table, account, keep):
    """Drop an account's oldest rows in table past its newest `keep`."""
    row = con.execute(f"SELECT id FROM {table} WHERE account = ? ORDER BY id DESC LIMIT 1 OFFSET ?",
                      (account, keep)).fetchone()
    if row:
        con.execute(f"DELETE FROM {table} WHERE account = ? AND id <= ?", (account, row[0]))


def _fold(con, fp, keep):
    """Keep a group's newest `keep` full reports; the older ones become a
    count and a first-seen time on the oldest report kept."""
    old = con.execute("SELECT id FROM error_reports WHERE fingerprint = ? ORDER BY id DESC LIMIT 1 OFFSET ?",
                      (fp, keep)).fetchone()
    if not old:
        return
    n, first = con.execute("SELECT SUM(1 + repeats), MIN(COALESCE(first_ts, ts)) FROM error_reports"
                           " WHERE fingerprint = ? AND id <= ?", (fp, old[0])).fetchone()
    con.execute("DELETE FROM error_reports WHERE fingerprint = ? AND id <= ?", (fp, old[0]))
    con.execute("UPDATE error_reports SET repeats = repeats + ?, first_ts = MIN(COALESCE(first_ts, ts), ?)"
                " WHERE id = (SELECT MIN(id) FROM error_reports WHERE fingerprint = ?)", (n, first, fp))


def errors_on():
    return S.ERROR_KEEP_DAYS > 0


def usage_on():
    return S.get("usage_days") > 0


def prune(force=False):
    """Drop rows past their retention. At most hourly unless forced."""
    global _pruned
    now = time.time()
    if not force and now - _pruned < 3600:
        return
    _pruned = now
    try:
        con = _connect()
        try:
            for table, days in (("error_reports", S.ERROR_KEEP_DAYS), ("usage_events", S.USAGE_KEEP_DAYS)):
                if days > 0:
                    con.execute(f"DELETE FROM {table} WHERE ts < ?", (now - days * 86400,))
            con.commit()
        finally:
            con.close()
    except sqlite3.Error as e:
        log.warning("telemetry: prune: %s", e)


def _allowed(account, which, n=1):
    limit, window = EVENT_CAP if which == "e" else ERROR_CAP
    now = time.time()
    with _lock:
        start, used = _counts.get((account, which), (now, 0))
        if now - start > window:
            start, used = now, 0
        if used >= limit:
            _counts[(account, which)] = (start, used)
            return 0
        take = min(n, limit - used)
        _counts[(account, which)] = (start, used + take)
        return take


# ---------- errors ----------

_NUM_RE = re.compile(r"\d+(?:\.\d+)?")
_UUID_RE = re.compile(r"(?i)\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")
# An HTTP status after HTTP / answered / status: kept (401 and 500 are different problems).
_STATUS_RE = re.compile(r"(?i)\b(?:http(?:/[\d.]+)?|answered|status(?:\s+code)?)[\s:=]*([1-5]\d\d)\b")
_PATH_RE = re.compile(r"/(?:[\w.\-' ()\[\]]+/)+[\w.\-' ()\[\]]*")
_HEX_RE = re.compile(r"\b[0-9a-f]{8,}\b")


def fingerprint(source, message, where=""):
    """Same problem, same key: numbers, hex IDs, UUIDs and paths don't
    count; an HTTP status does."""
    first = (message or "").split("\n", 1)[0]
    s = _HEX_RE.sub("#", _UUID_RE.sub("#", _PATH_RE.sub("…", first)))
    keep = {m.start(1) for m in _STATUS_RE.finditer(s)}
    norm = _NUM_RE.sub(lambda m: m.group(0) if m.start() in keep else "#", s).strip().lower()
    return hashlib.sha1(f"{source}|{norm}|{where}".encode()).hexdigest()[:12]


def _clip(s, n=MAX_TEXT):
    s = "" if s is None else str(s)
    return s if len(s) <= n else s[:n] + "…"


def _trail(con, session=None, account=None, before=None):
    """The steps leading to an error: the same session, or (server-side
    errors, which have no session) the account's last 15 minutes."""
    before = before or time.time()
    if session:
        rows = con.execute("SELECT ts, screen, kind, target, value FROM usage_events WHERE session = ? AND ts <= ?"
                           " ORDER BY ts DESC LIMIT ?", (session, before + 1, TRAIL)).fetchall()
    elif account:
        rows = con.execute("SELECT ts, screen, kind, target, value FROM usage_events WHERE account = ? AND ts <= ?"
                           " AND ts > ? ORDER BY ts DESC LIMIT ?",
                           (account, before + 1, before - 900, TRAIL)).fetchall()
    else:
        return []
    return [dict(r) for r in reversed(rows)]


def error(source, message, account=None, session=None, screen=None, detail=None, user_agent=None,
          where="", ts=None):
    """Record one error. Never raises: a broken report store mustn't break
    the thing that failed. Returns the row id, or None."""
    if source not in SOURCES or not errors_on():
        return None
    if account and not _allowed(str(account), "x"):
        return None
    try:
        con = _connect()
        try:
            ts = ts or time.time()
            trail = _trail(con, session, str(account) if account else None, ts) if usage_on() else []
            fp = fingerprint(source, message, where)
            cur = con.execute(
                "INSERT INTO error_reports (ts, source, fingerprint, account, session, screen, message, detail,"
                " trail, user_agent) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (ts, source, fp, str(account) if account else None, session,
                 _clip(screen, 40) or None, _clip(message, 500), json.dumps(detail or {}, default=str)[:20000],
                 json.dumps(trail), _clip(user_agent, 300) or None))
            _fold(con, fp, REPORTS_PER_GROUP)
            if account:
                _cap(con, "error_reports", str(account), ERRORS_PER_ACCOUNT)
            con.commit()
            return cur.lastrowid
        finally:
            con.close()
    except Exception as e:
        log.warning("telemetry: couldn't record an error: %s", e)
        return None
    finally:
        prune()


def export_detail(plan, exc=None):
    """What a failed export's report shows: enough to reproduce it."""
    d = {}
    try:
        it = plan.item
        d = {"title": it.tag_title, "file": it.src, "rating_key": it.rating_key,
             "clip": f"{plan.start:g}–{plan.end:g} s", "length_s": round(plan.end - plan.start, 1),
             "height": plan.height, "encoder": plan.encoder, "quality": plan.quality,
             "source_size": "x".join(str(x) for x in it.size) if it.size else None,
             "hdr": it.hdr, "dolby_vision": (it.dovi or {}).get("dv_profile") if it.dovi else None,
             "subtitles": plan.sub_desc if plan.sub is not None else "off",
             "subtitle_codec": plan.sub_codec if plan.sub is not None else None,
             "image_subtitles": plan.image_sub, "audio": plan.a_desc,
             "title_burn_in": bool(plan.attrib), "dest": plan.dest}
    except Exception as e:      # a half-built plan still gets reported
        d["plan_error"] = str(e)
    if exc is not None:
        d.update(getattr(exc, "diag", None) or {})
    return d


def problems(state="open", limit=60, fp=None):
    """Error groups, newest first: {fingerprint, source, message, count,
    users, first, last, screen, open}. state: open | resolved | all;
    fp: that one group only."""
    con = _connect()
    try:
        having = {"open": "HAVING SUM(resolved = 0) > 0", "resolved": "HAVING SUM(resolved = 0) = 0"}.get(state, "")
        where = "WHERE fingerprint = ?" if fp else ""
        rows = con.execute(
            "SELECT fingerprint, SUM(1 + repeats) AS n, SUM(CASE WHEN resolved = 0 THEN 1 + repeats ELSE 0 END) AS open_n,"
            " MIN(COALESCE(first_ts, ts)) AS first, MAX(ts) AS last,"
            " GROUP_CONCAT(DISTINCT account) AS accounts, MAX(id) AS latest"
            f" FROM error_reports {where} GROUP BY fingerprint {having} ORDER BY last DESC LIMIT ?",
            ((fp,) if fp else ()) + (limit,)).fetchall()
        out = []
        for r in rows:
            top = con.execute("SELECT source, message, screen FROM error_reports WHERE id = ?", (r["latest"],)).fetchone()
            out.append({"fingerprint": r["fingerprint"], "source": top["source"], "source_label": SOURCES[top["source"]],
                        "message": top["message"], "screen": top["screen"], "count": r["n"], "open": r["open_n"],
                        "first": r["first"], "last": r["last"],
                        "accounts": [a for a in (r["accounts"] or "").split(",") if a]})
        totals = con.execute("SELECT COUNT(DISTINCT fingerprint) FROM error_reports WHERE resolved = 0").fetchone()[0]
        return {"rows": out, "open_groups": totals}
    finally:
        con.close()


def problem(fp, limit=20):
    """One group's reports, newest first, with detail and trail."""
    con = _connect()
    try:
        rows = con.execute("SELECT * FROM error_reports WHERE fingerprint = ? ORDER BY ts DESC LIMIT ?",
                           (fp, limit)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["detail"] = json.loads(d["detail"] or "{}")
            d["trail"] = json.loads(d["trail"] or "[]")
            d["source_label"] = SOURCES.get(d["source"], d["source"])
            out.append(d)
        return out
    finally:
        con.close()


def act(fp, action):
    """resolve | reopen | delete one group."""
    con = _connect()
    try:
        if action == "resolve":
            con.execute("UPDATE error_reports SET resolved = 1 WHERE fingerprint = ?", (fp,))
        elif action == "reopen":
            con.execute("UPDATE error_reports SET resolved = 0 WHERE fingerprint = ?", (fp,))
        elif action == "delete":
            con.execute("DELETE FROM error_reports WHERE fingerprint = ?", (fp,))
        else:
            raise ValueError(f"unknown action {action}")
        con.commit()
    finally:
        con.close()


# ---------- usage ----------

def _num(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if v == v and abs(v) < 1e9 else None


def event(account, kind, target=None, value=None, props=None, screen=None, session=None):
    """One server-side usage event (export outcomes)."""
    if kind not in KINDS or not usage_on():
        return
    try:
        con = _connect()
        try:
            con.execute("INSERT INTO usage_events (ts, account, session, screen, kind, target, value, props)"
                        " VALUES (?,?,?,?,?,?,?,?)",
                        (time.time(), str(account) if account else None, session, screen, kind,
                         _clip(target, 80), _num(value), json.dumps(props)[:MAX_TEXT] if props else None))
            con.commit()
        finally:
            con.close()
    except sqlite3.Error as e:
        log.warning("telemetry: couldn't record an event: %s", e)


def ingest(account, batch, user_agent=None):
    """A batch from a phone: {session, now (ms), events: [{t, screen, kind,
    target, value, props}], errors: [{t, screen, kind, message, stack}]}.
    Client times are moved onto the server's clock (now - age), so a wrong
    phone clock doesn't scatter events. Returns {events, errors} accepted."""
    session = _clip(batch.get("session"), 40) or None
    now = time.time()
    def ms(v):
        try:
            v = float(v)
        except (TypeError, ValueError):
            return None
        return v if v == v else None

    client_now = ms(batch.get("now")) or now * 1000

    def when(t):
        t = ms(t)
        age = (client_now - t) / 1000 if t is not None else 0
        return now - min(max(age, 0), 86400)

    got = {"events": 0, "errors": 0}
    events = [e for e in (batch.get("events") or [])[:MAX_BATCH] if isinstance(e, dict) and e.get("kind") in KINDS]
    if events and usage_on():
        take = _allowed(str(account), "e", len(events))
        rows = []
        for e in events[:take]:
            props = e.get("props") if isinstance(e.get("props"), dict) else None
            rows.append((when(e.get("t")), str(account), session, _clip(e.get("screen"), 40) or None, e["kind"],
                         _clip(e.get("target"), 80) or None, _num(e.get("value")),
                         json.dumps(props)[:MAX_TEXT] if props else None))
        if rows:
            try:
                con = _connect()
                try:
                    con.executemany("INSERT INTO usage_events (ts, account, session, screen, kind, target, value, props)"
                                    " VALUES (?,?,?,?,?,?,?,?)", rows)
                    if account:
                        _cap(con, "usage_events", str(account), EVENTS_PER_ACCOUNT)
                    con.commit()
                finally:
                    con.close()
                got["events"] = len(rows)
            except sqlite3.Error as e:
                log.warning("telemetry: couldn't record events: %s", e)
    for e in (batch.get("errors") or [])[:20]:
        if not isinstance(e, dict) or not e.get("message"):
            continue
        if NOT_FAULTS.match(str(e["message"])):
            continue
        source = "network" if e.get("kind") == "network" else "client"
        detail = {k: _clip(e.get(k), 4000) for k in ("stack", "where", "status", "path") if e.get(k)}
        where = str(e.get("where") or e.get("path") or "")[:200]
        if error(source, _clip(e["message"], 500), account=account, session=session, screen=e.get("screen"),
                 detail=detail, user_agent=user_agent, where=re.sub(r"\d+", "#", where), ts=when(e.get("t"))):
            got["errors"] += 1
    prune()
    return got


def _median(xs):
    return round(statistics.median(xs), 1) if xs else None


def usage(days=7, account=None):
    """/admin's Usage: per screen, how often it's opened, by how many
    people, time spent, and trouble signs, worst first; plus exports,
    searches and people."""
    since = time.time() - days * 86400
    con = _connect()
    try:
        q = "SELECT ts, account, session, screen, kind, target, value, props FROM usage_events WHERE ts >= ?"
        args = [since]
        if account:
            q += " AND account = ?"
            args.append(str(account))
        rows = con.execute(q + " ORDER BY ts", args).fetchall()
        err_rows = con.execute("SELECT screen, COUNT(*) FROM error_reports WHERE ts >= ? AND screen IS NOT NULL"
                               + (" AND account = ?" if account else "") + " GROUP BY screen",
                               args).fetchall()
    finally:
        con.close()

    screens = defaultdict(lambda: {"views": 0, "users": set(), "dwell": [], "quick": 0, "shown": 0,
                                   "refused": 0, "rage": 0, "errors": 0, "taps": Counter(), "rage_on": Counter(),
                                   "next": Counter(), "shown_text": Counter()})
    people = defaultdict(lambda: {"sessions": set(), "events": 0, "last": 0, "exports": 0, "failed": 0,
                                  "trouble": 0, "screens": Counter()})
    exports = Counter()
    searches = {"total": 0, "empty": 0, "dialogue": 0, "titles": 0}
    shares = []
    for r in rows:
        s = screens[r["screen"] or "?"]
        p = people[r["account"] or "?"]
        p["sessions"].add(r["session"])
        p["events"] += 1
        p["last"] = max(p["last"], r["ts"])
        k = r["kind"]
        props = json.loads(r["props"]) if r["props"] else {}
        if k == "screen":
            if props.get("cont"):      # the rest of a visit after the app was in the background
                if props.get("next") and props["next"] != "away":
                    s["next"][props["next"]] += 1
                continue
            s["views"] += 1
            s["users"].add(r["account"])
            p["screens"][r["screen"]] += 1
            if r["value"] is not None:
                s["dwell"].append(r["value"])
                # A back-out: left within 3 s for the screen it came from
                # (moving on to the next step quickly is fine).
                if r["value"] < QUICK_EXIT_S and props.get("next") and props.get("next") == props.get("prev"):
                    s["quick"] += 1
            if props.get("next") and props["next"] != "away":
                s["next"][props["next"]] += 1
        elif k == "tap":
            s["taps"][r["target"]] += 1
        elif k == "rage":
            s["rage"] += 1
            s["rage_on"][r["target"]] += 1
            p["trouble"] += 1
        elif k == "error_shown":
            s["shown"] += 1
            s["shown_text"][r["target"]] += 1
            p["trouble"] += 1
        elif k == "api_error":
            s["refused"] += 1
        elif k == "search":
            searches["total"] += 1
            searches["empty"] += 1 if r["value"] == 0 else 0
            for f in ("dialogue", "titles"):
                searches[f] += 1 if props.get(f) else 0
        elif k == "share_file":
            if r["value"] is not None:
                shares.append({"ts": r["ts"], "account": r["account"], "format": r["target"], "s": r["value"],
                               "first_s": props.get("first"), "bytes": props.get("bytes"),
                               "failed": bool(props.get("failed"))})
        elif k == "export":
            exports[r["target"]] += 1
            if r["target"] == "done":
                p["exports"] += 1
            elif r["target"] == "error":
                p["failed"] += 1
    for screen, n in err_rows:
        screens[screen]["errors"] += n

    def view(name, s):
        trouble = s["shown"] + s["rage"] + s["errors"] + s["quick"]
        return {"screen": name, "views": s["views"], "users": len(s["users"] - {None}),
                "median_s": _median(s["dwell"]), "quick_exits": s["quick"], "errors_shown": s["shown"],
                "refused": s["refused"], "rage": s["rage"], "errors": s["errors"],
                "trouble_rate": round(trouble / s["views"], 2) if s["views"] else (1.0 if trouble else 0.0),
                "top_taps": s["taps"].most_common(5), "rage_on": s["rage_on"].most_common(3),
                "next": s["next"].most_common(3), "shown_text": s["shown_text"].most_common(3)}
    out_screens = [view(k, v) for k, v in screens.items() if v["views"] or v["shown"] or v["rage"] or v["errors"]]
    out_screens.sort(key=lambda x: (-(x["trouble_rate"] * min(x["views"], 20) + x["errors"] + x["rage"]), -x["views"]))
    out_people = [{"account": a, "sessions": len(p["sessions"] - {None}), "events": p["events"], "last": p["last"],
                   "exports": p["exports"], "failed": p["failed"], "trouble": p["trouble"],
                   "top_screens": p["screens"].most_common(3)} for a, p in people.items() if a != "?"]
    out_people.sort(key=lambda x: -x["last"])
    slow = [x for x in shares if x["s"] >= SHARE_SLOW_S or x["failed"]]
    share = {"count": len(shares), "median_s": _median([x["s"] for x in shares]),
             "median_first_s": _median([x["first_s"] for x in shares if x["first_s"] is not None]),
             "slow": len(slow), "slowest": sorted(slow, key=lambda x: -x["ts"])[:5]}
    return {"days": days, "events": len(rows), "screens": out_screens, "exports": dict(exports),
            "searches": searches, "share": share, "people": out_people}


def recent(account, limit=80):
    """One person's latest steps, newest first (a session replay, in text)."""
    con = _connect()
    try:
        rows = con.execute("SELECT ts, session, screen, kind, target, value FROM usage_events WHERE account = ?"
                           " ORDER BY ts DESC LIMIT ?", (str(account), limit)).fetchall()
        return [dict(r) for r in rows]
    finally:
        con.close()
