"""pick_audio / _library_sd and commentary tracks.
Run: python3 tools/run_tests.py test_pick_audio"""
import unittest
from unittest import mock

import clipper as c

TRACKS = [{"codec_name": "aac", "channels": 6, "tags": {"language": "eng"}},
          {"codec_name": "aac", "channels": 2, "tags": {"language": "eng", "title": "Commentary"}}]
PLEX = [{"type": 2, "audio_language_code": "eng", "audio_codec": "aac", "audio_channels": 6, "title": ""},
        {"type": 2, "audio_language_code": "eng", "audio_codec": "aac", "audio_channels": 2,
         "title": "Commentary", "selected": "1"}]


def md(streams):
    return {"media_info": [{"parts": [{"streams": streams}]}]}


class PickAudio(unittest.TestCase):
    def pick(self, sd, tracks=TRACKS, plex=PLEX):
        with mock.patch.object(c, "ffprobe_audio", return_value=tracks):
            return c.pick_audio("x", sd, plex)[0]

    def test_library_pick_skips_selected_commentary(self):
        self.assertEqual(self.pick(c._library_sd(md(PLEX))), 0)

    def test_library_sd_itself_passes_over_commentary(self):
        """_library_sd's own commentary check, tested directly: through
        pick_audio a missing check wouldn't show (pick_audio covers for it on
        these tracks). The recorded track it hands on is the first plain one."""
        plex = [{"type": 2, "audio_language_code": "jpn", "audio_codec": "flac", "audio_channels": 2, "title": ""},
                {"type": 2, "audio_language_code": "eng", "audio_codec": "ac3", "audio_channels": 2,
                 "title": "Director's Commentary", "selected": "1"}]
        sd = c._library_sd(md(plex))
        self.assertEqual((sd["audio_language_code"], sd["audio_codec"]), ("jpn", "flac"))
        sd = c._library_sd(md(plex[1:]))                  # only commentary: kept
        self.assertEqual(sd["audio_codec"], "ac3")

    def test_library_pick_skips_commentary_without_plex_titles(self):
        plex = [dict(s, title="") for s in PLEX]          # Tautulli without titles
        self.assertEqual(self.pick(c._library_sd(md(plex)), plex=plex), 0)

    def test_viewing_keeps_the_commentary_it_played(self):
        sd = {"audio_language_code": "eng", "audio_codec": "aac", "audio_channels": 2}
        self.assertEqual(self.pick(sd), 1)

    def test_tie_prefers_plain_track(self):
        tracks = [dict(TRACKS[1], channels=6), TRACKS[0]]   # commentary first, same format
        plex = [dict(PLEX[1], audio_channels=6), dict(PLEX[0])]
        sd = {"audio_language_code": "eng", "audio_codec": "aac", "audio_channels": 6}
        self.assertEqual(self.pick(sd, tracks, plex), 1)

    def test_only_commentary_still_picks_it(self):
        self.assertEqual(self.pick(c._library_sd(md(PLEX[1:])), TRACKS[1:], PLEX[1:]), 0)



class AudioRoles(unittest.TestCase):
    """What each audio track is, for its pill: voices, commentary or described, and whether the title calls it a dub."""

    def kinds(self, *tracks):
        import app
        return [(t["kind"], t["dub"]) for t in app.APL.audio_roles(
            [{"lang": l, "title": ti, **({"disposition": d[0]} if d else {})} for l, ti, *d in tracks])]

    def test_titled_dubs(self):                           # an anime film
        self.assertEqual(self.kinds(("eng", "Harbor Sound! Dub"), ("jpn", ""), ("eng", "Kestrel Dub")),
                         [("voices", True), ("voices", False), ("voices", True)])

    def test_commentary_by_title_or_flag(self):
        self.assertEqual(self.kinds(("eng", ""), ("eng", "Director's Commentary"), ("eng", "", {"comment": 1})),
                         [("voices", False), ("commentary", False), ("commentary", False)])

    def test_described_by_title_or_flag(self):
        self.assertEqual(self.kinds(("eng", "Audio Description"), ("eng", "Descriptive Video Service"),
                                    ("eng", "", {"visual_impaired": 1}), ("eng", "", {"descriptions": 1})),
                         [("described", False)] * 4)

    def test_flags_dont_leak(self):
        import app
        t = app.APL.audio_roles([{"lang": "eng", "title": "", "disposition": {"comment": 1}}])[0]
        self.assertNotIn("disposition", t)


class AudioProbeOnce(unittest.TestCase):
    # The Clip screen needs the same file's audio list more than once; ffprobe runs once for it.
    def test_probed_once_per_version_of_the_file(self):
        import json, os, subprocess, tempfile
        d = tempfile.mkdtemp(); p = os.path.join(d, "a.mkv"); open(p, "wb").close()
        c._audio_probes.clear()
        done = mock.Mock(stdout=json.dumps({"streams": [{"index": 1, "codec_name": "aac"}]}))
        with mock.patch.object(subprocess, "run", return_value=done) as run:
            a, b = c.ffprobe_audio(p), c.ffprobe_audio(p)
            self.assertEqual(run.call_count, 1)
            self.assertEqual(a, b)
            a[0]["index"] = 9                                   # a caller's change doesn't reach the cache
            self.assertEqual(c.ffprobe_audio(p)[0]["index"], 1)
            st = os.stat(p); os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
            c.ffprobe_audio(p)
            self.assertEqual(run.call_count, 2)                 # a new version of the file is probed again
            self.assertEqual(run.call_args.kwargs.get("timeout"), c.PROBE_TIMEOUT)

    def test_a_stuck_probe_is_a_plain_error(self):
        import subprocess
        c._audio_probes.clear()
        with mock.patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("ffprobe", 30)):
            with self.assertRaises(c.ClipError) as e:
                c.ffprobe_audio("/nowhere/x.mkv")
        self.assertEqual(e.exception.status, 502)


if __name__ == "__main__":
    unittest.main()
