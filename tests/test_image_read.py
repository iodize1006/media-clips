"""Tests for read on open: an image-only file opened on the Clip screen is
queued at the front of the worker, and /api/image-read says where it stands.
Run: python3 tools/run_tests.py test_image_read"""
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import indexer as X
from test_search_api import HAVE_HTTPX, setup_app


def item(*subs):
    streams = [{"type": "3", "id": str(i), "subtitle_codec": codec, "subtitle_language_code": "eng",
                "subtitle_forced": "1" if forced else "0"} for i, (codec, forced) in enumerate(subs, 1)]
    return SimpleNamespace(unclippable=None, src="/media/Marrowfen (1996).mkv", rating_key="77",
                           tag_title="Marrowfen (1996)", part={"streams": streams}, sd={})


class _OneRow:
    """A stand-in index connection answering one files row's note."""
    def __init__(self, note):
        self.note = note

    def execute(self, *a):
        return SimpleNamespace(fetchone=lambda: (self.note,))

    def close(self):
        pass


@unittest.skipUnless(HAVE_HTTPX, "httpx not installed")
class ImageRead(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = setup_app(cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        cls.app.IW._worker.stop()
        cls.tmp.cleanup()

    def run_(self, it, start=True, res=None, state=None, opened=None):
        w = self.app.IW._worker
        with mock.patch.object(self.app.RO, "_result", lambda *a, **k: res), \
                mock.patch.object(w, "read_state", lambda path: state), \
                mock.patch.object(w, "open_read", mock.Mock(return_value=opened)) as op:
            out = self.app.RO._image_read(it, start=start)
        return out, op

    def test_only_image_only_files(self):
        with mock.patch.object(X, "OCR_ENABLED", True):
            out, op = self.run_(item(("pgs", False), ("srt", False)))
            self.assertEqual(out, {"state": "none"})
            op.assert_not_called()
            out, op = self.run_(item(("pgs", True)))          # forced only: nothing to read
            self.assertEqual(out, {"state": "none"})

    def test_queued_at_the_front(self):
        with mock.patch.object(X, "OCR_ENABLED", True):
            out, op = self.run_(item(("pgs", False)), opened={"state": "queued", "ahead": 0})
        self.assertEqual(out, {"state": "queued", "ahead": 0})
        op.assert_called_once_with("77", "/media/Marrowfen (1996).mkv", "Marrowfen (1996)")

    def test_sidecar_only_title_goes_to_the_front_on_open(self):
        """A title whose lines come only from a sidecar SRT, with its own
        image track still to read, is sent to the front when opened (the
        sidecar's lines show meanwhile)."""
        it = item(("pgs", False))
        it.src = "/media/The Quiet Harbour (1987).mkv"
        it.part["streams"].append({"type": "3", "id": "9", "subtitle_codec": "srt", "subtitle_language_code": "eng",
                                   "subtitle_forced": "0", "key": "/library/streams/9"})
        w = self.app.RO.IW._worker
        for note, called in ((X.SIDECAR_OCR_PENDING, True), ("", False)):
            with mock.patch.object(X, "OCR_ENABLED", True), \
                    mock.patch.object(self.app.RO, "_result", lambda *a, **k: object()), \
                    mock.patch.object(self.app.RO, "_image_only", lambda i: False), \
                    mock.patch.object(self.app.RO.c, "subtitle_tracks", lambda i: [{"codec": "srt"}]), \
                    mock.patch.object(X, "readable", lambda t: True), \
                    mock.patch.object(self.app.RO.IX, "open_index", lambda: _OneRow(note)), \
                    mock.patch.object(w, "open_read", mock.Mock()) as op:
                self.app.RO._prefetch_lines(it)
            self.assertEqual(op.called, called, note)
            if called:
                op.assert_called_once_with("77", it.src, "Marrowfen (1996)")

    def test_sidecar_read_answers(self):
        """Lines from a downloaded subtitle file while the file's own image
        track is read: the read's state with "sidecar"; once it's in, "ready"
        with the new lines for a page that was showing it."""
        RO = self.app.RO
        it = item(("pgs", False), ("srt", False))
        w = RO.IW._worker
        view = SimpleNamespace(index=[1], view=lambda: {"dialogue": 3, "lang": "eng"})
        with mock.patch.object(RO, "_sidecar_ocr_pending", lambda i, want: True), \
                mock.patch.object(w, "read_state", lambda path: {"state": "reading", "progress": .5, "eta": 60}), \
                mock.patch.object(w, "open_read", mock.Mock()) as op:
            out = RO._image_read(it, start=True)
        self.assertEqual(out, {"state": "reading", "progress": .5, "eta": 60, "sidecar": True})
        op.assert_not_called()                          # already reading: not queued again
        with mock.patch.object(RO, "_sidecar_ocr_pending", lambda i, want: True), \
                mock.patch.object(w, "read_state", lambda path: None), \
                mock.patch.object(w, "open_read", mock.Mock(return_value={"state": "queued", "ahead": 1})) as op:
            self.assertEqual(RO._image_read(it, start=True), {"state": "queued", "ahead": 1, "sidecar": True})
            op.assert_called_once()
            self.assertEqual(RO._image_read(it), {"state": "queued", "ahead": 0, "sidecar": True})   # the open's answer
        with mock.patch.object(RO, "_sidecar_ocr_pending", lambda i, want: False), \
                mock.patch.object(RO, "_forget_results", lambda src: None), \
                mock.patch.object(RO, "_result", lambda *a, **k: view):
            self.assertEqual(RO._image_read(it, start=True, side=True),
                             {"state": "ready", "analysis": {"dialogue": 3, "lang": "eng"}, "sidecar": True})
            self.assertEqual(RO._image_read(it, start=True), {"state": "none"})     # nothing waited: nothing to say

    def test_not_queued_without_start(self):
        with mock.patch.object(X, "OCR_ENABLED", True):
            out, op = self.run_(item(("pgs", False)), start=False)
        self.assertEqual(out, {"state": "none"})
        op.assert_not_called()

    def test_reading_state_passes_through(self):
        with mock.patch.object(X, "OCR_ENABLED", True):
            out, _ = self.run_(item(("vobsub", False)), state={"state": "reading", "progress": 0.4, "eta": 70})
        self.assertEqual(out["state"], "reading")

    def test_off_on_this_server(self):
        with mock.patch.object(X, "OCR_ENABLED", False):
            out, op = self.run_(item(("pgs", False)))
        self.assertEqual(out, {"state": "off"})
        op.assert_not_called()

    def test_ready_once_lines_are_in(self):
        res = SimpleNamespace(index=[1], view=lambda: {"dialogue": "1"})
        with mock.patch.object(X, "OCR_ENABLED", True):
            out, op = self.run_(item(("pgs", False)), res=res)
        self.assertEqual(out, {"state": "ready", "analysis": {"dialogue": "1"}})
        op.assert_not_called()


if __name__ == "__main__":
    unittest.main()
