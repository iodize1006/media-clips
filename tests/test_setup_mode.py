"""Setup mode: a start-up problem leaves the app up, answering every path
with 503 and the problem in a fixed short line; nothing runs behind it.

    python3 tools/run_tests.py test_setup_mode
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HAVE_HTTPX = importlib.util.find_spec("httpx") is not None
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Run in its own process: the app imported with no owner and no /config, as
# a first start with nothing set up. Prints one JSON line.
CHILD = r"""
import json, logging, os, sys, threading
logs = []
class Catch(logging.Handler):
    def emit(self, rec):
        logs.append(rec.getMessage())
lg = logging.getLogger("uvicorn.error"); lg.addHandler(Catch()); lg.setLevel(logging.INFO)
before = {t.name for t in threading.enumerate()}
import app as A
from fastapi.testclient import TestClient

def flat(routes):
    for r in routes:
        inner = getattr(r, "original_router", None)
        if inner is not None:
            yield from flat(inner.routes)
        else:
            yield r

import re
out = {"answers": [], "reached": []}
import starlette.routing as SR
real = SR.Router.__call__
async def spy(self, scope, receive, send):
    if scope["type"] == "http":
        out["reached"].append(scope.get("path"))
    return await real(self, scope, receive, send)
SR.Router.__call__ = spy
with TestClient(A.app, base_url="https://testserver") as cl:
    paths = sorted({re.sub(r"\{[^}]+\}", "1", getattr(r, "path", "/") or "/") for r in flat(A.app.router.routes)})
    paths += ["/nope", "/js/main.js", "/api/nope", "/admin", "/icon-192.png", "/api/health",
              "/js/../admin.html", "/%2e%2e/etc/passwd"]
    for p in paths:
        for m in ("GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"):
            r = cl.request(m, p, headers={"X-Media-Clips": "1", "Cookie": "mc_session=abc"})
            out["answers"].append([m, p, r.status_code, r.headers.get("content-type", ""),
                                   r.headers.get("cache-control", "")])
    out["page"] = cl.get("/").text
    out["api"] = cl.get("/api/history").json()
    out["health"] = cl.get("/api/health", headers={}).status_code
    out["headers"] = dict(cl.get("/").headers)
out["threads"] = sorted({t.name for t in threading.enumerate()} - before)
out["logs"] = logs
out["routes"] = len(paths)
out["db"] = os.path.exists(os.environ["SETTINGS_DB"])
print("RESULT " + json.dumps(out))
os._exit(0)
"""


@unittest.skipUnless(HAVE_HTTPX, "httpx not installed")
class SetupModeFromScratch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        env = {k: v for k, v in os.environ.items() if k not in ("OWNER_PLEX_ID", "AUTH_MODE")}
        # Under a plain file, so nothing can create the folder (in the image /config can't be
        # created either: the app doesn't run as root).
        open(os.path.join(cls.tmp.name, "a-file"), "w").close()
        env.update(SETTINGS_DB=os.path.join(cls.tmp.name, "a-file", "no-such-folder", "media-clips.db"),
                   OWNER_PLEX_ID="12ab<script>", PYTHONPATH=ROOT, INDEX_DB=os.path.join(cls.tmp.name, "nope", "i.db"),
                   TAUTULLI_URL="http://127.0.0.1:9", PLEX_URL="http://127.0.0.1:9")
        p = subprocess.run([sys.executable, "-c", CHILD], cwd=ROOT, env=env, capture_output=True, text=True, timeout=180)
        line = next((x for x in p.stdout.splitlines() if x.startswith("RESULT ")), None)
        if line is None:
            raise AssertionError(f"the app didn't come up in setup mode:\n{p.stdout[-2000:]}\n{p.stderr[-4000:]}")
        cls.out = json.loads(line[7:])

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_every_route_and_method_answers_503_and_none_is_reached(self):
        self.assertGreater(self.out["routes"], 70)
        bad = [a for a in self.out["answers"] if a[2] != 503]
        self.assertEqual(bad, [])
        self.assertEqual(self.out["reached"], [], "a request got past the block to the router")
        for m, p, _status, ctype, cache in self.out["answers"]:
            self.assertEqual(cache, "no-store", (m, p))
            want = "application/json" if p.startswith("/api/") else "text/html; charset=utf-8"
            self.assertEqual(ctype, want, (m, p))

    def test_health_is_down(self):
        self.assertEqual(self.out["health"], 503)

    def test_nothing_started(self):
        ours = [t for t in self.out["threads"] if not t.startswith(("asyncio", "AnyIO", "anyio", "Thread-", "ThreadPool"))]
        self.assertEqual(ours, [], "a background thread started in setup mode")
        self.assertFalse(self.out["db"], "the settings database was opened")

    def test_logged_once_with_the_values(self):
        lines = [x for x in self.out["logs"] if x.startswith("can't start: ")]
        owner = [x for x in lines if "OWNER_PLEX_ID" in x]
        self.assertEqual(len(owner), 1, lines)
        self.assertIn("12ab<script>", owner[0])
        config = [x for x in lines if "no-such-folder" in x]
        self.assertEqual(len(config), 1, lines)
        self.assertEqual(len(lines), len(set(lines)))

    def test_page_and_json_name_the_problem_never_a_value(self):
        page, api = self.out["page"], self.out["api"]
        self.assertIn("<h1>Media Clips can't start</h1>", page)
        self.assertIn("<code>OWNER_PLEX_ID must be a number.</code>", page)
        self.assertIn("<code>/config is missing.</code>", page)
        self.assertIn("docker logs media-clips", page)
        self.assertEqual(api["error"], "Media Clips can't start.")
        self.assertIn("OWNER_PLEX_ID must be a number.", api["problems"])
        for text in (page, json.dumps(api)):
            for value in ("12ab", "script>", "no-such-folder", self.tmp.name, "chown", "UID"):
                self.assertNotIn(value, text.replace("<script", ""), value)
        self.assertNotIn("<script", page)
        self.assertNotIn("src=", page)
        self.assertNotIn("href=", page)

    def test_security_headers_on_the_page(self):
        h = self.out["headers"]
        self.assertEqual(h.get("x-frame-options"), "DENY")
        self.assertEqual(h.get("x-content-type-options"), "nosniff")


@unittest.skipUnless(HAVE_HTTPX, "httpx not installed")
class EachProblem(unittest.TestCase):
    """Each start problem alone gives its own fixed line."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        os.environ.setdefault("SETTINGS_DB", os.path.join(cls.tmp.name, "s.db"))
        os.environ.setdefault("OWNER_PLEX_ID", "1")
        import app
        from fastapi.testclient import TestClient
        cls.app, cls.TestClient = app, TestClient

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def tearDown(self):
        self.app.SM.problems.clear()

    def test_lines(self):
        SM, ASY = self.app.SM, self.app.ASY
        want = {"owner_unset": "OWNER_PLEX_ID isn't set.", "owner_not_number": "OWNER_PLEX_ID must be a number.",
                "config_missing": "/config is missing.", "config_not_writable": "/config isn't writable by the app.",
                "share_missing": "/share is missing.", "share_not_writable": "/share isn't writable by the app.",
                "clips_not_writable": "/clips isn't writable by the app."}
        self.assertEqual(SM.LINES, want)
        for key, line in want.items():
            secret = f"SECRET-VALUE-{key}"
            with mock.patch.object(ASY, "start_problems", lambda: [(key, f"long text with {secret}")]), \
                    self.assertLogs("uvicorn.error", "ERROR") as lg:
                with self.TestClient(self.app.app, base_url="https://testserver") as cl:
                    page = cl.get("/anything")
                    api = cl.post("/api/clips", headers={"X-Media-Clips": "1"}, json={})
                    cl.get("/")
            self.assertEqual(SM.problems, [key])
            SM.problems.clear()
            self.assertEqual([x for x in lg.output if "can't start" in x],
                             [f"ERROR:uvicorn.error:can't start: long text with {secret}"])
            self.assertEqual(page.status_code, 503)
            self.assertIn(f"<code>{line}</code>", page.text)
            self.assertEqual(api.json()["problems"], [line])
            self.assertNotIn(secret, page.text + api.text)

    def test_start_problems_keys_are_all_known(self):
        import clipper as c
        import settings as S
        ASY, SM = self.app.ASY, self.app.SM
        missing = os.path.join(self.tmp.name, "gone")
        with mock.patch.object(c, "OWNER_PLEX_ID", ""), mock.patch.object(S, "CONFIG_DIR", missing), \
                mock.patch.object(c, "SHARE", missing):
            keys = [k for k, _ in ASY.start_problems()]
        self.assertEqual(keys[:3], ["owner_unset", "config_missing", "share_missing"])
        self.assertTrue(all(k in SM.LINES for k in keys))

    def test_no_problems_serves_the_app(self):
        cl = self.TestClient(self.app.app, base_url="https://testserver")
        r = cl.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("can't start", r.text)
        for k, v in (("x-frame-options", "DENY"), ("content-security-policy", "frame-ancestors 'none'"),
                     ("x-content-type-options", "nosniff"), ("referrer-policy", "same-origin")):
            self.assertEqual(r.headers.get(k), v, k)
        for p in ("/api/me", "/js/main.js", "/nope.png"):       # API answers, files and misses carry them too
            self.assertEqual(cl.get(p).headers.get("x-frame-options"), "DENY", p)


if __name__ == "__main__":
    unittest.main()
