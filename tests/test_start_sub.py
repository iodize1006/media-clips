"""The subtitle track the Clip screen starts on when no viewing names one
(web/api_play._start_sub): the one that fits the audio. Plex's leftover
selection alone would start burn-in on the translation under an anime
episode's English dub. A real viewing that names one track keeps it."""
import types
import unittest

try:
    import app
except Exception as e:             # fastapi missing in a bare checkout
    app, ERR = None, e

# An anime episode's layout: two English SRTs (1: the translation, 2: the
# Dubtitle, the English dub's script), an SDH copy of 2, a Japanese track.
STREAMS = [
    {"type": "2", "id": 1, "audio_language_code": "jpn"},
    {"type": "2", "id": 2, "audio_language_code": "eng"},
    {"type": "3", "id": 11, "subtitle_codec": "srt", "subtitle_language_code": "eng"},
    {"type": "3", "id": 12, "subtitle_codec": "srt", "subtitle_language_code": "eng"},
    {"type": "3", "id": 13, "subtitle_codec": "srt", "subtitle_language_code": "eng", "title": "SDH"},
    {"type": "3", "id": 14, "subtitle_codec": "srt", "subtitle_language_code": "jpn"},
]
AUDIO = [{"index": 0, "lang": "jpn", "kind": "voices"}, {"index": 1, "lang": "eng", "kind": "voices"}]
ANALYSIS = {"lang": "eng", "tracks": {
    "11": {"role": "full", "lang": "eng", "script": "translation", "voices": "jpn"},
    "12": {"role": "full", "lang": "eng", "script": "dub", "audio": 1, "matched": True},
    "13": {"role": "full", "lang": "eng", "script": "dub", "same_as": "12", "hi": True},
    "14": {"role": "full", "lang": "jpn", "voices": "jpn"},
}}


def item(sd, streams=STREAMS):
    return types.SimpleNamespace(sd=sd, part={"streams": streams})


LIBRARY = {"library": True, "subtitles": "1", "subtitle_codec": "srt", "subtitle_language_code": "eng"}
VIEWING = {"subtitles": "1", "subtitle_codec": "srt", "subtitle_language_code": "eng"}


@unittest.skipIf(app is None, "app not importable")
class StartSub(unittest.TestCase):
    def start(self, sd, audio=1, analysis=ANALYSIS, streams=STREAMS, selected=None):
        streams = [dict(s, selected="1") if s["id"] == selected else s for s in streams]
        return self.both(sd, audio, analysis, streams, selected)[0]["id"]

    def both(self, sd, audio=1, analysis=ANALYSIS, streams=STREAMS, selected=None, aud=AUDIO):
        streams = [dict(s, selected="1") if s["id"] == selected else s for s in streams]
        return app.APL._start_sub(item(sd, streams), analysis, audio, aud)

    def test_search_open_follows_the_dub(self):
        # Plex's leftover selection is the translation: the dub's script instead.
        self.assertEqual(self.start(LIBRARY, selected=11), 12)

    def test_search_open_with_japanese_audio_keeps_the_translation(self):
        self.assertEqual(self.start(LIBRARY, audio=0, selected=11), 11)

    def test_plain_before_sdh(self):
        self.assertEqual(self.start(LIBRARY, selected=13), 13)      # already fits: not moved
        self.assertEqual(self.start(LIBRARY, selected=11), 12)      # moved: the plain one, not the SDH copy

    def test_viewing_with_several_matches_follows_the_dub(self):
        # Two (three) English SRTs match the viewing's codec and language: a guess.
        self.assertFalse(app.c.viewing_pins_subtitle(item(VIEWING)))
        self.assertEqual(self.start(VIEWING), 12)

    def test_viewing_with_one_match_keeps_it(self):
        # One English PGS watched under the dub: a real choice, kept.
        streams = [*STREAMS[:2], {"type": "3", "id": 21, "subtitle_codec": "pgs", "subtitle_language_code": "eng"},
                   *STREAMS[3:]]
        an = {"lang": "eng", "tracks": dict(ANALYSIS["tracks"], **{"21": ANALYSIS["tracks"]["11"]})}
        sd = dict(VIEWING, subtitle_codec="pgs")
        self.assertTrue(app.c.viewing_pins_subtitle(item(sd, streams)))
        self.assertEqual(self.start(sd, analysis=an, streams=streams), 21)

    def test_viewing_with_no_match_follows_the_dub(self):
        sd = dict(VIEWING, subtitle_codec="pgs")             # the file was replaced: no PGS now
        self.assertFalse(app.c.viewing_pins_subtitle(item(sd)))
        self.assertEqual(self.start(sd, selected=11), 12)

    def test_unread_file_unchanged(self):
        self.assertEqual(self.start(LIBRARY, analysis=None, selected=11), 11)

    def test_unpaired_dub_script_never_guessed(self):
        tracks = dict(ANALYSIS["tracks"], **{"12": {"role": "full", "lang": "eng", "script": "dub"},
                                              "13": {"role": "full", "lang": "eng", "script": "dub", "same_as": "12"}})
        an = {"lang": "eng", "tracks": tracks}
        self.assertEqual(self.start(LIBRARY, analysis=an, selected=11), 11)
        # An unpaired script might be these voices': not known to be missing, so not Off.
        self.assertFalse(self.both(LIBRARY, analysis=an, selected=11)[1])

    def test_out_of_sync_never_picked(self):
        tracks = dict(ANALYSIS["tracks"], **{"12": dict(ANALYSIS["tracks"]["12"], out_of_sync=True)})
        self.assertEqual(self.start(LIBRARY, analysis={"lang": "eng", "tracks": tracks}, selected=11), 13)

    def test_two_letter_text_tag_read_as_the_page_reads_it(self):
        # Page's langOk: "en" isn't "eng" (no two-letter mapping): not a fit at either end.
        streams = [dict(s, subtitle_language_code="en") if s["id"] in (12, 13) else s for s in STREAMS]
        tracks = dict(ANALYSIS["tracks"], **{"12": dict(ANALYSIS["tracks"]["12"], lang="und"),
                                              "13": dict(ANALYSIS["tracks"]["13"], lang="und")})
        self.assertEqual(self.start(LIBRARY, analysis={"lang": "eng", "tracks": tracks}, streams=streams, selected=11), 11)

    def test_unknown_voices_match_nothing(self):
        aud = [AUDIO[0], dict(AUDIO[1], lang="und")]
        tracks = dict(ANALYSIS["tracks"], **{"11": dict(ANALYSIS["tracks"]["11"], voices="und"),
                                              "12": {"role": "full", "lang": "eng", "script": "dub"},     # not paired
                                              "13": {"role": "full", "lang": "eng", "script": "dub", "same_as": "12"}})
        self.assertEqual(app.APL._audio_fit(item(LIBRARY), {"lang": "eng", "tracks": tracks}, 1, aud), [])

    def test_commentary_audio_moves_nothing(self):
        aud = [AUDIO[0], dict(AUDIO[1], kind="commentary")]
        got, off = app.APL._start_sub(item(LIBRARY, [dict(s, selected="1") if s["id"] == 11 else s for s in STREAMS]),
                                      ANALYSIS, 1, aud)
        self.assertEqual((got["id"], off), (11, False))

    # An anime episode's English dub with no text written for the voices
    # heard: the signs/songs track, else Off.
    def episode(self):
        streams = [*STREAMS[:2],
                   {"type": "3", "id": 31, "subtitle_codec": "ass", "subtitle_language_code": "eng", "title": "Full Subtitles"},
                   {"type": "3", "id": 32, "subtitle_codec": "ass", "subtitle_language_code": "eng", "title": "Signs & Songs"}]
        an = {"lang": "eng", "tracks": {"31": {"role": "full", "lang": "eng", "script": "translation", "voices": "jpn"},
                                        "32": {"role": "partial", "lang": "eng"}}}
        return streams, an

    def test_dub_with_no_script_starts_on_its_signs(self):
        streams, an = self.episode()
        got, off = self.both(LIBRARY, analysis=an, streams=streams, selected=31)
        self.assertEqual((got["id"], off), (32, False))
        got, off = self.both(LIBRARY, audio=0, analysis=an, streams=streams, selected=31)   # Japanese: the translation
        self.assertEqual((got["id"], off), (31, False))

    def test_signs_titled_first_then_forced(self):
        streams, an = self.episode()
        streams = streams[:3] + [{"type": "3", "id": 33, "subtitle_codec": "ass", "subtitle_language_code": "eng", "subtitle_forced": "1"},
                                 streams[3]]
        an = {"lang": "eng", "tracks": dict(an["tracks"], **{"33": {"role": "partial", "lang": "eng"}})}
        self.assertEqual(self.both(LIBRARY, analysis=an, streams=streams, selected=31)[0]["id"], 32)
        streams = [dict(x, title="") if x["id"] == 32 else x for x in streams]
        self.assertEqual(self.both(LIBRARY, analysis=an, streams=streams, selected=31)[0]["id"], 33)

    def test_signs_titles_from_the_file(self):
        # The media server's listing has no subtitle titles: the file's own
        # (c.sub_titles) rank the signs, as the picker shows them.
        from unittest import mock
        streams, an = self.episode()
        streams = [dict(x, title="") if x["type"] == "3" else x for x in streams]
        streams = streams[:3] + [{"type": "3", "id": 33, "subtitle_codec": "ass", "subtitle_language_code": "eng"}, streams[3]]
        an = {"lang": "eng", "tracks": dict(an["tracks"], **{"33": {"role": "partial", "lang": "eng"}})}
        it = item(LIBRARY, [dict(x, selected="1") if x["id"] == 31 else x for x in streams])
        it.src = "/x.mkv"
        subs = [{"pos": i, "id": x["id"], "title": "", "external": False} for i, x in enumerate(streams[2:])]
        with mock.patch.object(app.c, "subtitle_tracks", lambda i: subs), \
             mock.patch.object(app.c, "sub_titles", lambda p: ["Full Subtitles", "Karaoke", "Signs & Songs"]):
            self.assertEqual(app.APL._start_sub(it, an, 1, AUDIO)[0]["id"], 32)

    def test_no_signs_in_the_audio_language_starts_off(self):
        streams, an = self.episode()
        an = {"lang": "eng", "tracks": dict(an["tracks"], **{"32": {"role": "partial", "lang": "jpn"}})}
        got, off = self.both(LIBRARY, analysis=an, streams=streams, selected=31)
        self.assertEqual((got["id"], off), (31, True))

    def test_viewing_named_track_still_wins(self):
        streams, an = self.episode()
        sd = dict(VIEWING, subtitle_codec="ass")
        streams = [x for x in streams if x["id"] != 32]            # one English ASS: the viewing names it
        an = {"lang": "eng", "tracks": {"31": an["tracks"]["31"]}}
        self.assertTrue(app.c.viewing_pins_subtitle(item(sd, streams)))
        self.assertEqual(self.both(sd, analysis=an, streams=streams)[0]["id"], 31)
        self.assertFalse(self.both(sd, analysis=an, streams=streams)[1])

    def test_unknown_voices_keep_the_selected_track(self):
        # An English film with a French dub and one SRT whose voices can't be
        # told: it fits nothing, but a script isn't known to be missing, so
        # burn-in keeps its start (not Off).
        streams = [*STREAMS[:2], {"type": "3", "id": 41, "subtitle_codec": "srt", "subtitle_language_code": "eng"}]
        an = {"lang": "eng", "tracks": {"41": {"role": "full", "lang": "eng", "script": "translation", "voices": ""}}}
        got, off = self.both(LIBRARY, analysis=an, streams=streams, selected=41)
        self.assertEqual((got["id"], off), (41, False))
        # An unpaired dub script in the file: the same.
        an = {"lang": "eng", "tracks": {"41": {"role": "full", "lang": "eng", "script": "translation", "voices": "jpn"},
                                        "42": {"role": "full", "lang": "eng", "script": "dub"}}}
        streams = streams + [{"type": "3", "id": 42, "subtitle_codec": "srt", "subtitle_language_code": "eng"}]
        self.assertFalse(self.both(LIBRARY, analysis=an, streams=streams, selected=41)[1])
        # Listening found no text for this audio: Off after all.
        an = dict(an, audio_text={"1": "none"})
        self.assertTrue(self.both(LIBRARY, analysis=an, streams=streams, selected=41)[1])

    def test_out_of_sync_signs_skipped(self):
        streams, an = self.episode()
        an = {"lang": "eng", "tracks": dict(an["tracks"], **{"32": {"role": "partial", "lang": "eng", "out_of_sync": True}})}
        self.assertTrue(self.both(LIBRARY, analysis=an, streams=streams, selected=31)[1])

    def test_unknown_audio_language_keeps_the_selected_track(self):
        streams, an = self.episode()
        aud = [AUDIO[0], dict(AUDIO[1], lang="und")]
        got, off = self.both(LIBRARY, analysis=an, streams=streams, selected=31, aud=aud)
        self.assertEqual((got["id"], off), (31, False))


@unittest.skipIf(app is None, "app not importable")
class QuickClipFollows(unittest.TestCase):
    """A Save with no track named (Quick clip) gets the same pick."""

    def test_live_session_with_several_matches(self):
        from unittest import mock
        it = types.SimpleNamespace(sd=dict(VIEWING), part={"streams": STREAMS}, src="/x.mkv")
        res = types.SimpleNamespace(view=lambda: ANALYSIS)
        with mock.patch.object(app.RO, "_result", lambda item, want: res), \
             mock.patch.object(app.c, "pick_audio", lambda *a: (1, "")), \
             mock.patch.object(app.c, "audio_tracks", lambda p: [dict(t) for t in AUDIO]):
            self.assertEqual(app.APL._default_sub_id(it, None, None), 12)
            it.sd = dict(VIEWING, subtitle_codec="ass")      # matches nothing: still a guess
            self.assertEqual(app.APL._default_sub_id(it, None, None), 12)

    def test_no_fit_and_no_signs_saves_without_subtitles(self):
        from unittest import mock
        tracks = dict(ANALYSIS["tracks"], **{"12": {"role": "full", "lang": "eng", "script": "dub"},
                                              "13": {"role": "full", "lang": "eng", "script": "dub", "same_as": "12"}})
        it = types.SimpleNamespace(sd=dict(LIBRARY), part={"streams": STREAMS}, src="/x.mkv")
        res = types.SimpleNamespace(view=lambda: {"lang": "eng", "tracks": tracks, "audio_text": {"1": "none"}})
        with mock.patch.object(app.RO, "_result", lambda item, want: res), \
             mock.patch.object(app.c, "pick_audio", lambda *a: (1, "")), \
             mock.patch.object(app.c, "audio_tracks", lambda p: [dict(t) for t in AUDIO]):
            self.assertEqual(app.APL._default_sub_id(it, None, None), app.APL.OFF)


if __name__ == "__main__":
    unittest.main()
