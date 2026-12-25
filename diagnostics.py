"""diagnostics.py - the bug-report export on /admin's Diagnostics section.

    D.scrub(text)                  # Plex tokens, API keys, IPs, emails removed
    D.error_text(fp, names)        # one error group as text (Copy for bug report)
    D.report(sections)             # the Diagnostics file

Everything that leaves goes through scrub(). File and title names stay (a
bug is often about one file); the file says so at the top. Accounts are
shown as "owner" / "user 1", "user 2"..., never their Plex IDs or names.
"""
import hashlib
import hmac
import json
import os
import platform
import re
import time
from collections import deque

import telemetry as T

LOG_LINES = 200

# Patterns. Easy to miss: camelCase token keys, bare Plex tokens, refused
# sign-ins. Easy to blank by mistake: browser versions, script positions,
# checksums. The test table is test_diagnostics.ScrubTable: every row checks
# the exact output.
#
# Keyed secrets: token=…, "authToken": "…", tautulli_api_key=…, token%3D… .
# The key may carry a prefix (camelCase or _), not a letter right before it
# without one ("tokens: 3" has no = or :, so it stays).
_SECRET_WORDS = r"(?:token|api[_-]?key|apikey|secret(?:[_-]?key)?|password|passwd|authorization|cookie|mc_session)"
_TOKEN_KV = re.compile(r"(?i)(?<![A-Za-z0-9])([\w-]*?" + _SECRET_WORDS + r")"
                       r"([\"']?\s*(?:[=:]|%3d)\s*[\"']?)(bearer\s+|basic\s+)?([^\s\"'&,;}]+)")
# A session key only when it looks like one (8+ characters): "session: 3 streams" stays.
_SESSION_KV = re.compile(r"(?i)\b(session(?:_?id)?)([\"']?\s*[=:]\s*[\"']?)([A-Za-z0-9_-]{8,})")
# plex.direct names carry the LAN IP with dashes and a per-server hash.
_PLEX_DIRECT = re.compile(r"(?i)\b[\w-]+\.[0-9a-f]{20,}\.plex\.direct\b")
_URL_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@")
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
# Sign-in log lines (auth.py): "auth: <name> (<plex id>) …". The name goes
# by the ID, so refused people and old usernames go too (not only users rows).
_AUTH_LINE = re.compile(r"(auth: (?:blocked user )?)(.+?) \((\d{3,})\)")
_OCTET = r"(?:25[0-5]|2[0-4]\d|1?\d?\d)"
# IPv4: four octets, not part of a longer dotted number, a trailing full stop
# allowed ("from 10.0.0.5."). Browser versions (Chrome/120.0.0.0) are let
# through in _ipv4 by what comes before them, a path segment isn't.
_IPV4 = re.compile(rf"(?<![\d.]){_OCTET}(?:\.{_OCTET}){{3}}(?![\d])(?!\.\d)")
_IPV4_DASHED = re.compile(rf"\b{_OCTET}(?:-{_OCTET}){{3}}\b")
_UA_TOKEN = re.compile(r"(?:^|[\s(;,])[A-Za-z][\w.-]*/$")
# IPv6: only real shapes, all eight groups or a "::". Times (1:23:45),
# stream specifiers (0:a:0), script positions ((index):12:34) have neither.
_H = r"[0-9a-f]{1,4}"
_IPV6 = re.compile(rf"(?i)(?<![\w:])(?:(?:{_H}:){{7}}{_H}|(?:{_H}:){{1,7}}:(?:{_H}(?::{_H}){{0,6}})?|::{_H}(?::{_H}){{0,6}})(?![\w:])")
_HOME = re.compile(r"(?i)(/home/|/Users/|\b[A-Z]:\\Users\\)([^/\\\s]+)")
_LONG_ID = re.compile(r"(?i)\b(user|account|accountid|account_id|plex_id|plex id|user_id)"
                      r"(\s*[\"']?\s*[=:#]?\s*\(?)(\d{5,})")
# Checksums and git revisions (40 or 64 hex) stay: worth having in a bug about a download.
_HASH = re.compile(r"\b(?:[0-9a-f]{40}|[0-9a-f]{64})\b")
# A long secret on its own (32+ letters and digits, both: an API key).
_LONG_SECRET = re.compile(r"\b(?=[A-Za-z0-9]{32,}\b)(?=[A-Za-z0-9]*\d)(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]+\b")
# A Plex-token-shaped word on its own: 20 characters with upper, lower and a digit.
_BARE_TOKEN = re.compile(r"(?<![\w-])(?=[A-Za-z0-9_-]{20}(?![\w-]))(?=[\w-]*[A-Z])(?=[\w-]*[a-z])(?=[\w-]*\d)[A-Za-z0-9_-]{20}(?![\w-])")
# .env names whose values are secrets, removed wherever they turn up.
_SECRET_ENV = re.compile(r"(?i)(TOKEN|API_?KEY|SECRET|PASSWORD)$")


def configured_secrets():
    """The values of this install's secrets (.env: PLEX_TOKEN,
    TAUTULLI_API_KEY, …): removed literally first, so
    a bare token goes wherever it lands, in any layout."""
    return {v for k, v in os.environ.items() if _SECRET_ENV.search(k) and v and len(v) >= 6}


def _host_patterns(hosts):
    """Each host, and its parent domain with any subdomain (clips.example.com
    also takes example.com and auth.example.com)."""
    out = set()
    for h in hosts:
        h = (h or "").lower().strip(".")
        if not h or h in ("localhost", "127.0.0.1") or _IPV4.fullmatch(h) or ":" in h:
            continue
        out.add(re.escape(h))
        parts = h.split(".")
        keep = 3 if len(parts) >= 3 and len(parts[-2]) <= 3 and len(parts[-1]) == 2 else 2
        if len(parts) > keep:
            parent = ".".join(parts[-keep:])
            out.add(r"(?:[\w-]+\.)*" + re.escape(parent))
    return sorted(out, key=len, reverse=True)


def _ipv4(m):
    if _UA_TOKEN.search(m.string[:m.start()][-40:]):
        return m.group(0)                        # Chrome/120.0.0.0: a version
    return "[ip]"


def scrub(text, people=(), hosts=(), owner_ids=(), secrets=None):
    """Text safe to paste into a public bug report. people: [(plex id,
    username)] shown as owner / user N; hosts: the server's own host names;
    secrets: values removed literally (default: this install's .env secrets)."""
    if text is None:
        return text
    s = str(text)
    for sec in sorted(configured_secrets() if secrets is None else {x for x in secrets if x}, key=len, reverse=True):
        s = s.replace(sec, "[removed]")
    s = _URL_USERINFO.sub(r"\1[removed]@", s)
    s = _PLEX_DIRECT.sub("[host].plex.direct", s)
    for h in _host_patterns(hosts):
        s = re.sub(rf"(?i)(?<![\w.-]){h}(?![\w-])", "[host]", s)
    owners = {str(x) for x in owner_ids}
    names = pseudonyms([pid for pid, _ in people], owners)
    by_id = {str(pid): names.get(pid, "user") for pid, _ in people if pid}
    s = _AUTH_LINE.sub(lambda m: f"{m.group(1)}{'owner' if m.group(3) in owners else by_id.get(m.group(3), 'someone')}", s)
    for pid, name in sorted(people, key=lambda p: -len(p[1] or "")):
        alias = names.get(pid, "user")
        if pid and len(str(pid)) >= 3:
            s = re.sub(rf"\b{re.escape(str(pid))}\b", alias, s)
        if name and len(name) >= 3 and name.lower() not in ("owner", "admin", "user", "someone"):
            s = re.sub(rf"(?<![\w@]){re.escape(name)}(?!\w)", alias, s, flags=re.I)
    s = _TOKEN_KV.sub(lambda m: f"{m.group(1)}{m.group(2)}[removed]", s)
    s = _SESSION_KV.sub(lambda m: f"{m.group(1)}{m.group(2)}[removed]", s)
    s = _EMAIL.sub("[email]", s)
    s = _IPV4.sub(_ipv4, s)
    s = _IPV4_DASHED.sub("[ip]", s)
    s = _IPV6.sub("[ip]", s)
    s = _HOME.sub(lambda m: f"{m.group(1)}[user]", s)
    s = _LONG_ID.sub(lambda m: f"{m.group(1)}{m.group(2)}[id]", s)
    kept = []
    s = _HASH.sub(lambda m: kept.append(m.group(0)) or f"\x00{len(kept) - 1}\x00", s)
    s = _LONG_SECRET.sub("[removed]", s)
    s = _BARE_TOKEN.sub("[removed]", s)
    s = re.sub(r"\x00(\d+)\x00", lambda m: kept[int(m.group(1))], s)
    return s


def pseudonyms(accounts, owner_ids):
    """account -> "owner" / "user N", stable in first-seen order."""
    out, n = {}, 0
    for a in accounts:
        if a in out or not a:
            continue
        if str(a) in owner_ids:
            out[a] = "owner"
        else:
            n += 1
            out[a] = f"user {n}"
    return out


def _when(ts):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)) if ts else "?"


def error_text(fp, owner_ids=(), people=(), hosts=()):
    """One error group, newest report first, as plain text (Copy for bug report)."""
    rows = T.problem(fp, limit=5)
    if not rows:
        return None
    # Count, first seen and who from the whole group, as /admin's Problems
    # list shows them, not from the five reports read.
    g = (T.problems("all", 1, fp=fp)["rows"] or [{}])[0]
    accounts = g.get("accounts") or [r["account"] for r in rows if r.get("account")]
    names = pseudonyms(accounts, {str(x) for x in owner_ids})
    top = rows[0]
    out = [f"Media Clips error · {top['source_label']}",
           f"Message: {top['message']}",
           f"Seen: {g.get('count', len(rows))} time(s), last {_when(g.get('last', top['ts']))},"
           f" first {_when(g.get('first', rows[-1]['ts']))}"]
    if top.get("screen"):
        out.append(f"Screen: {top['screen']}")
    if top.get("user_agent"):
        out.append(f"Browser: {top['user_agent']}")
    who = sorted({names[a] for a in accounts if a in names})
    if who:
        out.append(f"Who: {', '.join(who)}")
    if top.get("detail"):
        out.append("Detail:")
        out += [f"  {k}: {v}" for k, v in top["detail"].items()]
    if top.get("trail"):
        out.append("Steps before it:")
        for t in top["trail"]:
            out.append("  " + " · ".join(str(t.get(k)) for k in ("kind", "screen", "target", "value") if t.get(k) not in (None, "")))
    return scrub("\n".join(out), people, hosts, owner_ids)


def log_tail(path, n=LOG_LINES):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return list(deque(f, maxlen=n))
    except OSError as e:
        return [f"(log file unreadable: {e})\n"]


def report(version, hardware, settings, worker, open_errors, log_path, owner_ids=(), people=(), hosts=()):
    """The Diagnostics file, as text. hardware: the /admin check lines;
    settings: {label: value}; worker: a short state summary; open_errors:
    fingerprints of the open error groups."""
    out = ["# Media Clips diagnostics",
           f"Generated {time.strftime('%Y-%m-%d %H:%M:%S %Z')}",
           "Plex tokens, API keys, IP addresses, email addresses, home folder names and the server's host names are removed; accounts are shown as owner / user N.",
           "File and title names stay: check before posting publicly.",
           "", "## Version", f"Media Clips {version}",
           f"Python {platform.python_version()} · {platform.system()} {platform.release()}",
           "", "## Hardware"]
    for name, line in hardware.items():
        out.append(f"{name}: {'ok' if line.get('ok') else 'NOT OK'} · {line.get('detail')}")
    out += ["", "## Settings"]
    out += [f"{k}: {v}" for k, v in settings.items()]
    out += ["", "## Background tasks"]
    out += [f"{k}: {v}" for k, v in worker.items()]
    out += ["", f"## Open errors ({len(open_errors)})"]
    for fp in open_errors:
        t = error_text(fp, owner_ids, people, hosts)
        if t:
            out += ["", t]
    out += ["", f"## Log (last {LOG_LINES} lines)"]
    out += [ln.rstrip("\n") for ln in log_tail(log_path)]
    return scrub("\n".join(out), people, hosts, owner_ids) + "\n"


def summary(view):
    """A few lines of the worker's state for the file (no file names of passes beyond the current one)."""
    st, sc, mt = view.get("status") or {}, view.get("scope") or {}, view.get("match") or {}
    return {"Background index": sc.get("label") or sc.get("scope"),
            "Reading": st.get("state"),
            "Paused": st.get("paused") or "no",
            "Image subtitles": "on" if view.get("ocr") else "off",
            "Run during playback": "on" if view.get("run_during_playback") else "off",
            "Match subtitles to audio": f"{'on' if mt.get('on') else 'off'} · {mt.get('state')}"
                                        + (f" · {mt.get('error')}" if mt.get("error") else ""),
            "Error": st.get("error") or "none",
            "Up next": len(view.get("next") or [])}


_BUILD = None


def build_info(root):
    """{version, built, dev} of this build, worked out once. version: the
    VERSION file (APP_VERSION overrides it). No git in the image
    (.dockerignore), so built is the newest of the app's own files (its
    Python, web/ and static/: any changed part is a new build). dev: a
    development build, whose version ends in -dev (or there's none): the
    gear shows its build time; a release shows the version alone."""
    global _BUILD
    if _BUILD is not None:
        return _BUILD
    v = os.environ.get("APP_VERSION")
    if not v:
        try:
            with open(os.path.join(root, "VERSION"), encoding="utf-8") as f:
                v = f.read().strip()
        except OSError:
            v = ""
    newest = 0
    for top, recurse in ((root, False), (os.path.join(root, "web"), False), (os.path.join(root, "static"), True)):
        for d, dirs, files in os.walk(top):
            for n in files:
                if top != os.path.join(root, "static") and not n.endswith(".py"):
                    continue
                try:
                    newest = max(newest, os.stat(os.path.join(d, n)).st_mtime)
                except OSError:
                    pass
            if not recurse:
                break
    built = int(newest)
    v = v or "dev"
    _BUILD = {"version": v, "built": built, "dev": v == "dev" or v.endswith("-dev")}
    return _BUILD


def build_label(root, secret):
    """The label a page carries to tell whether it's older than the server
    (index.html's mc-build, compared with /api/version's id): the version
    and build time run through a keyed hash. It changes with every build
    and says nothing: the page is public, and the version of a server
    tells a stranger which known faults apply to it. Keyed with a secret
    of this install, so the two can't be found by trying every version
    and second either."""
    b = build_info(root)
    return hmac.new(secret.encode(), f"{b['version']}-{b['built']}".encode(), hashlib.sha256).hexdigest()[:12]


def version_line(root):
    """The Diagnostics file's line: the version and when it was built."""
    b = build_info(root)
    built = time.strftime("%Y-%m-%d %H:%M", time.localtime(b["built"])) if b["built"] else "?"
    return f"{b['version']} (built {built})"


def dumps(x):
    return json.dumps(x, default=str)
