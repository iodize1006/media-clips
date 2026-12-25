"""The build stamp: the VERSION file and the newest app file make the
build; /api/version answers with it; index.html is served carrying the
same label, so a page older than the server can tell. The label says
nothing to a signed-out visitor, and a release shows no build time."""
import os
import re
import tempfile
import unittest
from unittest import mock

import diagnostics as D
from test_search_api import HAVE_HTTPX, setup_app

H = {"X-Media-Clips": "1"}


class BuildInfo(unittest.TestCase):
    def setUp(self):
        D._BUILD = None
        self.addCleanup(setattr, D, "_BUILD", None)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        r = self.tmp.name
        os.makedirs(os.path.join(r, "web"))
        os.makedirs(os.path.join(r, "static", "js"))
        for f, t in (("app.py", 1000), ("web/x.py", 2000), ("static/js/a.js", 3000), ("notes.md", 9000), ("web/readme.txt", 9000)):
            p = os.path.join(r, f)
            open(p, "w").close()
            os.utime(p, (t, t))
        with open(os.path.join(r, "VERSION"), "w") as f:
            f.write("0.9.0\n")

    def test_version_and_newest_app_file(self):
        b = D.build_info(self.tmp.name)
        # The newest app file (static/ included), not the notes or a web/ text file.
        self.assertEqual(b, {"version": "0.9.0", "built": 3000, "dev": False})
        self.assertIs(D.build_info("/elsewhere"), b)          # worked out once
        self.assertIn("0.9.0 (built ", D.version_line(self.tmp.name))

    def test_env_overrides_and_missing_file(self):
        with mock.patch.dict(os.environ, {"APP_VERSION": "1.0.0-rc1"}):
            self.assertEqual(D.build_info(self.tmp.name)["version"], "1.0.0-rc1")
        D._BUILD = None
        os.remove(os.path.join(self.tmp.name, "VERSION"))
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("APP_VERSION", None)
            self.assertEqual(D.build_info(self.tmp.name), {"version": "dev", "built": 3000, "dev": True})
        D._BUILD = None
        with mock.patch.dict(os.environ, {"APP_VERSION": "1.1.0-dev"}):
            self.assertTrue(D.build_info(self.tmp.name)["dev"])

    def test_label_changes_with_the_build_and_shows_neither_part(self):
        a = D.build_label(self.tmp.name, "secret-one")
        self.assertRegex(a, r"^[0-9a-f]{12}$")
        self.assertEqual(a, D.build_label(self.tmp.name, "secret-one"))
        self.assertNotEqual(a, D.build_label(self.tmp.name, "secret-two"))     # not findable by trying versions and times
        for part in ("0.9.0", "0.9", "bb8", "3000"):
            self.assertNotIn(part, a)
        D._BUILD = None
        p = os.path.join(self.tmp.name, "static", "js", "a.js")
        os.utime(p, (3001, 3001))                                              # any changed file: a new build
        self.assertNotEqual(a, D.build_label(self.tmp.name, "secret-one"))
        D._BUILD = None
        os.utime(p, (3000, 3000))
        with open(os.path.join(self.tmp.name, "VERSION"), "w") as f:
            f.write("0.9.1\n")
        self.assertNotEqual(a, D.build_label(self.tmp.name, "secret-one"))


@unittest.skipUnless(HAVE_HTTPX, "httpx not installed")
class Routes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        D._BUILD = None
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = setup_app(cls.tmp.name)
        cls.cl = TestClient(cls.app.app, base_url="https://testserver")

    @classmethod
    def tearDownClass(cls):
        cls.app.IW._worker.stop()
        cls.tmp.cleanup()
        D._BUILD = None

    def setUp(self):
        D._BUILD = None
        self.app._label = None
        self.addCleanup(setattr, D, "_BUILD", None)
        self.addCleanup(setattr, self.app, "_label", None)

    def test_page_carries_the_servers_label_and_nothing_readable(self):
        v = self.cl.get("/api/version", headers=H).json()
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "VERSION")) as f:
            version = f.read().strip()
        self.assertEqual(v["version"], version)
        self.assertRegex(v["id"], r"^[0-9a-f]{12}$")
        for path in ("/", "/index.html"):
            r = self.cl.get(path)
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.headers["cache-control"], "no-cache")
            m = re.search(r'<meta name="mc-build" content="([^"]*)">', r.text)
            self.assertEqual(m.group(1), v["id"], path)
            self.assertNotIn(version, r.text, "the page shows the version to anyone")
            self.assertNotIn(f"{D.build_info(root)['built']:x}", m.group(1))
            self.assertNotIn(str(D.build_info(root)["built"]), r.text)

    def test_label_is_the_same_after_a_restart(self):
        first = self.cl.get("/api/version", headers=H).json()["id"]
        self.app._label = None                                  # as a new process: read from the database again
        self.assertEqual(self.cl.get("/api/version", headers=H).json()["id"], first)
        with mock.patch.object(self.app.AU, "install_secret", side_effect=OSError("no database")):
            self.app._label = None
            other = self.cl.get("/api/version", headers=H).json()["id"]
        self.assertRegex(other, r"^[0-9a-f]{12}$")
        self.assertNotEqual(other, first)

    def test_a_release_shows_users_no_build_time(self):
        import as_owner
        friend = {**as_owner.owner(), "id": "77", "admin": False}
        for version, who, has_built in (("1.0.0", friend, False), ("1.0.0", as_owner.owner(), True),   # owner: /admin Diagnostics
                                        ("1.1.0-dev", friend, True), ("1.1.0-dev", as_owner.owner(), True)):
            D._BUILD = None
            self.app._label = None
            with mock.patch.dict(os.environ, {"APP_VERSION": version}), \
                    mock.patch.object(self.app.AU, "session_user", lambda token=None, _w=who: _w):
                v = self.cl.get("/api/version", headers=H).json()
            self.assertEqual(v["version"], version)
            self.assertEqual(v["dev"], version.endswith("-dev"))
            self.assertEqual("built" in v, has_built, (version, who["admin"]))


if __name__ == "__main__":
    unittest.main()
