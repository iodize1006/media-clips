"""Sign-in tests: PIN flow, sessions and the guard, with plex.tv faked.

    python3 tools/run_tests.py test_auth
"""
import os
import tempfile
import unittest
from unittest import mock

_tmp = tempfile.mkdtemp()
os.environ["SETTINGS_DB"] = os.path.join(_tmp, "media-clips.db")
os.environ.setdefault("OWNER_PLEX_ID", "111")

import auth as AU  # noqa: E402
import servers as MS  # noqa: E402
import clipper as c  # noqa: E402
import as_owner  # noqa: E402

# Inside the container OWNER_PLEX_ID is the real one, so take the owner
# from clipper rather than assuming 111.
if not c.OWNER_PLEX_ID:            # clipper may have been imported before the env above was set
    c.OWNER_PLEX_ID = "111"
ADMIN, FRIEND, STRANGER = c.OWNER_PLEX_ID, "222", "333"
MACHINE = "machine-abc"


def _own_db(t):
    """auth may have been imported (by another file) with another DB and owner ID."""
    for name, v in (("DB_PATH", os.path.join(_tmp, "media-clips.db")), ("_ready", False)):
        p = mock.patch.object(AU, name, v); p.start(); t.addCleanup(p.stop)
    p = mock.patch.object(c, "OWNER_PLEX_ID", ADMIN); p.start(); t.addCleanup(p.stop)
    # Another test file may have made every request the owner's (as_owner): these test the real lookup.
    p = mock.patch.object(AU, "session_user", as_owner.REAL); p.start(); t.addCleanup(p.stop)


class FakePlex:
    """plex.tv as the PIN flow sees it. approve(pin, plex_id) marks a PIN
    claimed by that account; tokens are 'tok-<id>'."""

    def __init__(self):
        self.pins, self.n = {}, 0
        self.access = {ADMIN, FRIEND}
        self.owned = {ADMIN: True, FRIEND: False}     # how plex.tv marks this server in each account's list

    def approve(self, plex_id):
        self.pins[self.n]["authToken"] = f"tok-{plex_id}"

    def __call__(self, path, method="GET", token=None, data=None):
        if path == "/api/v2/pins" and method == "POST":
            self.n += 1
            self.pins[self.n] = {"id": self.n, "code": f"code{self.n}", "authToken": None}
            return dict(self.pins[self.n])
        if path.startswith("/api/v2/pins/"):
            return dict(self.pins.get(int(path.rsplit("/", 1)[1])) or {}) or None
        who = token.split("-", 1)[1]
        if path == "/api/v2/user":
            return {"id": who, "username": f"user{who}", "thumb": f"https://plex.tv/a/{who}"}
        if path.startswith("/api/v2/resources"):
            if who not in self.access:
                return [{"clientIdentifier": "other", "owned": True}]
            return [{"clientIdentifier": MACHINE, **({"owned": self.owned[who]} if who in self.owned else {})}]
        raise AssertionError(path)


class AuthTests(unittest.TestCase):
    def setUp(self):
        self.plex = FakePlex()
        self.p1 = mock.patch.object(AU, "_plex_tv", self.plex)
        self.p2 = mock.patch.object(AU, "machine_id", lambda: MACHINE)
        self.p1.start(); self.p2.start()
        _own_db(self)
        con = AU._connect()
        for t in ("sessions", "users", "pins"):
            con.execute(f"DELETE FROM {t}")
        con.commit(); con.close()

    def tearDown(self):
        self.p1.stop(); self.p2.stop()

    def sign_in(self, plex_id, ip="1.2.3.4"):
        pre, url = AU.start_pin(ip)
        self.assertIn(f"code={'code%d' % self.plex.n}", url)
        self.assertEqual(AU.poll_pin(pre)[0], "pending")
        self.plex.approve(plex_id)
        return pre, AU.poll_pin(pre, ip, "test")

    def test_friend_signs_in(self):
        _, (state, (session, user)) = self.sign_in(FRIEND)
        self.assertEqual(state, "signed_in")
        self.assertEqual(user["id"], FRIEND)
        self.assertFalse(user["admin"])
        self.assertEqual(AU.session_user(session)["username"], "user222")

    def test_admin_is_admin(self):
        _, (_, (session, user)) = self.sign_in(ADMIN)
        self.assertTrue(user["admin"])

    def test_owner_id_must_be_the_account_that_owns_the_server(self):
        """An OWNER_PLEX_ID mistyped as another real account's ID: that
        account isn't let in as the owner. Not listed on plex.tv at all, or
        listed as someone else's server (a user it's shared with): denied."""
        self.plex.access.discard(ADMIN)
        with self.assertLogs("uvicorn.error", "WARNING") as lg:
            _, (state, msg) = self.sign_in(ADMIN)
        self.assertEqual(state, "denied")
        self.assertIn("is OWNER_PLEX_ID, but", lg.output[0])
        self.plex.access.add(ADMIN)
        self.plex.owned[ADMIN] = False
        self.assertEqual(self.sign_in(ADMIN)[1][0], "denied")
        con = AU._connect()
        self.assertEqual(con.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 0)
        con.close()
        del self.plex.owned[ADMIN]          # an answer without the field: listed is enough
        self.assertEqual(self.sign_in(ADMIN)[1][0], "signed_in")

    def test_a_session_ends_30_days_after_sign_in_even_in_use(self):
        _, (_, (session, _)) = self.sign_in(FRIEND)
        con = AU._connect()
        con.execute("UPDATE sessions SET created = created - ?", (29 * 86400,)); con.commit()
        self.assertIsNotNone(AU.session_user(session))
        con.execute("UPDATE sessions SET created = created - ?", (2 * 86400,)); con.commit()   # last_seen is now
        self.assertIsNone(AU.session_user(session))
        self.assertEqual(con.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 0)
        con.close()

    def test_numeric_plex_id_is_the_same_owner(self):
        real = self.plex.__call__
        def as_int(path, **kw):
            r = real(path, **kw)
            return {**r, "id": int(r["id"])} if path == "/api/v2/user" else r
        with mock.patch.object(AU, "_plex_tv", side_effect=lambda path, method="GET", token=None, data=None:
                               as_int(path, method=method, token=token, data=data)):
            _, (state, (_, user)) = self.sign_in(ADMIN)
        self.assertEqual(state, "signed_in")
        self.assertTrue(user["admin"])

    def test_stranger_denied_no_session(self):
        _, (state, msg) = self.sign_in(STRANGER)
        self.assertEqual(state, "denied")
        self.assertIn("doesn't have access", msg)
        con = AU._connect()
        self.assertEqual(con.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 0)

    def test_pin_single_use_and_unknown(self):
        pre, (state, _) = self.sign_in(FRIEND)
        self.assertEqual(AU.poll_pin(pre)[0], "expired")
        self.assertEqual(AU.poll_pin("nonsense")[0], "expired")
        self.assertEqual(AU.poll_pin(None)[0], "expired")

    def test_no_token_stored(self):
        self.sign_in(FRIEND)
        con = AU._connect()
        dump = "\n".join(con.iterdump())
        self.assertNotIn("tok-", dump)

    def test_session_hashed_and_logout(self):
        _, (_, (session, _)) = self.sign_in(FRIEND)
        con = AU._connect()
        self.assertNotIn(session, "\n".join(con.iterdump()))
        AU.end_session(session)
        self.assertIsNone(AU.session_user(session))

    def test_blocked(self):
        _, (_, (session, _)) = self.sign_in(FRIEND)
        con = AU._connect()
        con.execute("UPDATE users SET blocked=1 WHERE plex_id=?", (FRIEND,)); con.commit()
        self.assertIsNone(AU.session_user(session))
        _, (state, _) = self.sign_in(FRIEND)
        self.assertEqual(state, "denied")

    def test_expiry(self):
        _, (_, (session, _)) = self.sign_in(FRIEND)
        con = AU._connect()
        con.execute("UPDATE sessions SET last_seen = last_seen - ?", (31 * 86400,)); con.commit()
        self.assertIsNone(AU.session_user(session))

    def test_pin_rate_limit(self):
        for _ in range(AU.PINS_PER_IP):
            AU.start_pin("9.9.9.9")
        with self.assertRaises(AU.AuthError) as e:
            AU.start_pin("9.9.9.9")
        self.assertEqual(e.exception.status, 429)
        AU.start_pin("8.8.8.8")    # another IP is fine


class GuardTests(unittest.TestCase):
    """The middleware in app.py, through FastAPI's test client."""

    @classmethod
    def setUpClass(cls):
        try:
            from fastapi.testclient import TestClient
            import app as APP
        except Exception as e:   # pragma: no cover - needs the app's deps
            raise unittest.SkipTest(f"app not importable here: {e}")
        cls.APP, cls.TestClient = APP, TestClient

    def setUp(self):
        self.plex = FakePlex()
        self.patches = [mock.patch.object(AU, "_plex_tv", self.plex),
                        mock.patch.object(AU, "machine_id", lambda: MACHINE)]
        for p in self.patches:
            p.start()
        _own_db(self)
        self.c = self.TestClient(self.APP.app, base_url="https://testserver")

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def login(self, client, plex_id):
        H = {"X-Media-Clips": "1"}
        r = client.post("/api/auth/pin", headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.plex.approve(plex_id)
        r = client.get("/api/auth/pin")
        self.assertEqual(r.json()["state"], "signed_in", r.text)

    def test_no_401_outside_the_api(self):
        """An iPhone fetches icons without cookies: a 401 for each (nine at
        once) gets its address banned by a proxy's fail2ban. The icon under
        every name it asks for is public; any other non-API path signed out
        is a 404."""
        for p in ("/apple-touch-icon.png", "/apple-touch-icon-precomposed.png",
                  "/apple-touch-icon-160x160.png", "/apple-touch-icon-160x160-precomposed.png"):
            r = self.c.get(p)
            self.assertEqual(r.status_code, 200, p)
            self.assertEqual(r.headers["content-type"], "image/png", p)
        for p in ("/robots.txt", "/.well-known/x", "/admin.css", "/nothing.png"):
            self.assertEqual(self.c.get(p).status_code, 404, p)
        self.assertEqual(self.c.get("/api/me").status_code, 401)

    def test_unauthenticated(self):
        self.assertEqual(self.c.get("/api/recent").status_code, 401)
        self.assertEqual(self.c.get("/api/me").status_code, 401)
        self.assertEqual(self.c.get("/api/admin/settings").status_code, 401)
        self.assertEqual(self.c.get("/admin", follow_redirects=False).status_code, 307)
        self.assertEqual(self.c.get("/").status_code, 200)
        self.assertEqual(self.c.get("/manifest.json").status_code, 200)
        # The page's stylesheet and modules: the sign-in screen needs them.
        for path in ("/app.css", "/js/main.js", "/js/clip/clip.js"):
            r = self.c.get(path)
            self.assertEqual(r.status_code, 200, path)
            self.assertEqual(r.headers.get("cache-control"), "no-cache", path)
        self.assertEqual(self.c.get("/js/nope.js").status_code, 404)

    def test_page_files_compressed(self):
        # The page's files go gzipped to a browser that takes it; API answers don't.
        r = self.c.get("/js/clip/clip.js", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(r.headers.get("content-encoding"), "gzip")
        self.assertEqual(r.headers.get("cache-control"), "no-cache")
        self.assertIn("load order", r.text)                  # decoded by the client: the real file
        r = self.c.get("/api/me", headers={"Accept-Encoding": "gzip"})
        self.assertIsNone(r.headers.get("content-encoding"))

    def test_csrf_header(self):
        self.assertEqual(self.c.post("/api/auth/pin").status_code, 403)

    def test_friend(self):
        self.login(self.c, FRIEND)
        me = self.c.get("/api/me").json()
        self.assertEqual((me["id"], me["admin"]), (FRIEND, False))
        self.assertEqual(self.c.get("/api/admin/settings").status_code, 403)
        self.assertEqual(self.c.get("/api/health").status_code, 403)
        self.assertEqual(self.c.get("/api/recent").status_code, 200)
        self.assertEqual(self.c.post("/api/auth/logout", headers={"X-Media-Clips": "1"}).status_code, 200)
        self.assertEqual(self.c.get("/api/me").status_code, 401)      # its cookie went with it

    def test_a_page_left_open_is_not_a_failed_sign_in(self):
        """A sign-in ended from elsewhere: the open page's requests are
        refused with a 409 that names the reason, which ban tools don't
        count. A made-up cookie, or none, still gets the 401 they do."""
        H = {"X-Media-Clips": "1"}
        self.addCleanup(AU.update_user, FRIEND, blocked=False)

        def end_by_block():
            AU.update_user(FRIEND, blocked=True)
            AU.update_user(FRIEND, blocked=False)

        def end_by_age():
            con = AU._connect()
            con.execute("UPDATE sessions SET created = created - ?", (31 * 86400,))
            con.commit(); con.close()

        for how in (lambda: AU.end_user_sessions(FRIEND), end_by_block, end_by_age,
                    lambda: AU.end_session(self.c.cookies.get(AU.SESSION_COOKIE))):
            self.c.cookies.clear()
            self.login(self.c, FRIEND)
            self.assertEqual(self.c.get("/api/recent").status_code, 200)
            how()
            for m, p in (("GET", "/api/recent"), ("GET", "/api/now-playing"), ("POST", "/api/telemetry"),
                         ("GET", "/api/admin/settings")):
                r = self.c.request(m, p, headers=H)
                self.assertEqual((r.status_code, r.json()), (409, {"error": "Sign in to continue.", "code": "signed_out"}), p)
            self.assertEqual(self.c.get("/admin", follow_redirects=False).status_code, 307)
            self.assertEqual(self.c.get("/api/poster/1").status_code, 404)
            self.assertEqual(self.c.get("/api/auth/me").json(), {"signed_in": False})
        old = self.c.cookies.get(AU.SESSION_COOKIE)
        self.c.cookies.clear()
        self.assertEqual(self.c.get("/api/recent").status_code, 401)
        self.c.cookies.set(AU.SESSION_COOKIE, "made-up")
        self.assertEqual(self.c.get("/api/recent").status_code, 401)
        self.c.cookies.clear()
        self.c.cookies.set(AU.SESSION_COOKIE, old)
        con = AU._connect()                           # past the cookie's own lifetime: forgotten
        con.execute("UPDATE ended_sessions SET at = at - ?", (31 * 86400,)); con.commit(); con.close()
        self.assertEqual(self.c.get("/api/recent").status_code, 401)

    def test_ended_sessions_are_pruned_and_hold_no_token(self):
        AU._connect().close()
        con = AU._connect()
        con.execute("DELETE FROM ended_sessions")
        con.execute("INSERT INTO ended_sessions VALUES ('old', 1)"); con.commit()
        self.login(self.c, FRIEND)
        token = self.c.cookies.get(AU.SESSION_COOKIE)
        AU.end_session(token)
        rows = [r["id_hash"] for r in con.execute("SELECT id_hash FROM ended_sessions")]
        con.close()
        self.assertEqual(rows, [AU._hash(token)])

    def test_admin(self):
        self.login(self.c, ADMIN)
        self.assertTrue(self.c.get("/api/me").json()["admin"])
        self.assertEqual(self.c.get("/api/admin/settings").status_code, 200)

    def test_friend_scoping(self):
        """Rows, images, vault and errors for an account that isn't the owner's."""
        A = self.APP
        self.login(self.c, FRIEND)
        H = {"X-Media-Clips": "1"}

        def fake_tautulli(cmd, **kw):
            if cmd == "get_history":
                if kw.get("user_id") != FRIEND:
                    return {"data": []}
                return {"data": [{"row_id": 7, "rating_key": 50, "grandparent_rating_key": 40,
                                  "media_type": "episode", "date": 1760000000, "percent_complete": 90,
                                  "grandparent_title": "Show", "title": "Ep", "parent_media_index": 1,
                                  "media_index": 2}], "recordsFiltered": 1}
            raise AssertionError(cmd)
        with mock.patch.object(MS.tautulli, "call", fake_tautulli):
            # Images: nothing until the server has shown it.
            self.assertFalse(A.AC.may_see(FRIEND, "poster", 40))
            r = self.c.get("/api/history")
            self.assertEqual(r.status_code, 200, r.text)
            self.assertTrue(A.AC.may_see(FRIEND, "poster", 40))
            self.assertFalse(A.AC.may_see(FRIEND, "poster", 41))
            self.assertEqual(self.c.get("/api/poster/41").status_code, 404)
            self.assertEqual(self.c.get("/api/thumb/999/10").status_code, 404)
            # Someone else's history row.
            r = self.c.get("/api/play/8?rating_key=50")
            self.assertEqual(r.status_code, 404)
            self.assertNotIn("/", r.json()["error"].replace("n't", ""))
        # Vault: refused.
        r = self.c.post("/api/clips", headers=H, json={"library_key": 50, "start": 0, "end": 5, "vault": True})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.c.post("/api/jobs/abc/keep", headers=H).status_code, 403)
        # Another account's job: 404, not 403.
        self.assertEqual(self.c.get("/api/jobs/nope").status_code, 404)

    def test_now_frame(self):
        """History's big Now playing card: the frame of the account's own
        session only, from the session's file; a moved-on session is re-read."""
        import types
        import clipper as c
        from starlette.responses import Response
        A = self.APP
        self.login(self.c, FRIEND)
        sessions = [{"session_key": "8", "user_id": ADMIN, "rating_key": "50"},
                    {"session_key": "9", "user_id": FRIEND, "rating_key": "60"}]
        opened = []

        def inspect_session(sk, uid=None):
            s = c.find_session(sk, uid)
            opened.append(s["rating_key"])
            return types.SimpleNamespace(rating_key=s["rating_key"], part={"id": int(s["rating_key"]) * 10}), s
        fake = lambda cmd, **kw: {"sessions": sessions} if cmd == "get_activity" else {}
        A.PX._items.clear(); A.APL._frame_parts.clear()
        with mock.patch.object(MS.tautulli, "call", fake), mock.patch.object(c, "inspect_session", inspect_session), \
                mock.patch.object(A.APL, "_thumb_bytes", lambda pid, sec: Response(f"{pid}@{sec}")):
            self.assertEqual(self.c.get("/api/now-playing/8/frame/10").status_code, 404)     # someone else's
            r = self.c.get("/api/now-playing/9/frame/184?rk=60")
            self.assertEqual((r.status_code, r.text), (200, "600@184"))
            self.assertEqual(self.c.get("/api/now-playing/9/frame/190?rk=60").text, "600@190")
            self.assertEqual(opened, ["60"])                                                 # cached
            sessions[1]["rating_key"] = "61"                                                 # next episode
            self.assertEqual(self.c.get("/api/now-playing/9/frame/5?rk=61").text, "610@5")
            self.assertEqual(opened, ["60", "61"])
            # The session's cached item (what an open Clip screen exports) is left alone.
            self.assertEqual(A.PX._items[(FRIEND, "session", "9")][1].rating_key, "60")
        A.PX._items.clear(); A.APL._frame_parts.clear()

    def test_scrub(self):
        s = self.APP.CM.scrub("ffmpeg exited 1:\n/data/media/movies/X (2020)/X.mkv: bad")
        self.assertEqual(s, "ffmpeg exited 1:")
        self.assertEqual(self.APP.CM.scrub("can't read /share/.staging/a b.mp4 now"), "can't read … now")
        self.assertEqual(self.APP.CM.scrub("bad file /data/media/movies/The Rusty Anchor (2021)/x.mkv"), "bad file …")

    def test_who_am_i_signed_out_is_not_a_401(self):
        """The page's first question. A 401 per page load reads as failed
        sign-ins to a proxy's fail2ban: a few reloads of the sign-in screen
        would ban the visitor's address."""
        r = self.c.get("/api/auth/me")
        self.assertEqual((r.status_code, r.json()), (200, {"signed_in": False}))
        self.c.cookies.set(AU.SESSION_COOKIE, "not-a-session")
        r = self.c.get("/api/auth/me")
        self.assertEqual((r.status_code, r.json()), (200, {"signed_in": False}))
        self.c.cookies.clear()
        self.login(self.c, FRIEND)
        me, same = self.c.get("/api/auth/me").json(), self.c.get("/api/me").json()
        self.assertEqual(me.pop("signed_in"), True)
        self.assertEqual(me, same)
        self.assertEqual((me["id"], me["admin"]), (FRIEND, False))
        self.addCleanup(AU.update_user, FRIEND, blocked=False)
        AU.update_user(FRIEND, blocked=True)                  # a blocked account is nobody
        self.assertEqual(self.c.get("/api/auth/me").json(), {"signed_in": False})

    def test_auth_mode_is_ignored(self):
        """Sign-in can't be turned off: AUTH_MODE=off in the environment
        changes nothing, and start logs one line saying so."""
        with mock.patch.dict(os.environ, {"AUTH_MODE": "off"}):
            self.c.cookies.clear()
            self.assertEqual(self.c.get("/api/history").status_code, 401)
            self.assertEqual(self.c.get("/api/me").status_code, 401)
            self.assertEqual(self.c.get("/api/admin/settings").status_code, 401)
            self.assertEqual(AU.old_setting_note(), "AUTH_MODE is ignored: sign-in is always on.")
        env = {k: x for k, x in os.environ.items() if k != "AUTH_MODE"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertIsNone(AU.old_setting_note())
        self.assertFalse(hasattr(AU, "enabled"))
        self.assertFalse(hasattr(AU, "admin_user"))
        self.login(self.c, FRIEND)
        self.assertNotIn("auth", self.c.get("/api/me").json())


class SecurityTests(unittest.TestCase):
    """Paths, body limits, client addresses, image grants, scrubbed errors
    and the stills limit."""
    setUpClass = classmethod(GuardTests.setUpClass.__func__)
    setUp, tearDown, login = GuardTests.setUp, GuardTests.tearDown, GuardTests.login

    H = {"X-Media-Clips": "1"}

    def test_admin_html_and_dot_segments(self):
        for p in ("/js/%2e%2e/admin.html", "/admin.html"):
            self.assertIn(self.c.get(p, follow_redirects=False).status_code, (307, 401, 404), p)
        self.assertEqual(self.c.get("/mockup.html").status_code, 404)   # not public (signed out, only /api answers 401), and not in static/
        self.login(self.c, FRIEND)
        self.assertEqual(self.c.get("/admin.html").status_code, 403)
        for p in ("/js/%2e%2e/admin.html", "/api/admin/./settings"):
            self.assertIn(self.c.get(p).status_code, (403, 404), p)
        for p in ("/docs", "/redoc", "/openapi.json"):
            self.assertEqual(self.c.get(p).status_code, 404, p)

    def raw(self, method, rawpath, cookie=None, headers=(), chunks=(b"",)):
        """A request with the path exactly as sent (TestClient tidies it):
        the path decoded once, as uvicorn does."""
        import asyncio
        import urllib.parse
        path, _, q = rawpath.partition("?")
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
                 "scheme": "https", "path": urllib.parse.unquote(path), "raw_path": path.encode(),
                 "query_string": q.encode(), "root_path": "", "client": ("203.0.113.9", 1234),
                 "server": ("testserver", 443),
                 "headers": [(b"host", b"testserver")] + ([(b"cookie", cookie.encode())] if cookie else [])
                 + [(k.encode(), v.encode()) for k, v in headers]}
        out, msgs = {"status": None, "body": b""}, list(chunks)

        async def receive():
            if msgs:
                b = msgs.pop(0)
                return {"type": "http.request", "body": b, "more_body": bool(msgs)}
            await asyncio.sleep(3600)

        async def send(m):
            if m["type"] == "http.response.start":
                out["status"] = m["status"]
            elif m["type"] == "http.response.body":
                out["body"] += m.get("body", b"")
        asyncio.run(asyncio.wait_for(self.APP.app(scope, receive, send), 20))
        return out["status"], out["body"]

    def test_raw_paths_the_guard_and_router_could_read_differently(self):
        cookie = None
        for who in ("anon", "friend"):
            if who == "friend":
                self.login(self.c, FRIEND)
                cookie = "; ".join(f"{k}={v}" for k, v in self.c.cookies.items())
            for p in ("/js%252fa%252fb/../admin.html", "/admin.html/", "/admin.html/b%252fc/..", "//admin.html",
                      "/./admin.html", "/x/../admin.html", "/js/..%252fadmin.html", "/admin.html%00",
                      "/api/jobs/a%252f..%252f..%252f..%252fjs%252fx",
                      "/api/admin/diagnostics/error/a%252f..%252f..%252f..%252f..%252f..%252fjs%252fx"):
                st, body = self.raw("GET", p, cookie)
                self.assertNotEqual(st, 200, (who, p))
                self.assertNotIn(b"<html", body, (who, p))
                self.assertLess(st, 500, (who, p))
            st, _ = self.raw("POST", "/api/jobs/a%252f..%252f..%252f..%252fjs%252fx/keep", cookie)
            self.assertIn(st, (401, 403, 404), who)

    def test_chunked_over_limit_is_413_on_model_routes(self):
        self.login(self.c, FRIEND)
        cookie = "; ".join(f"{k}={v}" for k, v in self.c.cookies.items())
        st, body = self.raw("PUT", "/api/seen", cookie, [("x-media-clips", "1"), ("content-type", "application/json")],
                            [b'{"x":"'] + [b"a" * 100_000] * 12 + [b'"}'])
        self.assertEqual(st, 413, body)

    def test_csrf_header_checked_before_sign_in(self):
        r = self.c.post("/api/admin/index/stop", headers={"Origin": "https://evil.example"})
        self.assertEqual(r.status_code, 403)

    def test_body_limits(self):
        self.login(self.c, FRIEND)
        big = b'{"x":"' + b"a" * 1_100_000 + b'"}'
        r = self.c.post("/api/seen", headers={**self.H, "Content-Type": "application/json"}, content=big)
        self.assertEqual(r.status_code, 413, r.text)

        def chunks(n, size):                            # chunked: no Content-Length at all
            yield b'{"events":[],"x":"'
            for _ in range(n):
                yield b"a" * size
            yield b'"}'
        r = self.c.post("/api/telemetry", headers={**self.H, "Content-Type": "application/json"},
                        content=chunks(40, 10_000))
        self.assertEqual(r.status_code, 413, r.text)
        r = self.c.post("/api/telemetry", headers=self.H, json={"events": []})
        self.assertEqual(r.status_code, 200, r.text)

    def test_nan_and_inf(self):
        self.login(self.c, FRIEND)
        r = self.c.post("/api/clips", headers={**self.H, "Content-Type": "application/json"},
                        content=b'{"library_key": 1, "start": NaN, "end": 5}')
        self.assertEqual(r.status_code, 422, r.text)
        self.assertNotIn("NaN", r.text)
        self.assertNotIn("input", r.text)
        for q in ("t=inf", "t=1e309", "t=nan"):
            r = self.c.get(f"/api/still?{q}&library_key=1")
            self.assertEqual(r.status_code, 422, (q, r.text))

    def test_client_ip(self):
        from types import SimpleNamespace as NS
        req = lambda peer, real, xff=None: NS(client=NS(host=peer), headers={
            k: v for k, v in (("x-real-ip", real), ("x-forwarded-for", xff)) if v})
        A = self.APP
        self.assertEqual(A.AC.client_ip(req("172.18.0.5", "203.0.113.9")), "203.0.113.9")   # SWAG on the network
        self.assertEqual(A.AC.client_ip(req("8.8.4.4", "10.9.9.9")), "8.8.4.4")    # forged from outside
        self.assertEqual(A.AC.client_ip(req("8.8.4.4", None)), "8.8.4.4")
        # A proxy that sends only X-Forwarded-For (Caddy, Traefik, Cloudflare Tunnel): its own
        # entry is the last one. Earlier entries are whatever the browser sent.
        self.assertEqual(A.AC.client_ip(req("172.18.0.5", None, "10.0.0.1, 203.0.113.9")), "203.0.113.9")
        self.assertEqual(A.AC.client_ip(req("172.18.0.5", None, "203.0.113.9:4711")), "203.0.113.9")
        self.assertEqual(A.AC.client_ip(req("172.18.0.5", None, "[2001:db8::7]:4711")), "2001:db8::7")
        self.assertEqual(A.AC.client_ip(req("172.18.0.5", None, "nonsense")), "172.18.0.5")
        self.assertEqual(A.AC.client_ip(req("8.8.4.4", None, "10.9.9.9")), "8.8.4.4")

    def test_health_loopback_only_without_proxy_headers(self):
        c = self.TestClient(self.APP.app, base_url="https://testserver", client=("127.0.0.1", 5000))
        with mock.patch.object(self.APP, "_health", lambda: {"ok": True}, create=True):
            self.assertEqual(c.get("/api/health", headers={"X-Forwarded-For": "203.0.113.9"}).status_code, 401)
            self.assertEqual(c.get("/api/health", headers={"CF-Connecting-IP": "203.0.113.9"}).status_code, 401)
            self.assertNotEqual(c.get("/api/health").status_code, 401)

    def test_poster_grant_only_from_image_fields(self):
        A = self.APP
        A.AC.granted("424242", {"q": "/api/poster/700", "rows": [{"title": "/api/poster/701"}]})
        self.assertFalse(A.AC.may_see("424242", "poster", 700))
        self.assertFalse(A.AC.may_see("424242", "poster", 701))
        A.AC.granted("424242", {"rows": [{"poster": "/api/poster/702"}], "thumbs": [], "thumb": "/api/poster/703?w=1"})
        self.assertTrue(A.AC.may_see("424242", "poster", 702))
        self.assertTrue(A.AC.may_see("424242", "poster", 703))

    def test_report_needs_library_access(self):
        import libaccess as LA
        A = self.APP
        self.login(self.c, FRIEND)
        m = {"ratingKey": "700", "title": "Secret", "type": "movie", "Media": [{"Part": [{"file": "/x.mkv"}]}]}
        with mock.patch.object(A.PX, "_metas", lambda keys: {"700": m}), \
                mock.patch.object(LA, "ok", lambda acct, meta: False):
            r = self.c.post("/api/index/report", headers=self.H, json={"rating_key": "700", "reason": "wrong"})
        self.assertEqual(r.status_code, 404, r.text)

    def test_paths_scrubbed_on_any_root(self):
        A = self.APP
        for root in ("/media/Movies", "/srv/films", "/volume1/video", "/data/media/movies"):
            msg = f"file not found (removed or upgraded?): {root}/Secret Film (2020)/Secret.Film.2020.mkv"
            self.assertNotIn("Secret.Film", A.CM.scrub(msg), root)
        j = {"id": "p", "acct": FRIEND, "state": "error", "progress": 0, "start": 0, "end": 1,
             "error": "preview render failed: Error opening input: /media/Movies/X/Secret.mkv: I/O error\nmore"}
        self.assertNotIn("Secret.mkv", A.PV._preview_view(j)["error"])
        self.assertIn("Secret.mkv", A.PV._preview_view({**j, "acct": str(A.c.OWNER_PLEX_ID)})["error"])

    def test_report_query_blanks_typed_text(self):
        q = self.APP.CM._report_query("q=my+very+private+words&scope=2&search=abc&name=Mayas+Birthday"
                                   "&at_parts=Show+Name&library_key=12345&t=61.5&wide=1&flag")
        for word in ("private", "abc", "Birthday", "Show"):
            self.assertNotIn(word, q)
        for kept in ("q=<21 chars>", "scope=2", "name=<14 chars>", "library_key=12345", "t=61.5", "wide=1", "flag"):
            self.assertIn(kept, q)

    def test_still_gate(self):
        A = self.APP
        with mock.patch.object(A.PV, "STILL_AT_ONCE", 1):
            with A.PV._still_gate("55555"):
                with self.assertRaises(A.c.ClipError) as e:
                    with A.PV._still_gate("55555"):
                        pass
                self.assertEqual(e.exception.status, 429)
                with A.PV._still_gate("66666"):       # another account isn't held up
                    pass
        A.PV._still_times.pop("55555", None)
        with mock.patch.object(A.PV, "STILL_RATE", (4, 60)):
            for _ in range(2):
                with A.PV._still_gate("55555"):
                    pass
            with self.assertRaises(A.c.ClipError):    # anyone but the owner gets half
                with A.PV._still_gate("55555"):
                    pass
        self.assertEqual(A.PV._still_running, {})


if __name__ == "__main__":
    unittest.main()
