"""Server error reports: an outage is one group in /admin → Problems
however often it's hit, and Tautulli's leaves Now playing working (it
comes from the media server).
Run: python3 tools/run_tests.py test_report_groups"""
import tempfile
import unittest
from unittest import mock

from test_search_api import HAVE_HTTPX, setup_app
import servers as MS  # noqa: E402

H = {"X-Media-Clips": "1"}


@unittest.skipUnless(HAVE_HTTPX, "httpx not installed")
class TautulliOutage(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        self.tmp = tempfile.TemporaryDirectory()
        self.app = setup_app(self.tmp.name)
        self.app.app.dependency_overrides[self.app.AC.account] = lambda: "1"
        self.cl = TestClient(self.app.app, base_url="https://testserver")

    def tearDown(self):
        self.app.app.dependency_overrides.clear()
        self.tmp.cleanup()

    def test_history_is_one_group_and_now_playing_carries_on(self):
        import clipper as c
        import telemetry as T
        down = c.TautulliError("Can't reach Tautulli at http://tautulli:8181 (Temporary failure in name"
                               " resolution). Check it's running and TAUTULLI_URL in .env.", "unreachable")
        with mock.patch.object(MS.tautulli, "call", side_effect=down), \
                mock.patch.object(MS.plex, "_sessions", lambda: []):
            codes = [self.cl.get(p, headers=H).status_code for p in ("/api/history", "/api/now-playing",
                                                                     "/api/history", "/api/now-playing")]
        self.assertTrue(all(s >= 500 for s in codes[::2]), codes)
        self.assertEqual(codes[1::2], [200, 200])
        rows = [r for r in T.problems()["rows"] if r["message"].startswith("Can't reach Tautulli")]
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]["count"], 2)


if __name__ == "__main__":
    unittest.main()
