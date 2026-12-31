"""Plex's own answers turned into the app's item and session details
(servers/plex.py): the fields every clip, track choice and folder name
rests on, and which account a session belongs to."""
import http.client
import io
import json
import unittest
import urllib.error
import urllib.parse
from unittest import mock

import clipper as c
import servers as MS
from servers import config as CFG

OWNER, SAM = "4242", "777"
STREAMS = [
    {"id": 1, "streamType": 1, "codec": "hevc", "colorTrc": "smpte2084", "scanType": "progressive"},
    {"id": 2, "streamType": 2, "codec": "eac3", "languageCode": "jpn", "channels": 6, "selected": True,
     "title": "Stereo", "extendedDisplayTitle": "Japanese (EAC3 5.1)"},
    {"id": 3, "streamType": 2, "codec": "aac", "languageCode": "eng", "channels": 2},
    {"id": 4, "streamType": 3, "codec": "ass", "languageCode": "eng", "forced": True},
    {"id": 5, "streamType": 3, "codec": "srt", "languageCode": "eng", "key": "/library/streams/5"},
    {"id": 6, "streamType": 4, "codec": "lrc"}]


def media(mid, res, streams=STREAMS, file="/data/tv/a.mkv"):
    return {"id": mid, "videoResolution": res, "Part": [{"id": mid * 10, "file": file, "Stream": streams}]}


EPISODE = {"ratingKey": "50", "type": "episode", "title": "Low Tide", "year": 2021, "duration": 1440000, "index": 4,
           "parentIndex": 1, "parentRatingKey": "45", "grandparentRatingKey": "40", "grandparentTitle": "Harbor Lights",
           "librarySectionID": 2, "Media": [media(9, "1080")]}
SHOW = {"ratingKey": "40", "type": "show", "title": "Harbor Lights", "year": 2019}


class Fake:
    """Plex by path; anything else is a 404."""
    def __init__(self, **paths):
        self.paths, self.asked = paths.pop("paths", {}), []

    def __call__(self, req, timeout=None):
        path = req.full_url[len("http://plex"):]
        self.asked.append(path)
        got = self.paths.get(path)
        if isinstance(got, Exception):
            raise got
        if got is None:
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, io.BytesIO(b""))
        body = json.dumps({"MediaContainer": {"Metadata": got}}).encode()

        class Resp:
            headers = {"Content-Type": "image/jpeg"}
            def read(self): return body
            def __enter__(self): return self
            def __exit__(self, *a): return False
        return Resp()


class Base(unittest.TestCase):
    def plex(self, paths):
        fake = Fake(paths={"/identity": [], **paths})
        for p in (mock.patch.multiple(CFG, PLEX_URL="http://plex", PLEX_TOKEN="t"),
                  mock.patch("urllib.request.urlopen", fake)):
            p.start()
            self.addCleanup(p.stop)
        MS.plex._show_years.clear()
        return fake


class Items(Base):
    def test_episode(self):
        fake = self.plex({"/library/metadata/50": [EPISODE], "/library/metadata/40": [SHOW]})
        md = MS.item("50")
        self.assertEqual({k: md[k] for k in ("media_type", "title", "year", "duration", "media_index", "parent_media_index",
                                             "grandparent_title", "grandparent_rating_key", "grandparent_year", "section_id")},
                         {"media_type": "episode", "title": "Low Tide", "year": "2021", "duration": "1440000",
                          "media_index": "4", "parent_media_index": "1", "grandparent_title": "Harbor Lights",
                          "grandparent_rating_key": "40", "grandparent_year": "2019", "section_id": "2"})
        v = md["media_info"][0]
        self.assertEqual((v["video_full_resolution"], v["parts"][0]["file"], v["parts"][0]["id"]), ("1080p", "/data/tv/a.mkv", "90"))
        s = v["parts"][0]["streams"]
        self.assertEqual([x["type"] for x in s], ["1", "2", "2", "3", "3"])        # lyrics left out
        self.assertEqual((s[1]["audio_language_code"], s[1]["audio_codec"], s[1]["audio_channels"], s[1]["selected"]),
                         ("jpn", "eac3", "6", 1))
        self.assertEqual(s[1]["title"], "")                                       # the file's own titles are read instead
        self.assertEqual([(x["subtitle_codec"], x["subtitle_forced"], x["subtitle_location"]) for x in s[3:]],
                         [("ass", 1, "embedded"), ("srt", 0, "external")])
        MS.item("50")
        self.assertEqual(fake.asked.count("/library/metadata/40"), 1)             # the show's year: once an hour

    def test_resolution_names(self):
        i = [dict(STREAMS[0], scanType="interlaced")]
        self.assertEqual([MS.plex._resolution(media(1, r, s)) for r, s in
                          (("4k", STREAMS), ("sd", STREAMS), ("480", i), ("720", STREAMS))], ["4K", "SD", "480i", "720p"])

    def test_dynamic_range_names(self):
        pq, hlg = {"colorTrc": "smpte2084"}, {"colorTrc": "arib-std-b67"}
        self.assertEqual([MS.plex._range(s) for s in (pq, hlg, {"colorTrc": "bt709"}, {}, {**pq, "DOVIPresent": True},
                                                      {**hlg, "DOVIPresent": True}, {"DOVIPresent": True})],
                         ["HDR10", "HLG", "SDR", "SDR", "Dolby Vision/HDR10", "Dolby Vision/HLG", "Dolby Vision"])

    def test_a_library_pick_skips_a_commentary_track_by_plexs_label(self):
        """Tautulli never passed this label on, so a remembered commentary
        track couldn't be told apart here."""
        talk = {"id": 7, "streamType": 2, "codec": "ac3", "languageCode": "eng", "channels": 2, "selected": True,
                "extendedDisplayTitle": "Director's Commentary (English AC3 Stereo)"}
        plain = {"id": 8, "streamType": 2, "codec": "eac3", "languageCode": "eng", "channels": 6}
        self.plex({"/library/metadata/50": [{**EPISODE, "Media": [media(9, "1080", [STREAMS[0], talk, plain])]}]})
        self.assertEqual(c._library_sd(MS.item("50", show_year=False))["audio_codec"], "eac3")

    def test_gone_is_not_found_but_an_outage_is_not(self):
        self.plex({})
        self.assertEqual(MS.item("9"), {})
        for ask in (c.inspect_library, c.index_item):
            with self.assertRaises(c.ClipError) as cm:
                ask(9)
            self.assertEqual(cm.exception.status, 404)
            self.assertIn("No longer in the library", str(cm.exception))
        self.plex({"/library/metadata/9": OSError("refused"), "/identity": OSError("refused")})
        with self.assertRaises(c.ServerError) as cm:
            c.inspect_library(9)
        self.assertEqual((cm.exception.status, cm.exception.reason, cm.exception.public),
                         (502, "unreachable", "Media server unavailable"))

    def test_which_failures_are_the_servers_and_which_the_items(self):
        """"failed" is recorded against the one file; the others stop the
        reading until the server is back."""
        http_ = lambda code: urllib.error.HTTPError("http://plex/x", code, "", {}, io.BytesIO(b""))
        for err, reason in ((http.client.IncompleteRead(b""), "unreachable"), (http.client.BadStatusLine(""), "unreachable"),
                            (OSError("refused"), "unreachable"), (http_(401), "unreachable"), (http_(503), "unreachable"),
                            (http_(500), "failed"), (TimeoutError("timed out"), "timeout"),
                            (urllib.error.URLError(TimeoutError("timed out")), "timeout")):
            self.plex({"/library/metadata/9": err})
            with self.assertRaises(c.ServerError) as cm:
                MS.item(9)
            self.assertEqual(cm.exception.reason, reason, repr(err))
        self.plex({"/identity": http.client.IncompleteRead(b"")})
        self.assertFalse(MS.is_up())

    def test_the_indexer_doesnt_ask_for_the_show(self):
        fake = self.plex({"/library/metadata/50": [EPISODE]})
        self.assertNotIn("grandparent_year", MS.item("50", show_year=False))
        self.assertEqual(fake.asked, ["/library/metadata/50"])

    def test_an_id_is_a_number_before_it_goes_into_an_address(self):
        fake = self.plex({})
        for bad in ("../accounts", "1?x=2", "1/children", "", None, "²"):
            self.assertEqual(MS.item(bad), {})
        for bad in ("../accounts", "1?x=2", "1/children"):
            with self.assertRaises(ValueError):
                MS.poster(bad, 100, 150)
        self.assertEqual(fake.asked, [])


def session(key, user, streams, **kw):
    return {**EPISODE, "sessionKey": key, "User": {"id": user} if user else {}, "viewOffset": 61000,
            "Player": {"state": "paused", "title": "TV", "product": "Plex for TV"}, "Media": [media(9, "720", streams)], **kw}


class Sessions(Base):
    def test_whose_session(self):
        """The owner is number 1 on the server itself; anyone else keeps
        their number; one with no account is nobody's."""
        self.plex({"/status/sessions": [session("5", "1", []), session("6", SAM, []), session("7", None, [])]})
        self.assertEqual([(s["session_key"], s["user_id"]) for s in MS.sessions(OWNER)], [("5", OWNER), ("6", SAM), ("7", "")])
        with mock.patch.object(c, "OWNER_PLEX_ID", OWNER):
            self.assertEqual(c.find_session("6", SAM)["view_offset"], "61000")
            for key, who in (("5", SAM), ("6", OWNER), ("7", OWNER), ("7", SAM), ("7", "1")):
                with self.assertRaises(c.ClipError):
                    c.find_session(key, who)

    def test_a_converted_session_still_names_the_files_own_tracks(self):
        """Being converted, the session lists what the player gets (AAC);
        the track is the file's, by its ID."""
        got = [{"id": 1, "streamType": 1, "codec": "h264", "selected": True},
               {"id": 2, "streamType": 2, "codec": "aac", "channels": 2, "selected": True},
               {"id": 5, "streamType": 3, "codec": "ass", "selected": True}]
        two = {**EPISODE, "Media": [media(8, "4k", [dict(s, id=s["id"] + 100) for s in STREAMS]), media(9, "1080")]}
        self.plex({"/status/sessions": [session("5", "1", got)], "/library/metadata/50": [two], "/library/metadata/40": [SHOW]})
        s = MS.sessions(OWNER)[0]
        t = MS.session_tracks(s, MS.item("50"))
        self.assertEqual((t["video_full_resolution"], t["audio_language_code"], t["audio_codec"], t["audio_channels"]),
                         ("1080p", "jpn", "eac3", "6"))
        self.assertEqual((t["subtitles"], t["subtitle_codec"], t["subtitle_language_code"]), (1, "srt", "eng"))

    def test_the_version_being_played(self):
        """Two versions of one resolution, both listed: the selected one, by its ID."""
        a, b = media(8, "1080", file="/data/a.mkv"), media(9, "1080", [dict(s, id=s["id"] + 100) for s in STREAMS], "/data/b.mkv")
        s = session("5", "1", [])
        s["Media"] = [a, {**b, "selected": True}]
        self.plex({"/status/sessions": [s], "/library/metadata/50": [{**EPISODE, "Media": [a, b]}],
                   "/library/metadata/40": [SHOW]})
        md = MS.item("50")
        t = MS.session_tracks(MS.sessions(OWNER)[0], md)
        v, note = c.pick_version(md["media_info"], t["video_full_resolution"], t["version_id"])
        self.assertEqual((v["parts"][0]["file"], note), ("/data/b.mkv", None))

    def test_a_past_plays_resolution_in_either_case(self):
        two = [{"id": "1", "video_full_resolution": "1080p"}, {"id": "2", "video_full_resolution": "4K"}]
        self.assertEqual(c.pick_version(two, "4k")[0]["id"], "2")

    def test_no_subtitles(self):
        self.plex({"/status/sessions": [session("5", "1", STREAMS[:2])], "/library/metadata/50": [EPISODE],
                   "/library/metadata/40": [SHOW]})
        self.assertEqual(MS.session_tracks(MS.sessions(OWNER)[0], MS.item("50"))["subtitles"], 0)


class SharedList(Base):
    def shared(self, xml):
        class Resp:
            headers = {}
            def read(self): return xml
            def __enter__(self): return self
            def __exit__(self, *a): return False
        with mock.patch("urllib.request.urlopen", lambda req, timeout=None: Resp()):
            return MS.shared_with("abc")

    def test_nobody_only_when_plex_tv_says_so(self):
        self.assertEqual(self.shared(b'<MediaContainer size="1"><SharedServer userID="7" accessToken="t"/></MediaContainer>'), {"7": "t"})
        self.assertEqual(self.shared(b'<MediaContainer size="0"/>'), {})
        for bad in (b"", b"<html/>", b"<MediaContainer/>", b'<MediaContainer size="3"/>', b"{}"):
            with self.assertRaises(ValueError):
                self.shared(bad)


class ThumbSpacing(unittest.TestCase):
    """How far apart a file's preview thumbnails are, from the start of the file Plex keeps them in."""
    def ask(self, times, unit=1000, magic=b"\x89BIF\r\n\x1a\n", extra=b"\xff" * 5000):
        import struct
        body = magic + struct.pack("<III", 0, len(times), unit) + b"\0" * 44
        body += b"".join(struct.pack("<II", t, 9000 + i) for i, t in enumerate(times)) + extra
        read = []

        class Resp:
            def read(self, n): read.append(n); return body[:n]
            def __enter__(self): return self
            def __exit__(self, *a): return False
        with mock.patch("urllib.request.urlopen", return_value=Resp()) as op, mock.patch.object(CFG, "PLEX_URL", "http://plex"):
            got = MS.plex.thumb_spacing(7)
        self.assertLess(max(read), 1000)                 # never the whole file
        self.assertIn("bytes=0-", op.call_args[0][0].get_header("Range"))
        return got

    def test_from_the_times_not_the_unit(self):
        self.assertEqual(self.ask([i * 2 for i in range(3600)]), 2)
        self.assertEqual(self.ask([i * 2002 for i in range(3600)], unit=1), 2.002)
        self.assertEqual(self.ask([i * 10 for i in range(20)], unit=0), 10)
        self.assertEqual(self.ask([0, 2, 4, 6, 14, 16, 18]), 2)      # a gap in them

    def test_nothing_to_go_by(self):
        self.assertIsNone(self.ask([0]))
        self.assertIsNone(self.ask([0, 2, 4], magic=b"<html>\0\0"))
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.HTTPError("u", 404, "no", {}, None)), \
                mock.patch.object(CFG, "PLEX_URL", "http://plex"):
            self.assertIsNone(MS.plex.thumb_spacing(7))


if __name__ == "__main__":
    unittest.main()
