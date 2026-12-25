"""The Clip screen never starts on a sidecar out of sync with the inside
track it copies (_in_sync_sub), such as a downloaded .srt."""
import unittest

try:
    import app
except Exception as e:             # fastapi missing in a bare checkout
    app, ERR = None, e

STREAMS = [{"type": "3", "id": 31, "subtitle_codec": "pgs"},
           {"type": "3", "id": 99, "subtitle_codec": "srt", "subtitle_location": "external"}]


@unittest.skipIf(app is None, "app not importable")
class InSyncSub(unittest.TestCase):
    def an(self, **t99):
        return {"tracks": {"31": {"role": "full"}, "99": dict({"role": "full", "same_as": "31"}, **t99)}}

    def test_out_of_sync_sidecar_gives_way_to_inside(self):
        self.assertEqual(app.APL._in_sync_sub(STREAMS[1], STREAMS, self.an(out_of_sync=True))["id"], 31)

    def test_in_sync_sidecar_kept(self):
        self.assertIs(app.APL._in_sync_sub(STREAMS[1], STREAMS, self.an()), STREAMS[1])

    def test_unread_file_kept(self):
        self.assertIs(app.APL._in_sync_sub(STREAMS[1], STREAMS, None), STREAMS[1])

    def test_inside_track_gone_kept(self):
        self.assertIs(app.APL._in_sync_sub(STREAMS[1], STREAMS[1:], self.an(out_of_sync=True)), STREAMS[1])

    def test_no_subtitles(self):
        self.assertIsNone(app.APL._in_sync_sub(None, STREAMS, self.an(out_of_sync=True)))



@unittest.skipIf(app is None, "app not importable")
class QuickClipDefault(unittest.TestCase):
    """Save with no track named (Quick clip): the same swap."""

    def setUp(self):
        import types
        from unittest import mock
        self.item = types.SimpleNamespace(sd={"subtitles": "1"}, part={"streams": STREAMS})
        self.res = types.SimpleNamespace(view=lambda: {"tracks": {"31": {"role": "full"},
                                                                  "99": {"role": "full", "same_as": "31", "out_of_sync": True}}})
        self.p = [mock.patch.object(app.c, "default_subtitle", lambda item: STREAMS[1]),
                  mock.patch.object(app.RO, "_result", lambda item, want: self.res)]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()

    def test_watched_with_out_of_sync_sidecar(self):
        self.assertEqual(app.APL._default_sub_id(self.item, None, None), 31)

    def test_named_track_kept(self):
        self.assertEqual(app.APL._default_sub_id(self.item, True, 99), 99)

    def test_subtitles_off_untouched(self):
        self.assertIsNone(app.APL._default_sub_id(self.item, False, None))
        self.item.sd = {"subtitles": "0"}
        self.assertIsNone(app.APL._default_sub_id(self.item, None, None))

    def test_in_sync_left_to_plan(self):
        self.res.view = lambda: {"tracks": {"99": {"role": "full", "same_as": "31"}}}
        self.assertIsNone(app.APL._default_sub_id(self.item, None, None))

    def test_unread_left_to_plan(self):
        app.RO._result = lambda item, want: None
        self.assertIsNone(app.APL._default_sub_id(self.item, None, None))


if __name__ == "__main__":
    unittest.main()
