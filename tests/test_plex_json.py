"""Media server replies: a missing item, a refusal and no answer at all read
differently (web.plex._plex_json)."""
import http.server
import importlib.util
import threading
import unittest
from unittest import mock

import clipper as c
from servers import config as CFG  # noqa: E402
from web import plex as PX

# Other test modules swap web.plex._plex_json for fakes at import and leave
# them in place, so the real function is taken from a fresh copy of the file.
_spec = importlib.util.spec_from_file_location("plex_fresh_copy", PX.__file__)
_fresh = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_fresh)


class FakePlex(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        code = {"/library/metadata/27876": 404, "/broken": 500}.get(self.path.split("?")[0], 200)
        self.send_response(code)
        self.end_headers()
        self.wfile.write(b'{"MediaContainer": {}}' if code == 200 else b"<html>error</html>")


class PlexJson(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.HTTPServer(("127.0.0.1", 0), FakePlex)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        for p in (mock.patch.multiple(CFG, PLEX_URL=f"http://127.0.0.1:{self.srv.server_port}", PLEX_TOKEN="t"),
                  mock.patch.object(PX, "_plex_json", _fresh._plex_json)):
            p.start()
            self.addCleanup(p.stop)

    def test_missing_item(self):
        with self.assertRaises(c.ClipError) as cm:
            PX._plex_json("/library/metadata/27876?includeMarkers=1")
        self.assertEqual(cm.exception.status, 404)
        self.assertEqual(str(cm.exception), "Not on the media server (/library/metadata/27876): HTTP 404")

    def test_refusal(self):
        with self.assertRaises(c.ClipError) as cm:
            PX._plex_json("/broken")
        self.assertEqual(cm.exception.status, 502)
        self.assertEqual(str(cm.exception), "Plex answered HTTP 500 (/broken)")

    def test_no_answer(self):
        with mock.patch.object(CFG, "PLEX_URL", "http://127.0.0.1:9"):
            with self.assertRaises(c.ClipError) as cm:
                PX._plex_json("/library/sections")
        self.assertEqual(cm.exception.status, 502)
        self.assertTrue(str(cm.exception).startswith("Plex unreachable (/library/sections)"))

    def test_metadata_fetch_quiet_on_a_removed_item(self):
        with self.assertNoLogs("uvicorn.error", "WARNING"):
            self.assertEqual(PX._md_fetch(["27876"]), {})
        with self.assertLogs("uvicorn.error", "WARNING") as lg:
            with mock.patch.object(CFG, "PLEX_URL", "http://127.0.0.1:9"):
                PX._md_fetch(["123"])
        self.assertIn("search: metadata: Plex unreachable", lg.output[0])


if __name__ == "__main__":
    unittest.main()
