"""Every route the app has, asked for by someone who shouldn't get it.

Walks the app's own route table (so a route added later is covered without
anyone remembering to list it): signed out, nothing but the public paths
answers; signed in as an ordinary user, nothing under the owner's paths
answers. The owner's paths are the ones the guard itself names (/admin,
/api/admin/, /api/health): an owner-only route put anywhere else needs its
own test, as does who may see which object behind a route.

    python3 tools/run_tests.py test_routes_guard
"""
import os
import re
import tempfile
import unittest
from unittest import mock

_tmp = tempfile.mkdtemp()
os.environ.setdefault("SETTINGS_DB", os.path.join(_tmp, "media-clips.db"))
os.environ.setdefault("OWNER_PLEX_ID", "111")

import test_auth as TA  # noqa: E402
import servers as MS  # noqa: E402

H = {"X-Media-Clips": "1"}
METHODS = ("GET", "POST", "PUT", "DELETE", "PATCH")
# Signed out, only these may answer with anything but a refusal. A new public
# route has to be added here on purpose.
PUBLIC = {"/", "/index.html", "/signed-in.html", "/api/auth/pin", "/api/auth/logout", "/api/auth/me",
          "/apple-touch-icon1.png", "/manifest.json"}      # the app's name and icons, read before sign-in
OWNER_ONLY = re.compile(r"^/(admin$|admin\.html$|api/admin/|api/health$)")


def flat(routes):
    for r in routes:
        inner = getattr(r, "original_router", None)
        if inner is not None:
            yield from flat(inner.routes)
        else:
            yield r


class EveryRoute(unittest.TestCase):
    setUpClass = classmethod(TA.GuardTests.setUpClass.__func__)
    setUp, tearDown, login = TA.GuardTests.setUp, TA.GuardTests.tearDown, TA.GuardTests.login

    def routes(self):
        out = set()
        for r in flat(self.APP.app.router.routes):
            path = getattr(r, "path", None)
            if not path or not getattr(r, "methods", None):
                continue                                # the static mount: test_auth covers its files
            out.add(re.sub(r"\{[^}]+\}", "1", path))
        self.assertGreater(len(out), 60, "the route table wasn't read")
        return sorted(out) + ["/admin", "/admin.html"]

    def test_signed_out(self):
        for path in self.routes():
            for m in METHODS:
                r = self.c.request(m, path, headers=H, follow_redirects=False)
                if path in PUBLIC:
                    continue
                self.assertIn(r.status_code, (307, 401, 404, 405), (m, path, r.text[:200]))
                if path.startswith("/api/") and r.status_code != 405:
                    want = 404 if path.startswith(("/api/poster/", "/api/thumb/")) else 401
                    self.assertEqual(r.status_code, want, (m, path))

    def test_signed_out_reaches_no_handler(self):
        """Not only the status: the route's own code never runs."""
        from fastapi.routing import APIRoute
        reached, real = [], APIRoute.handle

        async def spy(route, scope, receive, send):
            if re.sub(r"\{[^}]+\}", "1", route.path) not in PUBLIC:
                reached.append((scope["method"], route.path))
            return await real(route, scope, receive, send)
        with mock.patch.object(APIRoute, "handle", spy):
            for path in self.routes():
                for m in METHODS:
                    self.c.request(m, path, headers=H, follow_redirects=False)
            self.assertEqual(reached, [])
            self.login(self.c, TA.FRIEND)               # and the spy does see a request that's let in
            self.c.get("/api/me")
            self.assertEqual(reached, [("GET", "/api/me")])

    def test_ordinary_user_gets_nothing_of_the_owners(self):
        self.login(self.c, TA.FRIEND)
        import clipper as c
        seen = 0
        with mock.patch.object(MS.tautulli, "call", side_effect=c.TautulliError("down", "unreachable")):
            for path in self.routes():
                if not OWNER_ONLY.match(path):
                    continue
                for m in METHODS:
                    r = self.c.request(m, path, headers=H, follow_redirects=False)
                    self.assertEqual(r.status_code, 403, (m, path, r.text[:200]))
                    seen += 1
        self.assertGreater(seen, 100)

    def test_without_the_request_header_no_write_gets_through(self):
        self.login(self.c, TA.ADMIN)
        for path in self.routes():
            if not path.startswith("/api/"):
                continue
            for m in ("POST", "PUT", "DELETE", "PATCH"):
                r = self.c.request(m, path)
                self.assertEqual(r.status_code, 403, (m, path))


if __name__ == "__main__":
    unittest.main()
