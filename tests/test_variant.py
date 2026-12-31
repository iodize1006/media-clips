"""APP_VARIANT: a second copy of the app (dev, demo) has its own name and
icon at the same addresses, readable signed out (a phone installs the app
without the sign-in cookie); with nothing set, every answer is the normal one."""
import json
import os
import re
import tempfile
import unittest
from unittest import mock

import as_owner
from test_search_api import HAVE_HTTPX, setup_app

STATIC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static")
ICONS = ("icon-192.png", "icon-512.png", "icon-maskable-512.png", "apple-touch-icon.png")


def disk(*p):
    with open(os.path.join(STATIC, *p), "rb") as f:
        return f.read()


@unittest.skipUnless(HAVE_HTTPX, "needs fastapi and httpx")
class Variant(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = setup_app(cls.tmp.name)
        cls.cl = TestClient(cls.app.app, base_url="https://testserver")

    @classmethod
    def tearDownClass(cls):
        cls.app.IW._worker.stop()
        cls.tmp.cleanup()

    def as_variant(self, key):
        """This variant, asked signed out."""
        for p in (mock.patch.object(self.app.VR, "KEY", key), mock.patch.object(self.app.AU, "session_user", as_owner.REAL)):
            p.start()
            self.addCleanup(p.stop)

    def page(self):
        t = self.cl.get("/").text
        return re.search("<title>(.*?)</title>", t)[1], re.search('<meta name="mc-heading" content="(.*?)">', t)[1]

    def test_normal(self):
        self.as_variant("")
        self.assertEqual(self.page(), ("Media Clips", "Media Clips"))
        r = self.cl.get("/manifest.json")
        self.assertEqual((r.status_code, r.content, r.headers["cache-control"]), (200, disk("manifest.json"), "no-cache"))
        for f in ICONS:
            self.assertEqual(self.cl.get("/" + f).content, disk(f), f)

    def test_dev_and_demo(self):
        for key, name, label, heading in (("dev", "Media Clips Dev", "Clips Dev", "Media Clips Dev"),
                                          ("demo", "Media Clips Demo", "Clips Demo", "Media Clips")):
            self.as_variant(key)
            self.assertEqual(self.page(), (name, heading))
            r = self.cl.get("/manifest.json")
            self.assertEqual(r.status_code, 200)
            m, plain = r.json(), json.loads(disk("manifest.json"))
            self.assertEqual((m.pop("name"), m.pop("short_name")), (name, label))
            plain.pop("name"), plain.pop("short_name")
            self.assertEqual(m, plain)                       # the rest, the icons' addresses included, is the same
            for f in ICONS:
                r = self.cl.get("/" + f)
                self.assertEqual((r.status_code, r.headers["content-type"]), (200, "image/png"), f)
                self.assertEqual(r.content, disk("variants", key, f), f)
                self.assertNotEqual(r.content, disk(f), f)
            self.assertEqual(self.cl.get("/apple-touch-icon-180x180.png").content, disk("variants", key, "apple-touch-icon.png"))
            self.assertEqual(self.cl.get("/icon-mono-512.png").content, disk("icon-mono-512.png"))   # none of its own

    def test_reading_the_setting(self):
        V = self.app.VR
        for raw, want in ((None, ""), ("", ""), ("dev", "dev"), (" Demo ", "demo")):
            self.assertEqual(V.read(raw), want)
        with self.assertLogs(V.CM.log, "WARNING"):
            self.assertEqual(V.read("../secrets"), "")


if __name__ == "__main__":
    unittest.main()
