"""Server error reports: a Tautulli outage is one group in /admin → Problems
whichever request hit it (not one row for History and another for Now
playing with the same message).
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

    def test_one_group_for_history_and_now_playing(self):
        import clipper as c
        import telemetry as T
        down = c.TautulliError("Can't reach Tautulli at http://tautulli:8181 (Temporary failure in name"
                               " resolution). Check it's running and TAUTULLI_URL in .env.", "unreachable")
        with mock.patch.object(MS.tautulli, "call", side_effect=down):
            codes = [self.cl.get(p, headers=H).status_code for p in ("/api/history", "/api/now-playing",
                                                                     "/api/history", "/api/now-playing")]
        self.assertTrue(all(s >= 500 for s in codes), codes)
        rows = [r for r in T.problems()["rows"] if r["message"].startswith("Can't reach Tautulli")]
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]["count"], 4)


if __name__ == "__main__":
    unittest.main()
