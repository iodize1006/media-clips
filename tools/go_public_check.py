"""tools/go_public_check.py - the security checklist to pass before the app is
reachable from the internet, run inside the container against the app itself
(a reverse proxy in front of it is checked separately, from outside).

    docker exec -it media-clips python3 /app/tools/go_public_check.py
    docker exec -it media-clips python3 /app/tools/go_public_check.py --recheck

It makes a throwaway friend account ("go-public-check", Plex ID 900000001,
shared with no libraries) and a temporary admin session, runs:

  A. no cookie: every non-public route refused (401; posters/thumbs 404)
  B. as the test friend: admin routes 403, no vault, CSRF header required,
     sees no library items (it has no libraries), no file paths in errors
  C. as the test friend with YOUR job IDs, history rows, sessions and items:
     every one refused (404/403), none listed in the friend's own lists
  D. (--recheck) the daily access re-check signs the test friend out. This
     runs the real re-check, so anyone else no longer shared with is signed
     out too, exactly as the daily run would.

then deletes both sessions and the test account. Read-only for everything
else: nothing is exported, marked or reported. Prints PASS/FAIL per check.
"""
import argparse
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import auth as AU  # noqa: E402
import clipper as c  # noqa: E402

BASE = os.environ.get("CHECK_BASE", "http://127.0.0.1:2547")
TEST_ID, TEST_NAME = "900000001", "go-public-check"
FAKE_IP = "203.0.113.7"          # TEST-NET-3: looks external, never a real client
PATH_RE = re.compile(r"/(?:data2?|tank|mnt|config|share|media2?|srv|volume\d|storage|home|clips|tmp)/[^\s\"']+")
results = []


def req(method, path, cookie=None, body=None, header=True):
    # As a reverse proxy would send it: an outside address, over HTTPS. (Plain
    # HTTP from an outside address is refused whole, and ends the session.)
    h = {"X-Real-IP": FAKE_IP, "X-Forwarded-Proto": "https", "Accept": "application/json"}
    if header:
        h["X-Media-Clips"] = "1"
    if cookie:
        h["Cookie"] = f"{AU.SESSION_COOKIE}={cookie}"
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    r = urllib.request.Request(BASE + path, data=data, method=method, headers=h)

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    opener = urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(r, timeout=60) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def check(name, ok, detail=""):
    results.append(ok)
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not ok else ""))


def refused(code):
    return code in (401, 403, 404, 405, 422, 429)


def keys(obj, name):
    """Every value of `name` anywhere in a JSON answer."""
    out = []
    def walk(v):
        if isinstance(v, dict):
            for k, x in v.items():
                if k == name and x is not None and not isinstance(x, (dict, list)):
                    out.append(str(x))
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
    walk(obj)
    return out


def js(body):
    try:
        return json.loads(body)
    except ValueError:
        return {}


GETS = ["/api/me", "/api/history", "/api/now-playing", "/api/play/1?rating_key=1", "/api/now-playing/1",
        "/api/still", "/api/sub-lines", "/api/jobs/abc", "/api/jobs/abc/file",
        "/api/recent", "/api/search?q=the",
        "/api/library/show/1", "/api/library/item/1", "/api/health",
        "/api/admin/index", "/api/admin/index/gaps", "/api/admin/index/shows", "/api/admin/index/reports",
        "/api/admin/users", "/api/admin/settings"]
WRITES = [("POST", "/api/clips"), ("POST", "/api/jobs/abc/keep"), ("DELETE", "/api/jobs/abc"),
          ("PUT", "/api/seen"), ("POST", "/api/index/report"), ("PUT", "/api/admin/index/scope"),
          ("POST", "/api/admin/index/stop"), ("PUT", "/api/admin/index/ocr"), ("PUT", "/api/admin/users/1"),
          ("POST", "/api/admin/users/1/signout"), ("PUT", "/api/admin/settings")]


def app_routes():
    """Every route the app declares, read from its decorators in app.py and
    web/*.py (the hand lists above cover only some of them, so a new route
    would go unchecked). Path parameters get a sample value; the hand lists
    keep their query strings."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    web = os.path.join(root, "web")
    src = "\n".join(open(p).read() for p in [os.path.join(root, "app.py")] +
                    sorted(os.path.join(web, f) for f in os.listdir(web) if f.endswith(".py")))
    out = []
    for m, path in re.findall(r'^@(?:app|router)\.(get|post|put|delete|patch)\("([^"]+)"', src, re.M):
        if path.startswith(("/api/auth/", "/apple-touch-icon")) or path in ("/",):   # the icon is public (checked in run())
            continue
        out.append((m.upper(), re.sub(r"\{[^}]+\}", lambda x: "abc" if "id" in x.group(0) or "fp" in x.group(0) else "1", path)))
    return out


_have = {p.split("?", 1)[0] for p in GETS} | {p for _, p in WRITES}
for _m, _p in app_routes():
    if _p not in _have:
        (GETS.append(_p) if _m == "GET" else WRITES.append((_m, _p)))
        _have.add(_p)
ADMIN_GETS = [p for p in GETS if p.startswith("/api/admin/")] + ["/api/health", "/admin", "/admin.html"]
ADMIN_WRITES = [w for w in WRITES if w[1].startswith("/api/admin/")]


def make_session(plex_id):
    tok = secrets.token_urlsafe(32)
    con = AU._connect()
    try:
        con.execute("INSERT INTO sessions(id_hash, plex_id, created, last_seen, ip, user_agent) VALUES(?,?,?,?,?,?)",
                    (AU._hash(tok), plex_id, time.time(), time.time(), FAKE_IP, "go_public_check"))
        con.commit()
    finally:
        con.close()
    return tok


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--recheck", action="store_true", help="also run the real daily access re-check (D)")
    a = ap.parse_args(argv)
    admin = c.OWNER_PLEX_ID
    con = AU._connect()
    try:
        if con.execute("SELECT 1 FROM users WHERE plex_id = ?", (TEST_ID,)).fetchone():
            con.execute("DELETE FROM users WHERE plex_id = ?", (TEST_ID,))     # leftover from a broken run
        old = time.time() - 30 * 86400          # past the re-check's grace for new friends
        con.execute("INSERT INTO users(plex_id, username, first_seen, last_seen) VALUES(?,?,?,?)",
                    (TEST_ID, TEST_NAME, old, old))
        if not con.execute("SELECT 1 FROM users WHERE plex_id = ?", (admin,)).fetchone():
            sys.exit(f"admin {admin} has never signed in here; sign in once first")
        con.commit()
    finally:
        con.close()
    friend, me = make_session(TEST_ID), make_session(admin)
    try:
        run(friend, me, a.recheck)
    finally:
        con = AU._connect()
        try:
            for t in (friend, me):
                con.execute("DELETE FROM sessions WHERE id_hash = ?", (AU._hash(t),))
            con.execute("DELETE FROM users WHERE plex_id = ?", (TEST_ID,))
            con.commit()
        finally:
            con.close()
        print("\nCleaned up: test account and both temporary sessions removed.")
    n_fail = results.count(False)
    print(f"\n{len(results) - n_fail} passed, {n_fail} failed.")
    print("\nNow check the reverse proxy from outside (a phone on cellular, Wi-Fi off).")
    sys.exit(1 if n_fail else 0)


def run(friend, me, recheck):
    print("A. No session")
    for p in GETS:
        code, _ = req("GET", p)
        want = (404,) if p.startswith(("/api/poster/", "/api/thumb/")) else (401,)
        check(f"GET {p} -> {code}", code in want, f"expected {want[0]}")
    for m, p in WRITES:
        code, _ = req(m, p, body={})
        check(f"{m} {p} -> {code}", code == 401, "expected 401")
    for p in ("/api/poster/1", "/api/thumb/1/10"):
        code, _ = req("GET", p)
        check(f"GET {p} -> {code}", code == 404, "expected 404 (no 401 storm for fail2ban)")
    for p in ("/apple-touch-icon-precomposed.png", "/apple-touch-icon-160x160.png", "/robots.txt"):
        code, _ = req("GET", p)
        want = 404 if p == "/robots.txt" else 200
        check(f"GET {p} -> {code}", code == want, f"expected {want} (iPhone's icon fetches; no 401 outside /api)")
    code, _ = req("GET", "/")
    check(f"GET / (sign-in page) -> {code}", code == 200)
    code, _ = req("GET", "/admin")
    check(f"GET /admin -> {code} (redirect)", code in (302, 303, 307))

    print("\nB. As a friend (no libraries shared)")
    bodies = []
    code, body = req("GET", "/api/me", friend)
    me_d = js(body)
    check(f"/api/me -> {code}, admin={me_d.get('admin', (me_d.get('user') or {}).get('admin'))}",
          code == 200 and not (me_d.get("admin") or (me_d.get("user") or {}).get("admin")))
    for p in ADMIN_GETS:
        code, body = req("GET", p, friend)
        bodies.append(body)
        check(f"GET {p} -> {code}", code == 403, "expected 403")
    for m, p in ADMIN_WRITES:
        code, body = req(m, p, friend, body={})
        check(f"{m} {p} -> {code}", code == 403, "expected 403")
    code, body = req("PUT", "/api/seen", friend, body={"rating_key": "1", "level": "episode", "on": True}, header=False)
    check(f"PUT /api/seen without X-Media-Clips -> {code}", code == 403, "CSRF guard")
    code, body = req("POST", "/api/clips", friend, body={"library_key": 1, "start": 0, "end": 10, "height": 480,
                                                         "vault": True, "confirmed": True})
    bodies.append(body)
    check(f"POST /api/clips vault=true -> {code}", code == 403, "Keep in vault must be owner-only")

    print("\nC. As a friend, with your objects")
    _, body = req("GET", "/api/recent", me)
    jobs = keys(js(body), "id")[:5]
    _, body = req("GET", "/api/history", me)
    hist = js(body)
    rows = [r for r in (hist.get("rows") or hist.get("history") or []) if isinstance(r, dict)][:5]
    if not rows:
        rows = [{"row_id": x} for x in keys(hist, "row_id")[:5]]
    _, body = req("GET", "/api/now-playing", me)
    sessions = keys(js(body), "session_key")[:5]
    print(f"  (using {len(jobs)} of your jobs, {len(rows)} history rows, {len(sessions)} live sessions)")
    for j in jobs:
        for m, p in (("GET", f"/api/jobs/{j}"), ("GET", f"/api/jobs/{j}/file"),
                     ("POST", f"/api/jobs/{j}/keep"), ("DELETE", f"/api/jobs/{j}")):
            code, body = req(m, p, friend, body={} if m != "GET" else None)
            bodies.append(body)
            check(f"{m} {p} -> {code}", refused(code), "your job reached by a friend")
    item_keys = []
    for r in rows:
        rk = r.get("rating_key") or r.get("grandparent_rating_key") or 1
        item_keys.append(str(rk))
        code, body = req("GET", f"/api/play/{r.get('row_id')}?rating_key={rk}", friend)
        bodies.append(body)
        check(f"GET /api/play/{r.get('row_id')} -> {code}", refused(code), "your history row opened by a friend")
    for s in sessions:
        code, body = req("GET", f"/api/now-playing/{s}", friend)
        bodies.append(body)
        check(f"GET /api/now-playing/{s} -> {code}", refused(code), "your live session opened by a friend")
    code, body = req("GET", "/api/recent", friend)
    check("friend's Recent clips has none of yours", not set(jobs) & set(keys(js(body), "id")))
    code, body = req("GET", "/api/history", friend)
    mine = {str(r.get("row_id")) for r in rows}
    check("friend's History has none of your rows", not mine & set(keys(js(body), "row_id")))
    code, body = req("GET", "/api/now-playing", friend)
    check("friend's Now playing has none of your sessions", not set(sessions) & set(keys(js(body), "session_key")))

    print("\nC2. Library access (the test friend is shared with no libraries)")
    for rk in item_keys[:3]:
        code, body = req("GET", f"/api/library/item/{rk}", friend)
        bodies.append(body)
        check(f"GET /api/library/item/{rk} -> {code}", refused(code), "item outside the friend's libraries opened")
        code, _ = req("GET", f"/api/poster/{rk}", friend)
        check(f"GET /api/poster/{rk} -> {code}", code == 404, "poster not granted")
    code, body = req("GET", "/api/search?q=the", friend)
    n = len(set(keys(js(body), "rating_key")))
    check(f"dialogue/title search 'the' -> {n} items", n == 0, f"{n} items from libraries not shared with this friend")

    print("\nB2. Error messages a friend sees name no file paths")
    leaks = [m.group(0) for b in bodies for m in [PATH_RE.search(b or "")] if m]
    check("no paths in friend-facing errors", not leaks, ", ".join(leaks[:3]))

    if recheck:
        print("\nD. Daily access re-check")
        try:
            d = c.tautulli("get_users")
            rows = d if isinstance(d, list) else (d or {}).get("data") or []
            shared = [str(u["user_id"]) for u in rows if u.get("user_id") is not None
                      and u.get("is_active", 1) not in (0, "0")]
            out = AU.recheck(shared)
            check(f"re-check signed out the test friend (signed out: {', '.join(out) or 'none'})", TEST_ID in out)
            code, _ = req("GET", "/api/me", friend)
            check(f"test friend's session afterwards -> {code}", code == 409)     # ended, not a failed sign-in
        except Exception as e:
            check("re-check ran", False, str(e))


if __name__ == "__main__":
    main()
