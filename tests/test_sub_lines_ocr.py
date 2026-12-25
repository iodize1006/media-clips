"""GET /api/sub-lines on an image (PGS) track: the OCR lines once the worker
has read them, else image=true (lines that search finds must not show as
"Dialogue unavailable · image subtitles only" on the Clip screen).
Run: python3 tools/run_tests.py test_sub_lines_ocr"""
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from test_search_api import HAVE_HTTPX, setup_app


@unittest.skipUnless(HAVE_HTTPX, "httpx missing")
class SubLinesOcr(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = setup_app(cls.tmp.name)
        cls.item = SimpleNamespace(src="/x/a.mkv", part={"streams": [
            {"type": 3, "id": 7, "subtitle_codec": "pgs"}]})
        cls.cl = TestClient(cls.app.app, base_url="https://testserver")

    @classmethod
    def tearDownClass(cls):
        cls.app.IW._worker.stop()
        cls.tmp.cleanup()

    def setUp(self):
        p = mock.patch.object(self.app.PX, "_get_item", return_value=self.item)
        p.start()
        self.addCleanup(p.stop)

    def ask(self):
        return self.cl.get("/api/sub-lines", params={"sub_id": 7, "library_key": 1})

    def test_ocr_lines_served(self):
        res = mock.Mock()
        res.lines_for.return_value = [{"s": 62.0, "e": 64.0, "t": "Should have been faster, Pip."}]
        res.view.return_value = {"dialogue": "7", "lang": "eng", "tracks": {"7": {"kept": 1}}}
        with mock.patch.object(self.app.RO, "_result", return_value=res) as r:
            j = self.ask().json()
        r.assert_called_once()
        self.assertEqual(r.call_args.kwargs.get("need_id"), "7")
        self.assertFalse(j["image"])
        self.assertTrue(j["ocr"])
        self.assertEqual(j["state"], "ready")
        self.assertEqual(len(j["lines"]), 1)
        self.assertEqual(j["analysis"]["dialogue"], "7")

    def test_not_read_yet(self):
        with mock.patch.object(self.app.RO, "_result", return_value=None):
            j = self.ask().json()
        self.assertTrue(j["image"])
        self.assertEqual(j["lines"], [])


    def test_unreadable_track_answers_at_once(self):
        # Captions inside the video stream (a TV episode .mp4): no read can
        # give them, so no 202 loop; ready with no lines.
        item = SimpleNamespace(src="/x/a.mp4", sd={}, duration=2600, part={"streams": [
            {"type": 2, "id": 1, "audio_language_code": "eng"},
            {"type": 3, "id": 9, "subtitle_codec": "eia_608", "subtitle_language_code": "", "title": ""}]})
        with mock.patch.object(self.app.PX, "_get_item", return_value=item), \
                mock.patch.object(self.app.RO, "_result", return_value=None), \
                mock.patch.object(self.app.RO, "_start_ingest", side_effect=AssertionError("a read was started")):
            r = self.cl.get("/api/sub-lines", params={"sub_id": 9, "library_key": 1})
        self.assertEqual(r.status_code, 200, r.text)
        j = r.json()
        self.assertEqual((j["state"], j["lines"], j["unreadable"]), ("ready", [], True))


if __name__ == "__main__":
    unittest.main()
