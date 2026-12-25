"""Tests for ingest.py. Run: python3 tools/run_tests.py test_ingest

Fixtures are shaped like real files, as tools/subs_survey.py reports them:
style names, event counts and tags as found, with made-up lines."""
import unittest

import ingest as I

HEADER = """[Script Info]
ScriptType: v4.00+

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,20,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

ENGLISH = [
    "Where are you going this late?", "I don't know what you mean.", "It's not your fault, you know.",
    "We have to get back before dark.", "What is that thing in the sky?", "Nobody goes near the wall.",
    "I'm going to the old mill tomorrow.", "Are you sure that this is the right way?",
    "You should eat something first.", "Thank you for waiting for me.", "Is that the bell?",
    "I can't hear anything at all.", "Then we should go together.", "Don't worry about it so much.",
]
ENGLISH_DUB = [
    "Hey, where do you think you're headed?", "No idea what you're talking about.",
    "Don't blame yourself for it.", "Let's head home before the sun sets.",
    "Whoa, what's that up there?", "Nobody ever goes by the wall.", "Tomorrow I'm heading to the old mill.",
    "You're positive we're going the right way?", "Grab a bite to eat first.", "Thanks for hanging on.",
    "Was that the bell just now?", "I can't hear a thing.", "So let's go there together.", "Quit worrying.",
]
FILIPINO = ["Kumusta sa bayan?", "Pinakausap mo sa 'kin sa daungan?", "Hindi ko alam kung ano ang sinasabi mo.",
            "Okay lang ba siya?", "Saan ka pupunta ngayong gabi?", "Kailangan na nating umuwi.",
            "Ano ba 'yan sa labas?", "Wala akong narinig.", "Sige, sabay na tayo.", "Huwag kang mag-alala."]
DANISH = ["Hvad er det, du siger?", "Jeg ved det ikke.", "Det er ikke din skyld.",
          "Vi skal hjem nu, ikke?", "Har du set den?", "Jeg kan ikke høre det."]


def ts(ms):
    cs = ms // 10
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def ass(events):
    """events: (style, start_s, end_s, text)."""
    rows = [f"Dialogue: 0,{ts(int(a * 1000))},{ts(int(b * 1000))},{st},,0,0,0,,{tx}" for st, a, b, tx in events]
    return HEADER + "\n".join(rows) + "\n"


def dialogue(n, start, end, style="Default", lines=ENGLISH):
    step = (end - start) / n
    return [(style, start + i * step, start + i * step + 2, f"{lines[i % len(lines)]} ({i})") for i in range(n)]


def ed_block(start=1299):
    out = []
    for i in range(13):
        out.append(("EDE", start + i * 5, start + i * 5 + 4, f"The river carries the light number {i}"))
        out.append(("EDR", start + i * 5, start + i * 5 + 4, f"kaze ni nagare {i}"))
    return out


def titles():
    return [("Title", 73, 77, "{\\pos(320,200)}Lamp"), ("Title", 73, 77, "{\\pos(320,240)}Lantern"),
            ("Title", 73, 77, "{\\pos(320,280)}Kettle"), ("Note", 898, 901, "Dara Mio Lenn Tova Sefa")]


def meta(id, lang, title="", codec="ass", forced=False, selected=False, external=False):
    return dict(id=id, lang=lang, title=title, codec=codec, forced=forced, selected=selected, external=external)


class Cleaning(unittest.TestCase):
    def test_song_and_sign_styles(self):
        for name in ("EDE", "EDR", "OP_Romaji", "ED_English", "OP", "ed", "op1", "ED-TL",
                     "Opening", "Insert Song", "Karaoke", "Lyrics"):
            self.assertEqual(I.style_kind(name), "song", name)
        for name in ("Title", "ep title", "Episode_Title", "Sign", "signs-2", "Note", "TLnote", "TS",
                     "Typeset", "Screen text"):
            self.assertEqual(I.style_kind(name), "sign", name)
        for name in ("Default", "Alt", "Italics", "Flashback", "Subtitle", "Edward", "Top", "Narrator",
                     "Opinion", "Editor"):
            self.assertIsNone(I.style_kind(name), name)

    def test_a_line_timed_inf_is_left_out(self):
        # "0:00:inf" raises OverflowError when converted; that must not fail the whole file.
        text = ass([("Default", 1, 2, "Good line."), ("Default", 3, 4, "Bad line.")])
        text = text.replace("0:00:04.00", "0:00:inf", 1)
        self.assertIn("0:00:inf", text)
        evs = I.parse_ass(text)
        self.assertEqual([e.raw for e in evs], ["Good line."])

    def test_line_rules(self):
        evs = I.parse_ass(ass([
            ("Default", 1, 2, "{\\i1}Is this the place?{\\i0}"),
            ("Default", 3, 4, "{\\k20}la {\\k30}la"),                 # karaoke
            ("Default", 5, 6, "♪ Sail across the harbour ♪"),               # lyrics in SRT style
            ("Default", 7, 8, "{\\pos(10,10)}OLD MILL"),               # positioned sign
            ("Default", 9, 10, "{\\p1}m 0 0 l 100 0 100 100{\\p0}"),   # drawing
            ("Default", 11, 12, "TL Note: kazegumo means wind clouds"),
            ("Default", 13, 14, "First line\\Nsecond line"),
            ("Default", 13, 14, "First line\\Nsecond line"),           # stacked copy
        ]))
        lines, dropped = I.clean(evs)
        self.assertEqual([l[2] for l in lines], ["Is this the place?", "First line\nsecond line"])
        self.assertEqual(dropped, {"song": 2, "sign": 2, "drawing": 1, "duplicate": 1})

    def test_numbers_are_not_drawings(self):
        # Lines made of digits, dots, dashes and m/l/b/s/p/c/n look like
        # drawings left as text, but are kept, from a hand-picked track too.
        said = ["42.", "911.", "1999.", "10-4.", "3... 2... 1...", "...", "mmm.", "pls", "m."]
        for styles in (True, False):
            for t in said:
                self.assertIsNone(I.line_drop_reason(I.Event("Default", 0, 1000, t), styles=styles), t)
        for t in ("m 0 0 l 100 0 100 100", "m 0 0 l 10.5 0 10.5 -20 b 1 2 3 4 5 6 c", "m 5 5"):
            self.assertEqual(I.line_drop_reason(I.Event("Default", 0, 1000, t)), "empty", t)
        text = ass([("Default", 1, 2, "42."), ("Default", 3, 4, "Forty-two.")])
        self.assertEqual([l["t"] for l in I.display_lines(text)], ["42.", "Forty-two."])

    def test_sung_speaker_drops_only_itself(self):
        # One sung half of a two-speaker SDH cue doesn't drop the spoken half.
        evs = I.parse_ass(ass([
            ("Default", 1, 2, "- Hello, John.\\N- ♪ La la la ♪"),
            ("Default", 3, 4, "- ♪ La la la ♪\\N- What was that?"),
            ("Default", 5, 6, "- ♪ Sail on ♪\\N- ♪ across the harbour ♪"),        # both sing
            ("Default", 7, 8, "♪ Sail across the harbour\\Nlet the lanterns\\Nfollow me home ♪"),   # a song's middle row
            ("Default", 9, 10, "Plain line."),
        ]))
        lines, dropped = I.clean(evs)
        self.assertEqual([l[2] for l in lines], ["- Hello, John.", "- What was that?", "Plain line."])
        self.assertEqual(dropped, {"song": 2})
        # A track picked by hand still lists everything as it is.
        self.assertEqual(len(I.clean(evs, styles=False)[0]), 5)

    def test_two_letter_codes(self):
        # An .idx names languages in ISO 639-1.
        for two, three in (("it", "ita"), ("pt", "por"), ("nl", "dut"), ("sv", "swe"), ("ru", "rus"),
                           ("pl", "pol"), ("ko", "kor"), ("zh", "chi"), ("en", "eng"), ("no", "nor")):
            self.assertEqual(I.lang_norm(two), I.lang_norm(three), two)
        for code in I._STOP:
            self.assertIn(code, set(I._LANG_ALIASES.values()) | {"eng"}, code)

    def test_character_named_style_survives(self):
        # Some fansubs name styles after characters: "Ed" spread over the
        # episode is dialogue, an "EDE" block at the end is a song.
        evs = I.parse_ass(ass(dialogue(100, 60, 1300, style="Ed") + ed_block()))
        lines, dropped = I.clean(evs)
        self.assertEqual(len(lines), 100)
        self.assertEqual(dropped["song"], 26)

    def test_fully_positioned_dialogue_style_survives(self):
        evs = I.parse_ass(ass([(st, a, b, "{\\pos(320,450)}" + tx) for st, a, b, tx in dialogue(60, 60, 1300)]))
        self.assertEqual(len(I.clean(evs)[0]), 60)

    def test_hand_picked_track_keeps_everything(self):
        text = ass(ed_block() + titles())
        self.assertEqual(I.display_lines(text), [])
        self.assertEqual(len(I.display_lines(text, styles=False)), 30)


class Language(unittest.TestCase):
    def test_from_text(self):
        self.assertEqual(I.detect_language(ENGLISH * 3), "eng")
        self.assertEqual(I.detect_language(DANISH * 5), "dan")
        self.assertEqual(I.detect_language(["どこへ行くの？", "わからない。", "ありがとう"] * 10), "jpn")
        self.assertEqual(I.detect_language(["Hi."]), "und")

    def test_tag_only_when_text_cant_tell(self):
        t = I.analyse_track(meta("1", "fre"), ass([("Default", 1, 2, "OK.")]))
        self.assertEqual((t.lang, t.lang_from), ("fre", "tag"))
        t = I.analyse_track(meta("2", "jpn", "j"), ass(dialogue(50, 60, 1300)))
        self.assertEqual((t.lang, t.lang_from), ("eng", "text"))


class Survey(unittest.TestCase):
    """Track layouts as found in real files."""

    def pick(self, tracks, audio, duration, **kw):
        ts_ = [I.analyse_track(m, a) for m, a in tracks]
        return I.choose(ts_, "eng", audio, duration, **kw)

    def test_translation_tagged_japanese_beside_a_lyrics_track(self):
        # `e` (tagged eng, default): ED lyrics, title card, a note. `j`
        # (tagged jpn): the full English translation.
        e = ass(ed_block() + titles())
        j = ass(dialogue(335, 101, 1287) + dialogue(5, 651, 922, style="Alt") + ed_block() + titles())
        p = self.pick([(meta("3", "eng", "e", selected=True), e), (meta("4", "jpn", "j"), j)],
                      ["eng", "jpn"], 1378)
        self.assertEqual([t.id for t in p["index"]], ["4"])
        self.assertEqual(p["index"][0].script, "translation")
        self.assertEqual(len(p["index"][0].lines), 340)
        self.assertEqual(p["dialogue"].id, "4")
        self.assertEqual(p["tracks"][0].role, "partial")         # lyrics and a title card are signs/songs

    def test_typeset_signs_are_signs_not_empty(self):
        # An anime episode's "Signs & Songs" track: typeset signs built
        # from clipped one-letter slices; no dialogue survives, but it's a
        # signs track (burn-in under a dub), and a truly empty one stays empty.
        sl = r"{\an4\pos(517,1002)\fs150\clip(%d,0,%d,1080)\fad(0,500)}o"
        signs = ass([("OP-ENG", 130.88, 133.71, sl % (517 + 2 * i, 519 + 2 * i)) for i in range(40)])
        full = ass(dialogue(300, 20, 1400))
        p = self.pick([(meta("3", "eng", "Full Subtitles"), full), (meta("4", "eng", "Signs & Songs"), signs),
                       (meta("5", "eng", "Nothing"), HEADER)], ["jpn", "eng"], 1436)
        roles = {t.id: t.role for t in p["tracks"]}
        self.assertEqual(roles, {"3": "full", "4": "partial", "5": "empty"})
        # An image track whose OCR kept nothing is a misread, not signs.
        t = I.analyse_track(meta("6", "eng", "", codec="pgs"), signs)
        I.assign_roles([t], 1436)
        self.assertEqual(t.role, "empty")

    def test_romaji_and_english_songs_are_not_dialogue(self):
        songs = []
        for i in range(10):
            songs += [("ED_Romaji", 1302 + i * 5, 1306 + i * 5, f"ashita mo umi e {i}"),
                      ("ED_English", 1302 + i * 5, 1306 + i * 5, f"The tide that brings me home {i}")]
        for i in range(8):
            songs += [("OP_Romaji", 162 + i * 5, 166 + i * 5, f"light the lamp for me {i}"),
                      ("OP_English", 162 + i * 5, 166 + i * 5, f"I count the waves tonight {i}")]
        title = [("Title", 211, 215, "{\\pos(300,300)}The Grey Harbour")]
        signs = ass(songs + title)
        subs = ass(dialogue(258, 15, 1368) + songs + title)
        p = self.pick([(meta("3", "eng", "Signs [Grp]", forced=True, selected=True), signs),
                       (meta("4", "jpn", "Subtitles [Grp]"), subs)], ["eng", "jpn"], 1371)
        self.assertEqual([t.id for t in p["index"]], ["4"])
        self.assertEqual(p["index"][0].script, "translation")
        self.assertEqual(len(p["index"][0].lines), 258)

    def test_episode_title_signs(self):
        sns = ass([("ep title", 34, 38, "{\\pos(1,1)}Keeper of the Light"),
                   ("ep title", 34, 38, "{\\pos(1,1)}Keeper of the Light"),
                   ("title", 25, 30, "Northern Arc The Lamp at the End")])
        full = ass(dialogue(282, 9, 1457))
        p = self.pick([(meta("3", "eng", "Signs & Songs", forced=True, selected=True), sns),
                       (meta("4", "eng", "Full Subtitles [Grp]"), full)], ["eng", "jpn"], 1500)
        self.assertEqual([t.id for t in p["index"]], ["4"])
        self.assertEqual(p["index"][0].script, "translation")

    def test_plain_beats_sdh(self):
        # A film: English plain and SDH (as text, after Bazarr); English audio only.
        plain = dialogue(1300, 60, 5400)
        sdh = [(s, a, b, f"[DOOR SLAMS] {t}" if i % 4 == 0 else t) for i, (s, a, b, t) in enumerate(plain)]
        p = self.pick([(meta("2", "eng", "", codec="srt"), ass(plain)),
                       (meta("3", "eng", "SDH", codec="srt"), ass(sdh))], ["eng"], 5436)
        self.assertEqual([t.id for t in p["index"]], ["2"])
        self.assertEqual(p["index"][0].script, "original")
        self.assertEqual(p["tracks"][1].note, "same script as track 2")


class Scripts(unittest.TestCase):
    def tracks(self):
        sub = I.analyse_track(meta("4", "eng", "English [Full]"), ass(dialogue(300, 60, 1400)))
        dub = I.analyse_track(meta("5", "eng", "English [Dubtitles]"),
                              ass(dialogue(300, 60, 1400, lines=ENGLISH_DUB)))
        return [sub, dub]

    def test_dub_and_translation_both_indexed(self):
        p = I.choose(self.tracks(), "eng", ["eng", "jpn"], 1440)
        self.assertEqual([(t.id, t.script) for t in p["index"]], [("4", "translation"), ("5", "dub")])

    def test_dialogue_mode_follows_the_audio(self):
        self.assertEqual(I.choose(self.tracks(), "eng", ["eng", "jpn"], 1440, viewing_audio="jpn")["dialogue"].id, "4")
        self.assertEqual(I.choose(self.tracks(), "eng", ["eng", "jpn"], 1440, viewing_audio="eng")["dialogue"].id, "5")

    def test_prefer_id_changes_dialogue_not_index(self):
        p = I.choose(self.tracks(), "eng", ["eng", "jpn"], 1440, viewing_audio="jpn", prefer_id="5")
        self.assertEqual(p["dialogue"].id, "5")
        self.assertEqual(len(p["index"]), 2)

    def test_honorifics_variant_is_a_duplicate(self):
        a = dialogue(300, 60, 1400)
        b = [(s, x, y, t.replace("Thank you", "Thank you, Mira-san")) for s, x, y, t in a]
        p = I.choose([I.analyse_track(meta("4", "eng", "Full"), ass(a)),
                      I.analyse_track(meta("5", "eng", "Full (Honorifics)"), ass(b))], "eng", ["eng", "jpn"], 1440)
        self.assertEqual(len(p["index"]), 1)


class Roles(unittest.TestCase):
    def test_forced_foreign_parts_alone_is_not_dialogue(self):
        t = I.analyse_track(meta("2", "eng", "Forced", forced=True), ass(dialogue(30, 600, 6000)))
        p = I.choose([t], "eng", ["eng"], 7200)
        self.assertEqual(p["index"], [])
        self.assertEqual(t.role, "partial")

    # Films that barely talk.
    def sparse(self, n, minutes, title="", forced=False):
        t = I.analyse_track(meta("2", "eng", title, forced=forced), ass(dialogue(n, 60, minutes * 60 - 60)))
        return t, I.choose([t], "eng", ["eng"], minutes * 60)

    def test_sparse_film_is_indexed(self):
        t, p = self.sparse(285, 200)                 # a slow film: 1.4/min
        self.assertEqual((t.role, len(p["index"])), ("full", 1))

    def test_long_takes_counted_by_lines(self):
        t, p = self.sparse(220, 450)                 # a 7.5-hour film: 0.5/min, 220 lines
        self.assertEqual(len(p["index"]), 1)

    def test_forced_stays_out_however_sparse(self):
        for kw in ({"forced": True}, {"title": "English (Forced)"}):
            t, p = self.sparse(285, 200, **kw)
            self.assertEqual(p["index"], [], kw)
        t, p = self.sparse(124, 170)                 # a film's forced track, unflagged: 0.7/min
        self.assertEqual(p["index"], [])

    def test_not_when_a_full_track_exists(self):
        full = I.analyse_track(meta("3", "eng", "Full"), ass(dialogue(300, 60, 1400)))
        sparse = I.analyse_track(meta("4", "eng", "Signs"), ass(dialogue(40, 60, 1400, lines=ENGLISH[::-1])))
        p = I.choose([full, sparse], "eng", ["eng"], 1440)
        self.assertEqual([t.id for t in p["index"]], ["3"])
        self.assertEqual(sparse.role, "partial")

    def test_other_language_not_indexed(self):
        t = I.analyse_track(meta("2", "dan"), ass(dialogue(200, 60, 1400, lines=DANISH)))
        p = I.choose([t], "eng", ["eng"], 1440)
        self.assertEqual(p["index"], [])
        self.assertEqual(I.choose([t], "dan", ["eng"], 1440)["index"][0].script, "translation")


class TwoEnglishTracks(unittest.TestCase):
    """A film with two English tracks split into lines differently, and a
    Filipino track tagged English. One English track indexed."""

    def tracks(self):
        script = [ENGLISH[i % len(ENGLISH)] + f" Line {i} here." for i in range(600)]
        # Same words, lines paired up differently (two speakers on one line, then split).
        a = [("Default", 60 + i * 9, 62 + i * 9, f"- {script[2 * i]}\\N- {script[2 * i + 1]}") for i in range(300)]
        b = [("Default", 60 + i * 4.5, 62 + i * 4.5, script[i]) for i in range(600)]
        fil = dialogue(500, 60, 5400, lines=FILIPINO)
        return [I.analyse_track(meta("3", "eng"), ass(a)),
                I.analyse_track(meta("4", "eng", "SDH"), ass(b)),
                I.analyse_track(meta("5", "eng"), ass(fil))]

    def test_filipino_tagged_english_is_not_english(self):
        t = self.tracks()[2]
        self.assertEqual(t.lang, "tgl")

    def test_mistagged_unknown_language_is_not_trusted(self):
        # A language with no word list, tagged English: not English.
        made_up = ["Zorbu vekta nimol saradi?", "Kelpo turim vashka dulen.", "Mirto zafel unkara bost."]
        t = I.analyse_track(meta("6", "eng"), ass(dialogue(400, 60, 5400, lines=made_up)))
        self.assertEqual(t.lang, "und")

    def test_one_english_track(self):
        p = I.choose(self.tracks(), "eng", ["eng"], 5880)
        self.assertEqual([t.id for t in p["index"]], ["3"])
        self.assertEqual(p["tracks"][1].note, "same script as track 3")


if __name__ == "__main__":
    unittest.main()


class DropSamples(unittest.TestCase):
    def test_reasons_with_spread_samples(self):
        s = I.drop_samples(ass(dialogue(50, 60, 1300) + ed_block() + titles()), per_reason=2)
        self.assertEqual(set(s), {"song", "sign"})
        self.assertEqual(len(s["song"]), 2)
        self.assertLess(s["song"][0][0], s["song"][1][0])
        self.assertTrue(all(style in ("EDE", "EDR") for _, style, _ in s["song"]))


class FansubStyles(unittest.TestCase):
    """Fansubbed anime series and films, and a film with several English
    audio tracks."""

    def clean(self, events, res="PlayResX: 640\nPlayResY: 480\n"):
        text = ass(events).replace("ScriptType: v4.00+\n", "ScriptType: v4.00+\n" + res)
        return I.clean(I.parse_ass(text))

    def test_lifted_overlap_dialogue_kept(self):
        # An anime series: a second speaker lifted over the first, \a6\pos in the
        # bottom band, mostly-unpositioned dialogue style.
        evs = dialogue(100, 60, 1300, style="def2") + [
            ("def2", 520, 522, "{\\a6\\pos(331,425)}We can't afford to be careless."),
            ("def2", 523, 525, "{\\c&HFFFF80&}Signal from the north tower, answering now."),   # coloured, still dialogue
            ("def2", 3, 5, "{\\i1\\fs7\\bord0.7\\pos(613,13)}subs@example"),            # corner credit
            ("def2", 600, 602, "{\\pos(40,60)}OLD MILL"),                             # top-left sign
        ]
        lines, dropped = self.clean(evs)
        texts = {l[2] for l in lines}
        self.assertIn("We can't afford to be careless.", texts)
        self.assertIn("Signal from the north tower, answering now.", texts)
        self.assertEqual(dropped["sign"], 2)

    def test_sign_named_style_dropped_even_when_spread(self):
        # Fansubs: "Signs" with hundreds of events
        # over the whole episode, every one positioned.
        signs = [("Signs", 60 + i * 20, 62 + i * 20, "{\\pos(960,200)}Northern Harbour Authority") for i in range(60)]
        lines, dropped = self.clean(dialogue(100, 60, 1300) + signs)
        self.assertEqual(len(lines), 100)
        self.assertEqual(dropped["sign"], 60)

    def test_caption_and_credit_styles(self):
        evs = dialogue(100, 60, 1300, style="def2") + [
            ("shiptitle", 169, 172, "{\\fscx67.5\\fscy67.5\\pos(310,468)}das Leuchtfeuer Nord"),
            ("showtitle", 12, 15, "{\\a6\\pos(339,366)}HARBOR LIGHTS"),
            ("def2", 1390, 1393, "Vocals: Mira Tanabe"),
            ("def2", 1394, 1397, "Captain:\\NNavigator:\\NKeeper:"),
            ("def2", 1398, 1400, "Ending Theme"),
        ]
        lines, dropped = self.clean(evs)
        self.assertEqual(len(lines), 100)
        self.assertEqual(dropped["sign"], 5)

    def test_typesetting_in_a_side_style_is_a_sign(self):
        evs = dialogue(100, 60, 1300) + [
            ("Default", 300, 302, "{\\pos(771,1028)}I..."),                           # nudged speaker
            ("BG", 400, 402, "{\\i1\\fscx89\\fscy102}Shut the harbour gates at once!"),   # squeezed to fit
            ("BG", 500, 502, "{\\fnDay Roman\\fscx52\\fscy52}The studio ran out of time!"),
        ]
        lines, dropped = self.clean(evs, res="PlayResX: 1920\nPlayResY: 1080\n")
        texts = {l[2] for l in lines}
        self.assertTrue({"I...", "Shut the harbour gates at once!"} <= texts)
        self.assertEqual(dropped["sign"], 1)

    def test_subtitle_style_names_stay_dialogue(self):
        self.assertIsNone(I.style_kind("Subtitles"))
        self.assertEqual(I.style_kind("showtitle"), "sign")

    def test_original_beside_dubs(self):
        # A film with four English audio tracks, a Spanish and a French dub.
        t = I.analyse_track({"id": 8, "lang": "eng", "title": "English-SRT"}, ass(dialogue(300, 60, 1300)))
        p = I.choose([t], "eng", ["eng", "eng", "eng", "spa", "fre", "eng"], 1440)
        self.assertEqual(p["index"][0].script, "original")
        t = I.analyse_track({"id": 4, "lang": "jpn", "title": "j"}, ass(dialogue(300, 60, 1300)))
        self.assertEqual(I.choose([t], "eng", ["eng", "jpn"], 1440)["index"][0].script, "translation")


OTHER_SCRIPT = [
    "Keep an eye on the boats for me.", "I will keep the lamp lit.", "Down by the pier, about forty steps out.",
    "The odds aren't with us.", "The generator still runs, we have an hour.", "The whole bay looks rusty tonight.",
    "Every one of them lied to us!", "Tonight is the night.", "Agnes, is that you up there?",
    "I wish the town cared about us that much.",
]


class DubScript(unittest.TestCase):
    def test_second_script_beside_a_dub_is_the_dub(self):
        # An anime film: two different English scripts, Japanese and
        # English audio; the one not titled as the subtitles is the dub's.
        sub = I.analyse_track({"id": 10, "lang": "eng", "title": "Full Subtitles Signs [Grp]"},
                              ass(dialogue(300, 60, 1300)))
        dub = I.analyse_track({"id": 11, "lang": "eng", "title": "Signs [Grp]"},
                              ass(dialogue(300, 60, 1300, lines=OTHER_SCRIPT)))
        p = I.choose([sub, dub], "eng", ["jpn", "eng", "eng", "spa"], 5220)
        self.assertEqual({t.id: t.script for t in p["index"]}, {"10": "translation", "11": "dub"})
        self.assertEqual(I.choose([sub, dub], "eng", ["jpn", "eng"], 5220, viewing_audio="eng")["dialogue"].id, "11")
        self.assertEqual(I.choose([sub, dub], "eng", ["jpn", "eng"], 5220, viewing_audio="jpn")["dialogue"].id, "10")

    def two_scripts(self, titles=("Full Subtitles [Grp]", "Tidewater Dub Signs [Grp]")):
        return [I.analyse_track({"id": 10, "lang": "eng", "title": titles[0]}, ass(dialogue(300, 60, 1300))),
                I.analyse_track({"id": 11, "lang": "eng", "title": titles[1]}, ass(dialogue(300, 60, 1300, lines=OTHER_SCRIPT)))]

    def test_dub_named_and_paired_from_audio(self):
        audio = [{"pos": 0, "lang": "jpn", "title": "Japanese (Remaster Surround)"},
                 {"pos": 1, "lang": "eng", "title": "English (Tidewater Studios Dub)"},
                 {"pos": 2, "lang": "eng", "title": "English (Netflix Dub)"}]
        p = I.choose(self.two_scripts(), "eng", ["jpn", "eng", "eng"], 5220, audio_tracks=audio)
        dub = next(t for t in p["index"] if t.script == "dub")
        self.assertEqual((dub.id, dub.name, dub.audio), ("11", "Tidewater Studios dub", 1))   # "Tidewater" in both titles
        one = [{"pos": 0, "lang": "jpn", "title": ""}, {"pos": 1, "lang": "eng", "title": "Netflix Dub"},
               {"pos": 2, "lang": "eng", "title": "Commentary"}]
        p = I.choose(self.two_scripts(("Full", "Signs")), "eng", ["jpn", "eng", "eng"], 5220, audio_tracks=one)
        dub = next(t for t in p["index"] if t.script == "dub")
        self.assertEqual((dub.name, dub.audio), ("Netflix dub", 1))     # one dub script, one dub (commentary aside)

    def test_dub_audio_first_is_not_the_original(self):
        # An anime film: "Harbor Sound! Dub" first and two English dubs outnumber the Japanese.
        t = I.analyse_track({"id": 90, "lang": "eng", "title": ""}, ass(dialogue(300, 60, 1300)))
        audio = [{"pos": 0, "lang": "eng", "title": "Harbor Sound! Dub"}, {"pos": 1, "lang": "jpn", "title": ""},
                 {"pos": 2, "lang": "eng", "title": "Kestrel Dub"}]
        p = I.choose([t], "eng", ["eng", "jpn", "eng"], 3600, audio_tracks=audio)
        self.assertNotEqual(p["index"][0].script, "original")
        self.assertEqual(I.choose([t], "eng", ["eng", "jpn", "eng"], 3600)["index"][0].script, "original")   # untitled audio: nothing says dub

    def test_labels_set_by_hand(self):
        tracks = self.two_scripts(("", ""))
        p = I.choose(tracks, "eng", ["jpn", "eng"], 5220,
                     labels={"10": {"script": "translation", "name": "Netflix subtitles", "audio": None},
                             "11": {"script": "dub", "name": "", "audio": 1}})
        by = {t.id: (t.script, t.name, t.audio, t.labelled) for t in p["index"]}
        self.assertEqual(by, {"10": ("translation", "Netflix subtitles", None, True), "11": ("dub", "", 1, True)})
        p = I.choose(self.two_scripts(("", "")), "eng", ["jpn", "eng"], 5220, labels={"11": {"script": "signs"}})
        self.assertEqual([t.id for t in p["index"]], ["10"])
        p = I.choose(self.two_scripts(("", "")), "eng", ["jpn", "eng"], 5220, labels={"11": {"script": "commentary"}})
        self.assertEqual(next(t for t in p["index"] if t.id == "11").script, "commentary")

    def test_dub_name(self):
        for title, want in [("English (Netflix Dub)", "Netflix dub"), ("Kestrel English dub (2001)", "Kestrel dub (2001)"),
                            ("Harbor Sound! Dub", "Harbor Sound! dub"), ("English", ""), ("English Dub", ""), ("Stereo", "")]:
            self.assertEqual(I.dub_name(title), want, title)


COMMENTARY = [
    "This was the first day of shooting in the caves.", "We built the whole set in the car park.",
    "Marta wanted the camera much lower here.", "The bridge was a miniature, about this big.",
    "Everyone thought the scene would be cut.", "I remember it was freezing that week.",
    "That's a stunt double, not Felix.", "We did eleven takes of this one.",
    "The costume department hated that cloak.", "And this is where the CGI starts.",
    "You can see the crew reflected in the water.", "The director of photography lit it with one lamp.",
    "It rained every day we were there.", "This wasn't in the script at all.",
]


_WORDS = ("the we it was a and so then this that here there look see just really very much our day night week "
          "back again first last good great hard long cold wet rain light dark water hill road cave river tree horse "
          "remember think thought know knew want wanted said told asked tried made built found went came took").split()
_TALK = ("scene", "shot", "camera", "director", "crew", "stunt", "costume", "script", "cgi", "miniature")


def chatter(seed, n=60):
    """n made-up commentary sentences of their own (two commentaries never share a script)."""
    import random
    r = random.Random(seed)
    return [" ".join([r.choice(_WORDS) for _ in range(5)] + [r.choice(_TALK)] + [r.choice(_WORDS) for _ in range(3)]).capitalize() + "."
            for _ in range(n)]


def spread(n, start, end, lines, jitter=0.0, seed=1):
    """n lines over [start, end] s, unevenly (a commentary talks at its own pace)."""
    import random
    r = random.Random(seed)
    times = sorted(r.uniform(start, end) for _ in range(n))
    return [("Default", t, t + 2.2, f"{lines[i % len(lines)]} ({i})") for i, t in enumerate(times)]


class Voices(unittest.TestCase):
    """Whose voices each text is for, the pill's left side."""

    def test_voices_lang(self):
        two_dubs = [{"lang": "eng", "title": "Harbor Sound! Dub"}, {"lang": "jpn", "title": ""}, {"lang": "eng", "title": "Kestrel Dub"}]
        self.assertEqual(I.voices_lang(two_dubs), "jpn")
        many_dubs = [{"lang": l, "title": ""} for l in ("jpn", "eng", "eng", "spa", "spa", "fre", "ger", "ita", "por")]
        self.assertEqual(I.voices_lang(many_dubs), "jpn")                       # first, not most numerous
        self.assertEqual(I.voices_lang([{"lang": "eng", "title": "Commentary"}, {"lang": "eng", "title": "Audio Description"},
                                        {"lang": "fre", "title": ""}]), "fre")
        self.assertEqual(I.voices_lang(None, ["jpn", "eng"]), "jpn")
        self.assertIsNone(I.voices_lang([{"lang": "und", "title": ""}]))

    def test_translation_points_at_the_voices(self):
        audio = [{"pos": 0, "lang": "eng", "title": "Harbor Sound! Dub"}, {"pos": 1, "lang": "jpn", "title": ""},
                 {"pos": 2, "lang": "eng", "title": "Kestrel Dub"}]
        t = I.analyse_track({"id": 90, "lang": "eng", "title": "Full Subtitles"}, ass(dialogue(300, 60, 1300)))
        p = I.choose([t], "eng", ["eng", "jpn", "eng"], 3600, audio_tracks=audio)
        self.assertEqual((p["index"][0].script, p["index"][0].voices), ("translation", "jpn"))

    def test_film_own_text(self):
        # Plain lines (no "(n)" cues: the fixture's own read as hearing-impaired, a dub's script).
        plain = [("Default", 60 + i * 4, 62 + i * 4, f"{ENGLISH[i % len(ENGLISH)]} Number {i}.") for i in range(300)]
        t = I.analyse_track({"id": 8, "lang": "eng", "title": ""}, ass(plain))
        self.assertFalse(t.hi)
        audio = [{"pos": 0, "lang": "eng", "title": ""}, {"pos": 1, "lang": "fre", "title": "French Dub"}]
        p = I.choose([t], "eng", ["eng", "fre"], 1440, audio_tracks=audio)
        self.assertEqual(p["index"][0].voices, "eng")
        audio[1]["title"] = ""                                           # nothing titled: can't tell
        self.assertEqual(I.choose([t], "eng", ["eng", "fre"], 1440, audio_tracks=audio)["index"][0].voices, "")

    def test_never_a_guess(self):
        # English first and untitled (no dub said), English text read as a
        # translation: its voices can't be told, "ENG text".
        t = I.analyse_track({"id": 8, "lang": "eng", "title": "Full Subtitles"}, ass(dialogue(300, 60, 1300)))
        p = I.choose([t], "eng", ["eng", "jpn"], 1440, audio_tracks=[{"pos": 0, "lang": "eng", "title": ""},
                                                                    {"pos": 1, "lang": "jpn", "title": ""}])
        self.assertEqual((p["index"][0].script, p["index"][0].voices), ("translation", ""))

    def test_untagged_audio_is_not_a_guess(self):
        t = I.analyse_track({"id": 8, "lang": "eng", "title": ""}, ass(dialogue(300, 60, 1300)))
        p = I.choose([t], "eng", [], 1440, audio_tracks=[{"pos": 0, "lang": "und", "title": ""}])
        self.assertEqual(p["index"][0].voices, "")

    def test_dub_script_has_no_voices_language(self):
        p = I.choose(DubScript().two_scripts(), "eng", ["jpn", "eng", "eng"], 5220,
                     audio_tracks=[{"pos": 0, "lang": "jpn", "title": ""}, {"pos": 1, "lang": "eng", "title": "Tidewater Dub"},
                                   {"pos": 2, "lang": "eng", "title": "Netflix Dub"}])
        self.assertEqual({t.id: (t.script, t.voices) for t in p["index"]}, {"10": ("translation", "jpn"), "11": ("dub", "")})

    def test_duplicate_follows_its_track(self):
        full = I.analyse_track({"id": 3, "lang": "eng", "title": "Full"}, ass(dialogue(300, 60, 1300)))
        sdh = I.analyse_track({"id": 4, "lang": "eng", "title": "SDH"}, ass(dialogue(300, 60, 1300)))
        p = I.choose([full, sdh], "eng", ["jpn"], 1440)
        dup = next(t for t in p["tracks"] if t not in p["index"])
        self.assertEqual((dup.same_as, dup.voices), (p["index"][0].id, "jpn"))

    def test_labelled_translation_takes_its_audio_language(self):
        audio = [{"pos": 0, "lang": "jpn", "title": ""}, {"pos": 1, "lang": "spa", "title": ""}]
        t = I.analyse_track({"id": 8, "lang": "eng", "title": ""}, ass(dialogue(300, 60, 1300)))
        p = I.choose([t], "eng", ["jpn", "spa"], 1440, audio_tracks=audio,
                     labels={"8": {"script": "translation", "name": None, "audio": 1}})
        self.assertEqual((p["index"][0].voices, p["index"][0].label_audio, p["index"][0].audio), ("spa", 1, None))

    def test_labelled_no_text(self):
        t = I.analyse_track({"id": 8, "lang": "eng", "title": ""}, ass(dialogue(300, 60, 1300)))
        p = I.choose([t], "eng", ["eng"], 1440, labels={"8": {"script": "empty"}})
        self.assertEqual((p["index"], t.role), ([], "empty"))


class InsideBeforeSidecar(unittest.TestCase):
    """Of near-duplicates, the track inside the file is indexed before a
    sidecar, even an inside SDH beside a plain .srt: timing for this
    release counts more (a downloaded .srt may be timed for another)."""

    def test_inside_sdh_beats_plain_sidecar(self):
        plain = [("Default", 60 + i * 4, 62 + i * 4, f"{ENGLISH[i % len(ENGLISH)]} Number {i}.") for i in range(300)]
        sdh = I.analyse_track({"id": 3, "lang": "eng", "title": "SDH"},
                              ass([(s, a, b, f"[DOOR CREAKS] {t}" if i % 3 == 0 else t) for i, (s, a, b, t) in enumerate(plain)]))
        side = I.analyse_track({"id": 9, "lang": "eng", "title": "", "external": True, "selected": True},
                               ass([(s, a + 7, b + 7, t) for s, a, b, t in plain]))       # 7 s late
        self.assertEqual((sdh.hi, side.hi), (True, False))
        p = I.choose([side, sdh], "eng", ["eng"], 1440, prefer_id="9")
        self.assertEqual(([t.id for t in p["index"]], side.same_as, p["dialogue"].id), (["3"], "3", "3"))

    def test_late_sidecar_flagged_out_of_sync(self):
        # An .srt with the right lines at the wrong times must not read
        # "Matches audio". Irregular gaps, as real dialogue has.
        import random
        rnd, t, plain = random.Random(3), 60.0, []
        for i in range(400):
            d = rnd.choice([1.2, 1.8, 2.5, 3, 4, 6, 9])
            plain.append(("Default", t, t + min(d - .2, 3), f"{ENGLISH[i % len(ENGLISH)]} Number {i}."))
            t += d
        inside = lambda: I.analyse_track({"id": 3, "lang": "eng", "title": "", "codec": "pgs"}, ass(plain))
        side = lambda sh: I.analyse_track({"id": 9, "lang": "eng", "title": "", "external": True, "selected": True},
                                          ass([(s, a + sh, b + sh, x) for s, a, b, x in plain]))
        for shift, want in ((0, False), (0.2, False), (2, True), (-12, True)):
            ins, sd = inside(), side(shift)
            p = I.choose([sd, ins], "eng", ["eng"], 1500, prefer_id="9")
            self.assertEqual((sd.same_as, sd.out_of_sync, ins.out_of_sync), ("3", want, False), shift)
            self.assertEqual(p["dialogue"].id, "3")
        # A drift (another frame rate): flagged too, which kind isn't told.
        sd, ins = I.analyse_track({"id": 9, "lang": "eng", "title": "", "external": True},
                                  ass([(s, a * 1.001, b * 1.001, x) for s, a, b, x in plain])), inside()
        I.choose([sd, ins], "eng", ["eng"], 1500)
        self.assertTrue(sd.out_of_sync)

    def test_dense_split_lines_in_sync(self):
        # Fast dialogue with every other line split in two by the sidecar
        # would dilute a chance-scaled score to a false flag.
        import random
        rnd, t, plain = random.Random(2), 60.0, []
        for i in range(1200):
            d = rnd.choice([.9, 1.2, 1.5, 2, 2.5, 3])
            plain.append(("Default", t, t + min(d - .15, 3), f"{ENGLISH[i % len(ENGLISH)]} Number {i}."))
            t += d
        def split(L, sh=0):
            out = []
            for k, (s, a, b, x) in enumerate(L):
                a, b = a + sh, b + sh
                out += [(s, a, (a + b) / 2, x + " one"), (s, (a + b) / 2, b, "and two")] if k % 2 == 0 else [(s, a, b, x)]
            return out
        for sh, want in ((0, False), (-0.5, False), (0.7, True), (5, True)):
            ins = I.analyse_track({"id": 3, "lang": "eng", "title": ""}, ass(plain))
            sd = I.analyse_track({"id": 9, "lang": "eng", "title": "", "external": True}, ass(split(plain, sh)))
            self.assertEqual(I.out_of_sync(sd, ins), want, sh)

    def test_out_of_sync_needs_an_inside_track(self):
        # Two sidecars (or two inside tracks): no telling which is right.
        a = I.analyse_track({"id": 8, "lang": "eng", "title": "", "external": True}, ass(dialogue(300, 60, 1300)))
        b = I.analyse_track({"id": 9, "lang": "eng", "title": "", "external": True},
                            ass([(s, x + 7, y + 7, t) for s, x, y, t in dialogue(300, 60, 1300)]))
        I.choose([a, b], "eng", ["eng"], 1440)
        self.assertFalse(a.out_of_sync or b.out_of_sync)

    def test_two_sidecars_stay_as_watched(self):
        a = I.analyse_track({"id": 8, "lang": "eng", "title": "", "external": True}, ass(dialogue(300, 60, 1300)))
        b = I.analyse_track({"id": 9, "lang": "eng", "title": "", "external": True}, ass(dialogue(300, 60, 1300)))
        p = I.choose([a, b], "eng", ["eng"], 1440, prefer_id="9")
        self.assertEqual(p["dialogue"].id, "9")


class Commentary(unittest.TestCase):
    """An extended-cut film: five untitled English PGS tracks, the film's
    (1,811 lines) and four commentaries (~3,000 each)."""

    def epic(self):
        film = I.analyse_track(meta("616681", "eng", codec="pgs"), ass(dialogue(600, 60, 3600)))
        comms = [I.analyse_track(meta(str(616682 + k), "eng", codec="pgs"),
                                 ass(spread(1000 + 40 * k, 30, 3650, chatter(k + 10, 400), seed=k))) for k in range(4)]
        return [film] + comms

    def test_untitled_commentaries_found(self):
        p = I.choose(self.epic(), "eng", ["eng"], 3700)
        self.assertEqual(p["dialogue"].id, "616681")                   # not the longest track: that one is a commentary
        self.assertEqual((p["index"][0].id, p["index"][0].script), ("616681", "original"))
        self.assertEqual(sorted((t.id, t.script) for t in p["index"][1:]), [(str(616682 + k), "commentary") for k in range(4)])
        self.assertIn("commentary:", p["tracks"][1].note)

    def test_dub_and_translation_not_commentary(self):
        # Timed to the same speech, and no filmmaking talk: two scripts, both kept.
        sub = I.analyse_track(meta("4", "eng", "Full"), ass(dialogue(300, 60, 1400)))
        dub = I.analyse_track(meta("5", "eng", "Dub"), ass(dialogue(450, 60, 1400, lines=ENGLISH_DUB)))
        p = I.choose([sub, dub], "eng", ["eng", "jpn"], 1440)
        self.assertEqual(sorted(t.script for t in p["index"]), ["dub", "translation"])

    def test_signs_heavy_lean_track_doesnt_flag_the_film(self):
        film = I.analyse_track(meta("3", "eng"), ass(dialogue(900, 60, 3600)))
        signs = I.analyse_track(meta("4", "eng"), ass(spread(320, 60, 3600, ["EXIT", "Hotel Marina", "Platform 9", "Room 214",
                                                                           "Closed", "Danger", "Office", "Station"])))
        p = I.choose([film, signs], "eng", ["eng"], 3700)
        self.assertNotIn("commentary", [t.role for t in p["tracks"]])

    def test_titled_commentary(self):
        film = I.analyse_track(meta("3", "eng"), ass(dialogue(600, 60, 3600)))
        com = I.analyse_track(meta("4", "eng", "Commentary with Director of Photography Ana Ruiz"),
                              ass(dialogue(500, 60, 3600, lines=ENGLISH_DUB)))
        p = I.choose([film, com], "eng", ["eng"], 3700)
        self.assertEqual([(t.id, t.script) for t in p["index"]], [("3", "original"), ("4", "commentary")])
        self.assertEqual(p["dialogue"].id, "3")

    def test_viewing_track_never_a_commentary(self):
        p = I.choose(self.epic(), "eng", ["eng"], 3700, prefer_id="616683")
        self.assertEqual(p["dialogue"].id, "616681")

    def test_speaker_labels(self):
        self.assertEqual(I.speakerless("ODA: We kept a plate for you, Mr. Hale.\nHALE: Bank the fire, you two!"),
                         "We kept a plate for you, Mr. Hale.\nBank the fire, you two!")
        self.assertEqual(I.speakerless("MR. HALE: Hello."), "Hello.")
        for keep in ("OK. Fine.", "Note: this one", "I said: no."):
            self.assertEqual(I.speakerless(keep), keep)


class CommentaryEdgeCases(unittest.TestCase):
    """A quiet film beside a long commentary, the same commentary twice,
    and capitals that aren't a speaker's name."""

    def test_quiet_film_next_to_a_long_commentary(self):
        film = I.analyse_track(meta("3", "eng"), ass(dialogue(400, 60, 6000)))
        com = I.analyse_track(meta("4", "eng"), ass(spread(1700, 30, 6050, COMMENTARY)))
        p = I.choose([film, com], "eng", ["eng"], 6100)
        self.assertEqual(p["dialogue"].id, "3")
        self.assertEqual([(t.id, t.script) for t in p["index"]], [("3", "original"), ("4", "commentary")])

    def test_duplicate_commentaries_kept_once(self):
        film = I.analyse_track(meta("3", "eng"), ass(dialogue(600, 60, 3600)))
        ev = spread(1000, 30, 3650, COMMENTARY)
        a = I.analyse_track(meta("4", "eng", "Commentary"), ass(ev))
        b = I.analyse_track(meta("5", "eng", "Commentary SDH"), ass(ev))
        p = I.choose([film, a, b], "eng", ["eng"], 3700)
        self.assertEqual([t.script for t in p["index"]].count("commentary"), 1)

    def test_one_off_caps_label_kept(self):
        lines = ["ODA: Hi.", "ODA: Bye.", "ODA: Wait.", "NOTE: the bridge is out.", "HALE: Run."]
        names = I.speaker_names(lines)
        self.assertEqual(names, {"ODA"})
        self.assertEqual([I.speakerless(x, names) for x in lines],
                         ["Hi.", "Bye.", "Wait.", "NOTE: the bridge is out.", "HALE: Run."])


WRITER = [
    "I'm trying to write a play about the tides.", "The second act has no plot, that's the point.",
    "Every scene needs a crisis, my editor says.", "We open on a shot of the breakwater.",
    "Plays aren't supposed to be about writers.", "I can't finish this draft, Oskar.",
    "Then cut to the lamp lighter.", "That's a camera move, not a story.",
]


class CommentaryShapes(unittest.TestCase):
    """Track shapes as found in a real library."""

    def test_shorter_commentary_beside_signs(self):
        # A 43-line signs track, two aligned scripts of 400, a 347-line commentary.
        signs = I.analyse_track(meta("70", "eng"), ass(spread(43, 60, 1400, ["Harbour Academy", "Sector 9", "Old Town"])))
        a = I.analyse_track(meta("71", "eng"), ass(dialogue(400, 60, 1400)))
        b = I.analyse_track(meta("72", "eng"), ass(dialogue(400, 60, 1400, lines=ENGLISH_DUB)))
        com = I.analyse_track(meta("73", "eng"), ass(spread(347, 50, 1420, chatter(5, 200))))
        tracks = [signs, a, b, com]
        I.assign_roles(tracks, 1440)
        lean = I.find_commentary(tracks)
        self.assertIn(lean.id, ("71", "72"))          # a real dialogue track, not the signs track
        self.assertEqual([t.id for t in tracks if t.role == "commentary"], ["73"])

    def test_talky_film_with_no_quiet_track_flags_nothing(self):
        # A film about writers: the film and its SDH both talk shop, and they line up.
        film = I.analyse_track(meta("3", "eng"), ass(dialogue(600, 60, 3600, lines=WRITER)))
        sdh = I.analyse_track(meta("4", "eng", "SDH"), ass(dialogue(800, 60, 3600, lines=["[sighs] " + x for x in WRITER])))
        p = I.choose([film, sdh], "eng", ["eng"], 3700)
        self.assertNotIn("commentary", [t.role for t in p["tracks"]])
        self.assertIsNotNone(p["dialogue"])


def talky(n, share, seed):
    """n made-up lines, `share` of them with a filmmaking word."""
    import random
    r = random.Random(seed)
    out = []
    for i in range(n):
        words = [r.choice(_WORDS) for _ in range(7)]
        if r.random() < share:
            words.insert(3, r.choice(_TALK))
        out.append(" ".join(words).capitalize() + f" {seed}-{i}.")
    return out


def timed(lines, start, end, step=None):
    """Lines on an even grid (a script timed to the speech)."""
    n = len(lines)
    st = step or (end - start) / n
    return [("Default", start + i * st, start + i * st + 2, lines[i]) for i in range(n)]


class CommentaryNearTheLine(unittest.TestCase):
    """Near the line: dialogue that talks about filmmaking, and
    commentaries that hardly do."""

    def test_film_that_talks_about_films(self):
        film = I.analyse_track(meta("12", "eng"), ass(timed(talky(1464, .038, 1), 60, 6000)))
        sdh = I.analyse_track(meta("13", "eng", "SDH"), ass(timed(talky(1464, .031, 2), 60, 6000)))
        com = I.analyse_track(meta("34", "eng"), ass(spread(1943, 30, 6050, talky(1943, .145, 3), seed=4)))
        p = I.choose([film, sdh, com], "eng", ["eng"], 6100)
        self.assertEqual([t.id for t in p["tracks"] if t.role == "commentary"], ["34"])

    def test_commentary_spoken_in_character(self):
        film = I.analyse_track(meta("09", "eng"), ass(timed(talky(464, .002, 5), 60, 1400)))
        com = I.analyse_track(meta("11", "eng"), ass(spread(549, 40, 1420, talky(549, .025, 6), seed=7)))
        p = I.choose([film, com], "eng", ["eng", "jpn"], 1440)
        self.assertEqual([(t.id, t.script) for t in p["index"]], [("09", "translation"), ("11", "commentary")])

    def test_show_business_dub_not_commentary(self):
        # A show about acting: two scripts timed to the same speech, one talkier.
        a = I.analyse_track(meta("41", "eng"), ass(timed(talky(734, .052, 8), 60, 1400)))
        b = I.analyse_track(meta("50", "eng"), ass(timed(talky(390, .131, 9), 60, 1400)))
        p = I.choose([a, b], "eng", ["eng", "jpn"], 1440)
        self.assertNotIn("commentary", [t.role for t in p["tracks"]])

    def test_commentary_not_the_reference(self):
        a = I.analyse_track(meta("95", "eng"), ass(timed(talky(430, .007, 10), 60, 1400)))
        b = I.analyse_track(meta("94", "eng"), ass(timed(talky(430, .007, 11), 60, 1400)))
        com = I.analyse_track(meta("96", "eng"), ass(spread(401, 40, 1420, talky(401, .027, 12), seed=13)))
        tracks = [a, b, com]
        I.assign_roles(tracks, 1440)
        lean = I.find_commentary(tracks)
        self.assertIn(lean.id, ("94", "95"))
        self.assertEqual([t.id for t in tracks if t.role == "commentary"], ["96"])


class CommentaryMarks(unittest.TestCase):
    """Marks set on /admin from a commentary report win over the rules."""

    def epic(self):
        return Commentary().epic()

    def test_mark_dialogue_undoes_a_flag(self):
        # A quiet commentary can become the reference, and the film is then
        # flagged. Marking the film as dialogue puts it back.
        film = I.analyse_track(meta("3", "eng"), ass(timed(talky(600, .02, 20), 60, 3600)))
        com = I.analyse_track(meta("4", "eng"), ass(spread(600, 30, 3650, talky(600, .004, 21), seed=22)))
        p = I.choose([film, com], "eng", ["eng"], 3700, roles={"3": "dialogue", "4": "commentary"})
        self.assertEqual({t.id: t.role for t in p["tracks"]}, {"3": "full", "4": "commentary"})
        self.assertEqual(p["dialogue"].id, "3")

    def test_mark_commentary_on_a_miss(self):
        sub = I.analyse_track(meta("4", "eng"), ass(dialogue(300, 60, 1400)))
        dub = I.analyse_track(meta("5", "eng"), ass(dialogue(300, 60, 1400, lines=ENGLISH_DUB)))
        p = I.choose([sub, dub], "eng", ["eng", "jpn"], 1440, roles={"5": "commentary"})
        self.assertEqual([t.id for t in p["index"]], ["4", "5"])
        self.assertEqual(p["index"][1].script, "commentary")
        self.assertEqual(p["dialogue"].id, "4")


class CommentaryReference(unittest.TestCase):
    """A quiet commentary must not take the film's place."""

    def tracks(self):
        film = I.analyse_track(meta("3", "eng"), ass(timed(talky(600, .02, 20), 60, 3600)))
        com = I.analyse_track(meta("4", "eng"), ass(spread(600, 30, 3650, talky(600, .004, 21), seed=22)))
        return film, com

    def test_film_with_its_sdh_is_the_reference(self):
        film, com = self.tracks()
        sdh = I.analyse_track(meta("5", "eng", "SDH"), ass(timed(talky(600, .02, 23), 60, 3600)))
        p = I.choose([film, com, sdh], "eng", ["eng"], 3700)
        self.assertNotEqual(p["dialogue"].id, "4")
        self.assertNotIn("3", [t.id for t in p["tracks"] if t.role == "commentary"])

    def test_marks_steer_the_reference(self):
        film, com = self.tracks()
        p = I.choose([film, com], "eng", ["eng"], 3700, roles={"4": "commentary"})
        self.assertEqual(p["dialogue"].id, "3")
        self.assertEqual({t.id: t.role for t in p["tracks"]}, {"3": "full", "4": "commentary"})
