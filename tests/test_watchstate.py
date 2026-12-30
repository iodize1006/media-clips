"""Tests for watch-state sync (watchstate.py) with plex.tv and Plex faked.
Run: python3 tools/run_tests.py test_watchstate"""
import os
import tempfile
import unittest
from unittest import mock

import watchstate as WS
import servers as MS  # noqa: E402
from servers import config as CFG  # noqa: E402
from test_search_api import HAVE_HTTPX, setup_app

SHARED_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<MediaContainer friendlyName="myPlex" identifier="com.plexapp.plugins.myplex" machineIdentifier="abc123" size="2">
  <SharedServer id="1" username="samr" email="s@example.com" userID="222" accessToken="tok-sam" name="Home" />
  <SharedServer id="2" username="noone" userID="333" accessToken="" name="Home" />
</MediaContainer>"""


class Resp:
    def __init__(self, body):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Sync(unittest.TestCase):
    def setUp(self):
        WS._tokens = (0, None)
        WS._meta.clear()
        self.calls = []
        self.sam = {"509": {"ratingKey": "509", "viewCount": 1}, "501": {"ratingKey": "501", "viewOffset": 600000}}

        def urlopen(req, timeout=None):
            url, tok = req.full_url, req.headers.get("X-plex-token")
            self.calls.append(url)
            if "shared_servers" in url:
                return Resp(SHARED_XML)
            assert tok == "tok-sam", tok
            keys = url.rsplit("/", 1)[1].split(",")
            import json
            return Resp(json.dumps({"MediaContainer": {"Metadata": [self.sam[k] for k in keys if k in self.sam]}}).encode())

        self.p = [mock.patch("urllib.request.urlopen", side_effect=urlopen),
                  mock.patch.object(WS, "_machine_id", return_value="abc123"),
                  mock.patch.dict(os.environ, {"WATCH_SYNC": "1"}),
                  mock.patch.object(CFG, "PLEX_TOKEN", "admin-tok"),
                  mock.patch.object(CFG, "PLEX_URL", "http://plex:32400")]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in self.p:
            p.stop()

    def test_tokens_from_shared_servers(self):
        self.assertEqual(WS.token_for("222"), "tok-sam")
        self.assertIsNone(WS.token_for("333"))         # no token: falls back to Tautulli
        self.assertIsNone(WS.token_for("444"))
        self.assertEqual(sum("shared_servers" in u for u in self.calls), 1)    # cached

    def test_newly_shared_account_is_found_within_a_minute(self):
        """An account shared with after the list was read: the list is read
        again for it, at most once a minute, not an hour later."""
        now, shared = [1000.0], {"222": "tok-sam"}
        reads = []
        with mock.patch.object(WS.time, "time", lambda: now[0]), \
                mock.patch.object(WS, "_fetch_shared", side_effect=lambda: (reads.append(now[0]), dict(shared))[1]):
            self.assertEqual(WS.token_for("222"), "tok-sam")
            shared["444"] = "tok-new"
            now[0] += 30
            self.assertIsNone(WS.token_for("444"))
            now[0] += 31
            self.assertEqual(WS.token_for("444"), "tok-new")
            now[0] += 1800
            self.assertEqual(WS.token_for("222"), "tok-sam")
            self.assertEqual(len(reads), 2)               # accounts on the list: still hourly
            for _ in range(20):                           # never shared with: once a minute at most
                self.assertIsNone(WS.token_for("555"))
                now[0] += 10
            self.assertLessEqual(len(reads), 6)

    def test_prefetch_batches_and_caches(self):
        WS.prefetch("222", ["509", "501", "777"])
        self.assertEqual(WS.meta("222", "509")["viewCount"], 1)
        self.assertIsNone(WS.meta("222", "777"))       # not visible to Sam: no state, no second call
        self.assertEqual(sum("/library/metadata/" in u for u in self.calls), 1)

    def test_on_by_default(self):
        env = {k: v for k, v in os.environ.items() if k != "WATCH_SYNC"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertTrue(WS.enabled())

    def test_escape_hatch(self):
        with mock.patch.dict(os.environ, {"WATCH_SYNC": "0"}):
            self.assertFalse(WS.enabled())

    def test_plex_tv_down_is_not_fatal(self):
        WS._tokens = (0, None)
        with mock.patch("urllib.request.urlopen", side_effect=OSError("down")):
            self.assertIsNone(WS.token_for("222"))


@unittest.skipUnless(HAVE_HTTPX, "httpx not installed")
class InSearch(unittest.TestCase):
    """Sam (222) has no Tautulli plays of S3E09, but marked it watched in Plex."""

    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = setup_app(cls.tmp.name)
        cls.app.app.dependency_overrides[cls.app.AC.account] = lambda: "222"
        import libaccess as LA          # Sam is shared both libraries (libaccess is tested in test_libaccess)
        cls._la = mock.patch.object(LA, "sections", return_value=frozenset({"1", "2"}))
        cls._la.start()
        cls.cl = TestClient(cls.app.app, base_url="https://testserver")

    @classmethod
    def tearDownClass(cls):
        cls._la.stop()
        cls.app.app.dependency_overrides.clear()
        cls.app.IW._worker.stop()
        cls.tmp.cleanup()

    def items(self):
        d = self.cl.get("/api/search", params={"q": "lighthouse", "titles": False, "hide": "thumbs,titles,dialogue"}).json()
        out = []
        for e in d["dialogue"]["entries"]:
            out += e["items"] if e["type"] == "show" else [e["item"]]
        return {i["rating_key"]: i for i in out}

    def test_plex_state_reveals(self):
        self.app.LB._tw_cache.clear()
        with mock.patch.object(MS.tautulli, "call", return_value={"data": []}):
            with mock.patch.object(WS, "enabled", return_value=False):
                self.assertNotIn("509", self.items())
            self.app.PX._md_cache.clear()
            with mock.patch.object(WS, "enabled", return_value=True), \
                    mock.patch.object(WS, "prefetch"), \
                    mock.patch.object(WS, "meta", side_effect=lambda a, rk: {"viewCount": 1} if str(rk) == "509" else None):
                self.assertIn("509", self.items())


if __name__ == "__main__":
    unittest.main()
