"""Sign-in over HTTPS and plain HTTP: when the cookie is marked Secure, who
counts as on the owner's own network, and what plain HTTP from anywhere
else gets (nothing, and the session it carried is ended).

    python3 tools/run_tests.py test_signin_rules
"""
import os
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest import mock

_tmp = tempfile.mkdtemp()
os.environ.setdefault("SETTINGS_DB", os.path.join(_tmp, "media-clips.db"))
os.environ.setdefault("OWNER_PLEX_ID", "111")

import auth as AU  # noqa: E402
from servers import config as CFG  # noqa: E402
import test_auth as TA  # noqa: E402
from web import access as AC  # noqa: E402

FRIEND = TA.FRIEND
H = {"X-Media-Clips": "1"}


def req(peer, scheme="http", **headers):
    return NS(client=NS(host=peer), url=NS(scheme=scheme),
              headers={k.replace("_", "-"): v for k, v in headers.items()})


class Transport(unittest.TestCase):
    def test_table(self):
        swag = "172.18.0.5"
        for name, r, want in (
            ("HTTPS straight to the app", req("8.8.8.8", "https"), AC.HTTPS),
            ("a computer on the home network", req("192.168.1.9"), AC.LOCAL),
            ("this machine", req("127.0.0.1"), AC.LOCAL),
            ("IPv6 on the home network", req("fd12:3456::9"), AC.LOCAL),
            ("a tailnet address", req("100.101.102.103"), AC.LOCAL),
            ("just under the tailnet range", req("100.63.255.255"), AC.OUTSIDE),
            ("just over the tailnet range", req("100.128.0.0"), AC.OUTSIDE),
            ("a forwarded port, from the internet", req("8.8.8.8"), AC.OUTSIDE),
            ("an IPv4 address written as IPv6, public", req("::ffff:8.8.8.8"), AC.OUTSIDE),
            ("an IPv4 address written as IPv6, home", req("::ffff:192.168.1.9"), AC.LOCAL),
            ("no address at all", req(""), AC.OUTSIDE),
            ("a proxy with HTTPS", req(swag, x_real_ip="8.8.8.8", x_forwarded_proto="https"), AC.HTTPS),
            ("a proxy chain's list, browser side first", req(swag, x_forwarded_proto="https, http"), AC.HTTPS),
            ("a proxy without HTTPS, browser at home", req(swag, x_real_ip="192.168.1.4", x_forwarded_proto="http"), AC.LOCAL),
            ("a proxy without HTTPS, browser on a tailnet", req(swag, x_real_ip="100.90.1.1", x_forwarded_proto="http"), AC.LOCAL),
            ("a proxy without HTTPS, browser outside", req(swag, x_real_ip="8.8.8.8", x_forwarded_proto="http"), AC.OUTSIDE),
            ("the same, address only in X-Forwarded-For", req(swag, x_forwarded_for="192.168.1.1, 8.8.8.8", x_forwarded_proto="http"), AC.OUTSIDE),
            ("X-Forwarded-For's last entry at home", req(swag, x_forwarded_for="8.8.8.8, 192.168.1.7", x_forwarded_proto="http"), AC.LOCAL),
            ("a proxy that doesn't say HTTP or HTTPS", req(swag, x_real_ip="192.168.1.4"), AC.PROXY_UNCLEAR),
            ("the same, Cloudflare's header", req(swag, cf_connecting_ip="8.8.8.8"), AC.PROXY_UNCLEAR),
            ("the same, only Via", req(swag, via="1.1 proxy"), AC.PROXY_UNCLEAR),
            ("the header forged from outside", req("8.8.8.8", x_forwarded_proto="https", x_real_ip="192.168.1.4"), AC.OUTSIDE),
            ("only X-Forwarded-Proto: http, no address", req(swag, x_forwarded_proto="http"), AC.OUTSIDE),
            # A proxy that sets one address header passes the other through from the browser.
            ("the browser's own X-Real-IP behind Caddy", req(swag, x_real_ip="192.168.1.50", x_forwarded_for="8.8.8.8", x_forwarded_proto="http"), AC.OUTSIDE),
            ("the browser's own X-Forwarded-For behind nginx", req(swag, x_real_ip="8.8.8.8", x_forwarded_for="192.168.1.50", x_forwarded_proto="http"), AC.OUTSIDE),
            ("both headers, agreeing (SWAG)", req(swag, x_real_ip="192.168.1.4", x_forwarded_for="10.9.9.9, 192.168.1.4", x_forwarded_proto="http"), AC.LOCAL),
            ("X-Real-IP that isn't an address", req(swag, x_real_ip="A" * 5000, x_forwarded_proto="http"), AC.OUTSIDE),
            # Ranges ipaddress calls private that route across the internet, or are reserved.
            ("6to4, wrapping a public address", req("2002:808:808::1"), AC.OUTSIDE),
            ("Teredo", req("2001:0:4136:e378:8000:63bf:3fff:fdd2"), AC.OUTSIDE),
            ("a benchmarking range", req("198.18.0.1"), AC.OUTSIDE),
            ("a reserved range", req("240.0.0.1"), AC.OUTSIDE),
            ("link-local IPv6", req("fe80::1%eth0"), AC.LOCAL),
            ("a tailnet's IPv6", req("fd7a:115c:a1e0::1"), AC.LOCAL),
        ):
            self.assertEqual(AC.transport(r), want, name)
        self.assertFalse(AC._private("2002:808:808::1"))       # nor are its proxy headers believed
        self.assertFalse(AC._private("100.101.102.103"))       # a tailnet device is local, but not a proxy

    def test_repeated_header_lines(self):
        """As they arrive: a proxy that adds its own X-Forwarded-For line
        after the browser's (HAProxy), and a browser sending a header twice."""
        from starlette.requests import Request

        def raw(peer, *headers):
            return Request({"type": "http", "method": "GET", "path": "/", "scheme": "http", "query_string": b"",
                            "server": ("x", 80), "client": (peer, 1),
                            "headers": [(k.encode(), v.encode()) for k, v in headers]})
        swag = "172.18.0.5"
        r = raw(swag, ("x-forwarded-for", "192.168.1.50"), ("x-forwarded-for", "8.8.8.8"), ("x-forwarded-proto", "http"))
        self.assertEqual((AC.transport(r), AC.client_ip(r)), (AC.OUTSIDE, "8.8.8.8"))
        r = raw(swag, ("x-real-ip", "192.168.1.50"), ("x-real-ip", "8.8.8.8"), ("x-forwarded-proto", "http"))
        self.assertEqual((AC.transport(r), AC.client_ip(r)), (AC.OUTSIDE, swag))
        r = raw(swag, ("x-real-ip", "192.168.1.50"), ("x-forwarded-for", "8.8.8.8"), ("x-forwarded-proto", "http"))
        self.assertEqual((AC.transport(r), AC.client_ip(r)), (AC.OUTSIDE, swag))    # no address of the browser's choosing
        r = raw(swag, ("x-real-ip", "A" * 5000))
        self.assertEqual(AC.client_ip(r), swag)
        r = raw(swag, ("x-real-ip", " 203.0.113.9 "), ("x-forwarded-for", "1.1.1.1, 203.0.113.9"), ("x-forwarded-proto", "https"))
        self.assertEqual((AC.transport(r), AC.client_ip(r)), (AC.HTTPS, "203.0.113.9"))

    def test_cookie_is_secure_exactly_on_https(self):
        base = {"httponly": True, "samesite": "lax", "path": "/"}
        self.assertEqual(AC.cookie_opts(req("8.8.8.8", "https")), {**base, "secure": True})
        self.assertEqual(AC.cookie_opts(req("172.18.0.5", x_forwarded_proto="https")), {**base, "secure": True})
        self.assertEqual(AC.cookie_opts(req("192.168.1.9")), {**base, "secure": False})
        self.assertEqual(AC.cookie_opts(req("8.8.8.8", x_forwarded_proto="https")), {**base, "secure": False})


class OverTheWire(unittest.TestCase):
    """Through the app: the guard and the sign-in routes."""
    setUpClass = classmethod(TA.GuardTests.setUpClass.__func__)
    setUp, tearDown = TA.GuardTests.setUp, TA.GuardTests.tearDown

    def client(self, peer, base="http://clips.test", **headers):
        return self.TestClient(self.APP.app, base_url=base, client=(peer, 40000), headers=headers)

    def sign_in(self, cl, plex_id=FRIEND):
        r = cl.post("/api/auth/pin", headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        pin = r.headers["set-cookie"]
        self.plex.approve(plex_id)
        r = cl.get("/api/auth/pin")
        self.assertEqual(r.json()["state"], "signed_in", r.text)
        return pin, r.headers["set-cookie"]

    def test_plain_http_at_home_signs_in_without_secure(self):
        cl = self.client("192.168.1.9", "http://192.168.1.2:2547")
        pin, session = self.sign_in(cl)
        for c in (pin, session):
            self.assertNotIn("secure", c.lower())
            self.assertIn("httponly", c.lower())
            self.assertIn("samesite=lax", c.lower())
        self.assertEqual(cl.get("/api/me").json()["id"], FRIEND)

    def test_tailnet_counts_as_home(self):
        cl = self.client("100.101.102.103", "http://100.64.0.2:2547")
        self.sign_in(cl)
        self.assertEqual(cl.get("/api/me").status_code, 200)

    def test_https_through_a_proxy_is_secure(self):
        cl = self.client("172.18.0.5", "http://media-clips:2547", **{"X-Real-IP": "8.8.8.8", "X-Forwarded-Proto": "https"})
        r = cl.post("/api/auth/pin", headers=H)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn("secure", r.headers["set-cookie"].lower())
        direct = self.TestClient(self.APP.app, base_url="https://clips.test", client=("8.8.8.8", 40000))
        pin, session = self.sign_in(direct)
        self.assertIn("secure", session.lower())

    def test_plain_http_from_outside_is_refused_whole_and_the_session_ended(self):
        home = self.client("192.168.1.9", "http://myhome.example:2547")
        self.sign_in(home)
        token = home.cookies.get(AU.SESSION_COOKIE)
        self.assertIsNotNone(AU.session_user(token))
        away = self.client("8.8.8.8", "http://myhome.example:2547")
        away.cookies.set(AU.SESSION_COOKIE, token)
        with self.assertLogs("uvicorn.error", "WARNING") as lg:
            r = away.get("/api/me")
        self.assertEqual(r.status_code, 401)        # the page shows its sign-in screen
        self.assertEqual(r.json(), {"error": "Sign-in needs HTTPS from outside your network.", "code": "https_needed"})
        self.assertIn("arrived over plain HTTP from outside the network (8.8.8.8)", lg.output[0])
        self.assertNotIn(token, " ".join(lg.output))
        self.assertIsNone(AU.session_user(token), "the exposed session must be ended")
        self.assertEqual(home.get("/api/me").status_code, 409)      # a sign-in that was real
        # Sign-in itself, every other API path and method: refused, nothing set.
        r = away.post("/api/auth/pin", headers=H)
        self.assertEqual((r.status_code, r.json()["code"]), (403, "https_needed"))
        self.assertNotIn("set-cookie", {k.lower() for k in r.headers if "mc_pin" in r.headers.get(k, "")})
        self.assertEqual(away.get("/api/auth/pin").status_code, 403)
        self.assertEqual(self.plex.n, 1, "no PIN was asked of plex.tv for the refused sign-in")
        for m, p in (("GET", "/api/history"), ("GET", "/api/admin/settings"), ("POST", "/api/clips"),
                     ("GET", "/api/health"), ("GET", "/api/poster/1"), ("POST", "/api/auth/logout"),
                     ("GET", "/api/version")):
            r = away.request(m, p, headers=H)
            self.assertEqual((r.status_code, r.json().get("code")),
                             (403 if p.startswith("/api/auth/") else 401, "https_needed"), (m, p))
        # The page and its files still load, so the screen can say why.
        self.assertEqual(away.get("/").status_code, 200)
        self.assertEqual(away.get("/js/main.js").status_code, 200)
        self.assertEqual(away.get("/admin.html", follow_redirects=False).status_code, 307)

    def test_outside_cookie_is_ended_by_the_page_load_itself_and_never_honoured(self):
        home = self.client("192.168.1.9", "http://myhome.example:2547")
        self.sign_in(home, TA.ADMIN)
        token = home.cookies.get(AU.SESSION_COOKIE)
        away = self.client("8.8.8.8", "http://myhome.example:2547")
        away.cookies.set(AU.SESSION_COOKIE, token)
        with mock.patch.object(AU, "session_user", side_effect=AssertionError("looked up")), \
                self.assertLogs("uvicorn.error", "WARNING"):
            self.assertEqual(away.get("/admin.html", follow_redirects=False).status_code, 307)   # the owner's own page: not served
        self.assertIsNone(AU.session_user(token))

    def test_outside_through_a_proxy_without_https(self):
        cl = self.client("172.18.0.5", "http://media-clips:2547", **{"X-Real-IP": "8.8.8.8", "X-Forwarded-Proto": "http"})
        self.assertEqual(cl.post("/api/auth/pin", headers=H).status_code, 403)
        self.assertEqual(cl.get("/api/me").status_code, 401)

    def test_proxy_that_does_not_say_which_is_refused_but_nobody_signed_out(self):
        home = self.client("192.168.1.9")
        self.sign_in(home)
        token = home.cookies.get(AU.SESSION_COOKIE)
        cl = self.client("172.18.0.5", "http://media-clips:2547", **{"X-Real-IP": "192.168.1.9"})
        cl.cookies.set(AU.SESSION_COOKIE, token)
        with mock.patch.object(AC, "_proxy_warned", False), self.assertLogs("uvicorn.error", "ERROR") as lg:
            r = cl.get("/api/me")
            cl.get("/api/me")
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.json()["error"], "Sign-in needs the reverse proxy to send X-Forwarded-Proto.")
        self.assertEqual(len([x for x in lg.output if "X-Forwarded-Proto" in x]), 1, "logged once")
        self.assertEqual(cl.post("/api/auth/pin", headers=H).status_code, 403)
        self.assertIsNotNone(AU.session_user(token))

    def test_https_page_behind_a_proxy_that_sends_no_headers_gets_no_cookie(self):
        # The browser is on an HTTPS page (its Origin says so) but the app saw plain HTTP with
        # no proxy header at all: a cookie without Secure would be handed to an HTTPS site.
        cl = self.client("172.18.0.5", "http://media-clips:2547")
        with mock.patch.object(AC, "_proxy_warned", True):
            r = cl.post("/api/auth/pin", headers={**H, "Origin": "https://clips.example.com"})
        self.assertEqual((r.status_code, r.json()["code"]), (403, "https_needed"))
        self.assertNotIn("set-cookie", r.headers)
        self.assertEqual(self.plex.n, 0)
        r = cl.post("/api/auth/pin", headers={**H, "Origin": "http://192.168.1.2:2547"})
        self.assertEqual(r.status_code, 200)

    def test_health_from_inside_the_container_still_answers(self):
        cl = self.TestClient(self.APP.app, base_url="http://127.0.0.1:2547", client=("127.0.0.1", 5000))
        self.assertNotIn(cl.get("/api/health").status_code, (401, 403))
        # A proxy on this machine that sends only the scheme, or only Via, is still a proxy.
        for h in ({"X-Forwarded-Proto": "http"}, {"X-Forwarded-Proto": "https"}, {"Via": "1.1 proxy"}):
            self.assertEqual(cl.get("/api/health", headers=h).status_code, 401, h)

    def test_sign_in_limit_cant_be_dodged_with_a_made_up_address(self):
        cl = self.client("172.18.0.5", "http://media-clips:2547", **{"X-Forwarded-For": "8.8.8.8", "X-Forwarded-Proto": "https"})
        codes = [cl.post("/api/auth/pin", headers={**H, "X-Real-IP": f"192.168.7.{i}"}).status_code
                 for i in range(AU.PINS_PER_IP + 3)]
        self.assertEqual(codes[-1], 429, codes)

    def test_media_server_down_at_sign_in_says_so_and_keeps_the_approval(self):
        """The owner's account is checked like everyone's, which needs the
        media server's own ID: with it unreachable, a plain message, not a
        500, and the approved sign-in still works once it's back."""
        cl = self.TestClient(self.APP.app, base_url="https://clips.test")
        self.assertEqual(cl.post("/api/auth/pin", headers=H).status_code, 200)
        self.plex.approve(TA.ADMIN)
        with mock.patch.object(AU, "_machine_id", None), mock.patch.object(CFG, "PLEX_URL", "http://127.0.0.1:9"):
            self.patches[1].stop()                       # the real machine_id, with the server unreachable
            try:
                r = cl.get("/api/auth/pin")
            finally:
                self.patches[1].start()
        self.assertEqual((r.status_code, r.json()), (502, {"error": "Can't reach the media server. Try again."}))
        r = cl.get("/api/auth/pin")
        self.assertEqual(r.json()["state"], "signed_in", r.text)

    def test_an_unexpected_error_still_carries_the_security_headers(self):
        cl = self.TestClient(self.APP.app, base_url="https://clips.test", raise_server_exceptions=False)
        cl.post("/api/auth/pin", headers=H)
        self.plex.approve(FRIEND)
        cl.get("/api/auth/pin")
        with mock.patch.object(self.APP.ASI, "_me_view", side_effect=RuntimeError("boom")), \
                mock.patch.object(self.APP.CM, "_report_server", lambda *a, **k: None):
            r = cl.get("/api/me")
        self.assertEqual(r.status_code, 500)
        for k, v in (("x-frame-options", "DENY"), ("content-security-policy", "frame-ancestors 'none'"),
                     ("x-content-type-options", "nosniff"), ("referrer-policy", "same-origin")):
            self.assertEqual(r.headers.get(k), v, k)


if __name__ == "__main__":
    unittest.main()
