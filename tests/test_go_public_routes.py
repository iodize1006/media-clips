"""tools/go_public_check.py reads the route list from the code. If its regex
stops finding the routes (they move to another file, say), the check
quietly falls back to its hand lists; this keeps it reading every route the
app really serves."""
import os
import re
import tempfile
import unittest

from test_search_api import HAVE_HTTPX, setup_app

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@unittest.skipUnless(HAVE_HTTPX, "httpx not installed")
class GoPublicRoutes(unittest.TestCase):
    def test_every_served_route_is_checked(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        app = setup_app(tmp.name)
        from fastapi.routing import APIRoute

        def flat(routes):
            for r in routes:
                inner = getattr(r, "original_router", None)
                yield from (flat(inner.routes) if inner is not None else [r])
        served = set()
        for r in flat(app.app.router.routes):
            if isinstance(r, APIRoute) and not r.path.startswith(("/api/auth/", "/apple-touch-icon")) \
                    and r.path not in ("/", "/manifest.json"):     # public: the sign-in page (go_public_check checks them on their own)
                for m in r.methods:
                    served.add((m, r.path))
        src = open(os.path.join(ROOT, "tools", "go_public_check.py")).read().split("def make_session")[0]
        ns = {"__file__": os.path.join(ROOT, "tools", "go_public_check.py"), "__name__": "go_public_check"}
        exec(compile(src, "go_public_check.py", "exec"), ns)
        found = {(m, re.sub(r"\{[^}]+\}", "X", p)) for m, p in ns["app_routes"]()}
        want = {(m, re.sub(r"\{[^}]+\}", "X", p)) for m, p in served}
        found = {(m, re.sub(r"/(abc|1)(?=/|$)", "/X", p)) for m, p in found}
        self.assertEqual(want - found, set())
        self.assertGreaterEqual(len(found), 70)


if __name__ == "__main__":
    unittest.main()
