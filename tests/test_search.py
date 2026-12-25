"""Tests for search.py. Run: python3 tools/run_tests.py test_search

A small index shaped like the search mock-up's made-up library."""
import os
import tempfile
import unittest

import index_db as IX
import search as SR

LIB = [
    # rating_key, kind, show_key, season, episode, title, lines (seconds, text)
    ("hl101", "episode", "hl", 1, 1, "Pilot", [
        (62, "Nobody's lived at the lighthouse since the storm."), (65, "Then who keeps lighting it?"),
        (412, "My grandfather was the last keeper."), (416, "He wrote everything in that log. Every ship, every tide."),
        (2510, "Meet me at the lighthouse at low tide.")]),
    ("hl306", "episode", "hl", 3, 6, "Low Tide", [
        (870, "The tide tables are wrong. All of them."), (875, "Since the lighthouse came back on."),
        (2290, "The keeper's log stops on the night of the storm."), (2294, "Or someone tore the last pages out.")]),
    ("hl309", "episode", "hl", 3, 9, "The Keeper", [
        (1500, "Every tide in the log matches a ship that sank."), (1504, "Then the log isn't a record. It's a list.")]),
    ("sv103", "episode", "sv", 1, 3, "Relay", [
        (410, "Every radio in town picked up the same voice."),
        (416, "The old lighthouse on the coast road. Three hundred miles from here.")]),
    ("lq", "movie", None, None, None, "The Long Quiet", [
        (3405, "She used to say the lighthouse was the only honest thing in town."),
        (5120, "Wait for the tide. Everything comes back on the tide.")]),
]


class Search(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.con = IX.open_index(os.path.join(self.dir.name, "idx.db"))
        for rk, kind, show, s, e, title, lines in LIB:
            mid = self.con.execute(
                "INSERT INTO media (rating_key, kind, show_key, season_index, episode_index, title, path,"
                " mtime_ns, stream_id, language, source, indexed_at, script, ingest_version)"
                " VALUES (?,?,?,?,?,?,?,1,'3','eng','text',0,'translation',1)",
                (rk, kind, show, s, e, title, f"/m/{rk}.mkv")).lastrowid
            IX.insert_lines(self.con, mid, [(t * 1000, t * 1000 + 2500, SR.straight(x)) for t, x in lines])

    def tearDown(self):
        self.con.close()
        self.dir.cleanup()

    def texts(self, hits):
        return [h["text"] for h in hits]

    def test_commentary_left_out_unless_asked(self):
        mid = self.con.execute(
            "INSERT INTO media (rating_key, kind, title, path, mtime_ns, stream_id, language, source, indexed_at, script,"
            " ingest_version) VALUES ('lq', 'movie', 'The Long Quiet', '/m/lq.mkv', 1, '9', 'eng', 'ocr', 0, 'commentary', 6)").lastrowid
        IX.insert_lines(self.con, mid, [(1000, 3000, "We shot the lighthouse scene in one night.")])
        self.assertNotIn("We shot the lighthouse scene in one night.", self.texts(SR.find(self.con, "lighthouse")))
        hits = SR.find(self.con, "lighthouse", commentary=True)
        self.assertIn("We shot the lighthouse scene in one night.", self.texts(hits))
        self.assertEqual(next(h for h in hits if h["text"].startswith("We shot"))["script"], "commentary")

    def test_one_word_and_prefix_while_typing(self):
        full = SR.find(self.con, "lighthouse")
        self.assertEqual(len(full), 5)
        self.assertEqual(len(SR.find(self.con, "lightho")), 5)
        self.assertTrue(all(h["tier"] == 0 for h in full))    # one word: its own phrase

    def test_short_last_word_is_whole_library_wide(self):
        """Library-wide, a last word of one or two letters is a whole word,
        not the start of any word; inside one show it's still a prefix.
        Three letters or more: a prefix everywhere."""
        self.assertEqual(SR.find(self.con, "the lo"), [])                  # not "the lo(g)" / "the lo(ng)"
        self.assertTrue(SR.find(self.con, "the lo", show_key="hl"))       # one show: still a prefix
        self.assertTrue(SR.find(self.con, "the log"))
        self.assertTrue(SR.find(self.con, "in that lo", show_key="hl"))
        self.assertTrue(SR.find(self.con, "the keeper's lo", show_key="hl"))
        self.assertTrue(SR.find(self.con, "every tid"))                    # three letters: a prefix

    def test_ampersand_is_and_in_titles(self):
        """A title with "&" is found when "and" is typed."""
        self.assertEqual(SR.title_norm("Salt, Pepper & Ivy"), SR.title_norm("salt pepper and ivy"))
        self.assertEqual(SR.title_norm("Salt pepper, & iv"), "salt pepper and iv")
        from web import titles as TT
        e = {"_norm": [SR.title_norm("Salt, Pepper & Ivy")]}
        for typed in ("salt pepper and iv", "salt pepper & ivy", "Salt, Pepper and Ivy"):
            qn = SR.title_norm(typed)
            self.assertIsNotNone(TT._title_rank(e, qn, qn.split()), typed)
        self.assertEqual(SR.title_norm("Salt&Ivy"), "salt and ivy")

    def test_phrase_first_then_every_word(self):
        hits = SR.find(self.con, "keeper's log")
        self.assertEqual(hits[0]["text"], "The keeper's log stops on the night of the storm.")
        self.assertEqual(hits[0]["tier"], 0)
        # Every word in any order comes after: "keeper" and "log" both, not as a phrase.
        rest = [h for h in hits if h["tier"] == 2]
        self.assertEqual(rest, [])     # "keeper's" (with 's) is only in the phrase line
        hits = SR.find(self.con, "log keeper")
        self.assertIn("The keeper's log stops on the night of the storm.", self.texts(hits))
        self.assertTrue(all(h["tier"] == 2 for h in hits))

    def test_curly_quotes_match_straight(self):
        self.assertEqual(len(SR.find(self.con, "keeper’s log")), 1)

    def test_most_words_when_none_has_all(self):
        hits = SR.find(self.con, "radio town zebra")
        self.assertTrue(hits)
        self.assertTrue(all(h["tier"] == 3 for h in hits))
        # Two words: either one isn't enough ("laying on my cap" would find PLAYING and captain).
        self.assertEqual(SR.find(self.con, "radio zebra"), [])
        self.assertEqual(len(SR.find(self.con, "zebra unicorn")), 0)

    def test_a_word_too_many(self):
        # A word typed that the line doesn't have ("please").
        hits = SR.find(self.con, "please meet me at the lighthouse")
        self.assertEqual([(h["tier"], h["text"]) for h in hits][:1], [(1, "Meet me at the lighthouse at low tide.")])
        self.assertEqual(hits[0]["close"], ["meet me at the lighthouse"])
        # In the middle, and over two lines.
        self.assertEqual(SR.find(self.con, "the tide tables are all wrong")[0]["tier"], 1)
        hits = SR.find(self.con, "matches a big ship that sank then the log")
        self.assertTrue(hits and hits[0]["tier"] == 1 and hits[0].get("run"))
        # Three words: none may go.
        self.assertFalse([h for h in SR.find(self.con, "zebra low tide") if h["tier"] == 1])

    def test_most_words_reaches_a_rare_word_past_common_ones(self):
        old = SR.MOST_LINES
        SR.MOST_LINES = 2
        try:
            mid = self.con.execute(
                "INSERT INTO media (rating_key, kind, title, path, mtime_ns, stream_id, language, source, indexed_at,"
                " script, ingest_version) VALUES ('od', 'movie', 'Late', '/m/od.mkv', 1, '3', 'eng', 'text', 0, 'translation', 1)").lastrowid
            IX.insert_lines(self.con, mid, [(1000, 3000, "Beggars at every tide, and a log.")])
            hits = SR.find(self.con, "beggars tide log zebra unicorn")
            self.assertIn("Beggars at every tide, and a log.", self.texts(hits))
        finally:
            SR.MOST_LINES = old

    def test_title_by_its_subtitle_or_words_inside(self):
        T = [("a", "movie", "Iron Tide Velmoran: The End of Velmoran"), ("b", "show", "Iron Tide Velmoran"),
             ("c", "movie", "Velmoran: 5.0+2.0 Grey Watch"), ("d", "show", "The Depot"), ("e", "movie", "Depot Street")]
        keys = lambda q: [[k[0] for k in c["keys"]] for c in SR.title_candidates(q, T)]
        self.assertEqual(keys("end of velmoran open the gate now")[0], ["a"])
        self.assertEqual(keys("the end of velmoran open the gate now")[0], ["a"])
        self.assertEqual(sorted(keys("velmoran open the gate now")[0]), ["a", "b", "c"])
        self.assertEqual(sorted(keys("open the gate now velmoran")[0]), ["a", "b"])
        self.assertEqual(keys("depot the forms are late")[0], ["d"])           # a whole title: itself only
        self.assertEqual(keys("of the end open the gate now"), [])                   # no distinctive word

    def test_quotes_still_work(self):
        hits = SR.find(self.con, '"on the tide"')
        self.assertEqual(self.texts(hits), ["Wait for the tide. Everything comes back on the tide."])

    def test_short_query_is_empty_not_an_error(self):
        self.assertEqual(SR.find(self.con, "hi"), [])
        self.assertEqual(SR.find(self.con, ""), [])

    def test_scope(self):
        self.assertEqual({h["rating_key"] for h in SR.find(self.con, "lighthouse", kinds={"movie"})}, {"lq"})
        self.assertEqual({h["rating_key"] for h in SR.find(self.con, "lighthouse", show_key="hl")},
                         {"hl101", "hl306"})
        self.assertEqual({h["rating_key"] for h in SR.find(self.con, "tide", show_key="hl", season=3)},
                         {"hl306", "hl309"})
        self.assertEqual(SR.find(self.con, "lighthouse", lang="dan"), [])

    def test_grouping_and_order(self):
        items = SR.group(SR.find(self.con, "tide", show_key="hl"), order="episode")
        self.assertEqual([i["rating_key"] for i in items], ["hl101", "hl306", "hl309"])
        # Best line first ("at low tide" is more of its line than "every tide" is of a long one) ...
        self.assertEqual([h["start_ms"] for h in items[0]["hits"]], [2510000, 416000])
        # ... or time order, for stepping through one item.
        items = SR.group(SR.find(self.con, "tide", show_key="hl"), order="episode", lines="time")
        self.assertEqual([h["start_ms"] for h in items[0]["hits"]], [416000, 2510000])
        ranked = SR.group(SR.find(self.con, "keeper's log"))
        self.assertEqual(ranked[0]["rating_key"], "hl306")

    def test_marks(self):
        # Cleaned like the index (the page's highlighting ignores punctuation too).
        self.assertEqual(SR.parse("keeper's log")["marks"], ["keepers log", "keepers", "log"])
        self.assertEqual(SR.parse("lightho")["marks"], ["lightho"])
        self.assertEqual(SR.parse('"the tide" wait')["marks"], ["the tide", "wait"])


    # ----- punctuation, phrases over lines, close phrases, typos -----

    def add(self, rk, lines, kind="movie", title="Extra"):
        mid = self.con.execute(
            "INSERT INTO media (rating_key, kind, title, path, mtime_ns, stream_id, language, source, indexed_at,"
            " script, ingest_version) VALUES (?, ?, ?, ?, 1, '3', 'eng', 'text', 0, 'original', 9)",
            (rk, kind, title, f"/m/{rk}.mkv")).lastrowid
        IX.insert_lines(self.con, mid, lines)

    def test_punctuation_blind(self):
        self.add("p1", [(1000, 2000, "I don't know... what?"), (5000, 6000, "Kite-Boy, Kite-Boy!")])
        for q in ("dont know", "don't know", "don’t know", "know what", "know... what?"):
            self.assertEqual(self.texts(SR.find(self.con, q))[:1], ["I don't know... what?"], q)
            self.assertEqual(SR.find(self.con, q)[0]["tier"], 0, q)
        self.assertEqual(self.texts(SR.find(self.con, "kite boy kite"))[:1], ["Kite-Boy, Kite-Boy!"])
        self.assertEqual(SR.plain("Don’t—STOP!  it's “fine”"), "dont stop its fine")

    def test_phrase_over_lines(self):
        self.add("r1", [(1000, 2000, "Yes, yes,"), (2300, 3500, "yes, yes!"), (9000, 9500, "Yes."),
                        (20000, 21000, "yes yes")])
        hits = SR.find(self.con, "yes yes yes yes")
        self.assertEqual(self.texts(hits)[:2], ["Yes, yes,", "yes, yes!"])
        self.assertTrue(all(h["tier"] == 0 for h in hits[:2]))
        self.assertEqual(hits[0]["run"], (1000, 3500))
        # Too far apart in time: not one phrase ("yes." then "yes yes" 10 s later).
        self.assertNotIn("Yes.", self.texts(h for h in hits if h.get("run")))
        # Nothing across a line break when the words aren't neighbours.
        self.add("r2", [(1000, 2000, "Meet me at the"), (2100, 3000, "old mill.")])
        self.assertEqual(self.texts(SR.find(self.con, "at the old mill")), ["Meet me at the", "old mill."])
        self.assertFalse([h for h in SR.find(self.con, "at the mill") if h.get("run")])

    def test_phrase_over_lines_with_accents_and_a_line_found_alone(self):
        self.add("r3", [(1000, 2000, "Je suis au café"), (2200, 3000, "Olé, mon ami.")])
        for q in ("cafe ole", "café olé"):
            self.assertEqual(self.texts(SR.find(self.con, q))[:2], ["Je suis au café", "Olé, mon ami."], q)
        # "meet me" is also a whole-line phrase hit; it keeps its run.
        self.add("r4", [(1000, 2000, "Then meet me"), (2100, 3000, "by the old mill")])
        hits = SR.find(self.con, "meet me by the old")
        self.assertEqual([h.get("run") for h in hits[:2]], [(1000, 3000), (1000, 3000)])

    def test_phrase_of_common_words_over_lines_in_one_item(self):
        # "Yes." three times, each its own line: every piece is too common for
        # the index lookup; inside one item (or a title pill) every line is read.
        self.add("y1", [(1000, 1500, "Yes."), (1800, 2300, "Yes!"), (2500, 3000, "yes."), (9000, 9500, "Yes.")])
        hits = SR.find(self.con, "yes yes yes", rating_key="y1")
        self.assertEqual([h.get("run") for h in hits[:3]], [(1000, 3000)] * 3)
        self.assertEqual(hits[0]["tier"], 0)
        self.assertNotIn(9000, [h["start_ms"] for h in hits if h.get("run")])

    def test_whole_words_and_close_phrases(self):
        self.add("w1", [(1000, 2000, "Dude, you're lying on my cap."), (5000, 6000, "(THEME MUSIC PLAYING)"),
                        (8000, 9000, "He's gonna steal your captain!"), (12000, 13000, "Stop laying nets on the dock.")])
        # Whole words: "laying" isn't in "PLAYING", "cap" (all typed) only as the start of a word.
        self.assertEqual(self.texts(SR.find(self.con, "laying", rating_key="w1")), ["Stop laying nets on the dock."])
        self.assertNotIn("(THEME MUSIC PLAYING)", self.texts(SR.find(self.con, "laying on my cap", rating_key="w1")))
        # Misremembered: "laying" for "lying", found as a close phrase (tier 1) with the word that differs.
        near = lambda w: {"laying": ["lying", "playing", "saying"]}.get(w, [])
        hits = SR.find(self.con, "laying on my cap", rating_key="w1", near=near)
        self.assertEqual((hits[0]["text"], hits[0]["tier"], hits[0]["close"]), ("Dude, you're lying on my cap.", 1, ["lying"]))
        self.assertEqual(SR.find(self.con, "lying on my ca", rating_key="w1")[0]["tier"], 0)   # the last word while typing
        # Not when the phrase itself is there.
        self.assertFalse([h for h in SR.find(self.con, "lying on my cap", rating_key="w1", near=near) if h.get("close")])

    def test_quoted_phrase_over_lines_is_exact(self):
        self.add("q1", [(1000, 2000, "Yes, yes"), (2200, 3000, "yesterday was fine")])
        self.assertTrue([h for h in SR.find(self.con, "yes yes yes", rating_key="q1") if h.get("run")])
        self.assertFalse([h for h in SR.find(self.con, '"yes yes yes"', rating_key="q1") if h.get("run")])
        self.assertFalse([h for h in SR.find(self.con, '"yes yes yes"') if h.get("run")])     # library-wide too

    def test_best_lines_first(self):
        self.add("b1", [(1000, 2000, "That was logical, I suppose, given all the weather we had that winter."),
                        (5000, 6000, "Check the log."),
                        (9000, 10000, "The log was missing pages from the night of the storm and nobody said why.")])
        item = SR.group(SR.find(self.con, "log", rating_key="b1"))[0]
        self.assertEqual([h["start_ms"] for h in item["hits"]], [5000, 9000, 1000])

    def test_fix_words(self):
        known = {"lighthouse", "keeper", "storm"}
        has = lambda w, last=False: any(w == k or (last and k.startswith(w)) for k in known)
        suggest = lambda w: {"lighthose": "lighthouse", "keepr": "keeper"}.get(w)
        self.assertEqual(SR.fix_words("the lighthose keepr", has, suggest),
                         ("the lighthouse keeper", [("lighthose", "lighthouse"), ("keepr", "keeper")]))
        self.assertEqual(SR.fix_words("lighthouse", has, suggest), ("lighthouse", []))
        self.assertEqual(SR.fix_words('"lighthose"', has, suggest), ('"lighthose"', []))   # quotes: as typed
        self.assertEqual(SR.osa("lighthose", "lighthouse"), 1)
        self.assertEqual(SR.osa("teh", "the"), 1)                                            # a swap is one
        self.assertEqual(SR.osa("abcdef", "uvwxyz", cap=2), 3)


class TitleSplit(unittest.TestCase):
    T = [("1", "show", "Vashti"), ("2", "show", "Zuzu's Peculiar Voyage"), ("3", "movie", "Good Tide Rising"),
         ("4", "show", "Good Neighbours"), ("5", "show", "The Depot"), ("7", "movie", "Where the Herons Wait")]

    def split(self, q):
        c = SR.title_candidates(q, self.T)          # the first candidate, as the search route takes it
        if not c or len(c[0]["keys"]) != 1:
            return None
        return c[0]["keys"][0][0], c[0]["rest"], c[0]["where"]

    def test_start_end_and_short_names(self):
        self.assertEqual(self.split("vashti I keep the lamp lit"), ("1", "I keep the lamp lit", "start"))
        self.assertEqual(self.split("I keep the lamp lit vashti"), ("1", "I keep the lamp lit", "end"))
        self.assertEqual(self.split("zuzu the crooked stair"), ("2", "the crooked stair", "start"))
        self.assertEqual(self.split("depot the forms are late"), ("5", "the forms are late", "start"))
        self.assertEqual(self.split("good tide rising pass me the oars")[0], "3")

    def test_no_guess(self):
        self.assertIsNone(self.split("good pass me the oars"))          # Good Tide Rising or Good Neighbours
        self.assertIsNone(self.split("where were you"))                # an everyday word, not a title
        self.assertIsNone(self.split("vashti"))                         # nothing left to search
        self.assertIsNone(self.split("vashti me"))                      # nothing searchable left
        self.assertIsNone(self.split("keep the lamp lit"))
        self.assertIsNone(self.split("show me the way"))                # an everyday word, even as a whole title


class TitleCandidates(unittest.TestCase):
    T = [("1", "movie", "Marlo Quill and the Glass Orchard"), ("2", "movie", "Marlo Quill and the Copper Vault"),
         ("3", "movie", "Moonfathom"), ("4", "show", "Mast"), ("5", "movie", "Undertow"),
         ("6", "show", "The Depot (US)"), ("7", "show", "The Depot (UK)"), ("8", "show", "Zuzu's Peculiar Voyage")]

    def first(self, q, known=None):
        c = SR.title_candidates(q, self.T, known)
        return c and c[0]

    def test_group(self):
        c = self.first("marlo quill I keep my promises")
        self.assertEqual([k[0] for k in c["keys"]], ["1", "2"])
        self.assertEqual((c["label"], c["rest"], c["typed"]), ("Marlo Quill", "I keep my promises", "marlo quill"))
        c = self.first("depot the forms are late")
        self.assertEqual(([k[0] for k in c["keys"]], c["label"]), (["6", "7"], "The Depot"))

    def test_typos(self):
        self.assertEqual(self.first("moonfathm we follow the old road")["keys"], [("3", "movie", "Moonfathom")])
        self.assertEqual(self.first("we used to row out moonfathom")["where"], "end")
        self.assertEqual(self.first("zuzu there's sand in the teapot")["label"], "Zuzu's Peculiar Voyage")
        # A space missed or added: "quilland", "moon fathom".
        self.assertEqual(self.first("marlo quilland the copper vault open up")["keys"], [("2", "movie", "Marlo Quill and the Copper Vault")])
        self.assertEqual(self.first("moon fathom we follow the old road")["keys"], [("3", "movie", "Moonfathom")])
        self.assertTrue(self.first("moonfathm we follow the old road").get("exact") is False)
        # Spaces wrong and a typo too: "marlo qill andthe copper".
        self.assertEqual(self.first("marlo qill andthe copper vault open up")["keys"], [("2", "movie", "Marlo Quill and the Copper Vault")])
        self.assertTrue(self.first("moonfathom we follow the old road")["exact"])
        # A real word is never a typo of a title.
        self.assertFalse(SR.title_candidates("last night was fun", self.T))
        self.assertFalse(SR.title_candidates("cast of people", self.T, known=lambda w: w == "cast"))

    def test_short_or_everyday_titles(self):
        T = self.T + [("9", "movie", "At"), ("10", "movie", "Its"), ("11", "movie", "By")]
        for q in ("at home you all slept", "its name is mary", "by the stairs now"):
            self.assertFalse(SR.title_candidates(q, T), q)

    def test_family(self):
        # An exact title brings the same name with a
        # subtitle or a sequel number; a title that merely starts with it doesn't.
        T = [("20", "movie", "The Rusty Anchor"), ("21", "movie", "The Rusty Anchor: Notes From the Breakwater!"),
             ("22", "movie", "Rusty Anchor 3½: Low Water"), ("23", "movie", "Rusty Anchor 7⅓: Ebb"),
             ("24", "movie", "The Rusty Anchorman"), ("25", "show", "The Depot (US)"), ("26", "movie", "Depot Street"),
             ("27", "movie", "Grendar"), ("28", "movie", "Grendars"), ("29", "movie", "Bramble"), ("30", "movie", "Bramble II"),
             ("31", "movie", "Bramble Rising")]
        c = SR.title_candidates("rusty anchor nothing to see here", T)[0]
        self.assertEqual(([k[0] for k in c["keys"]], c["label"], c["exact"]), (["20", "21", "22", "23"], "Rusty Anchor", True))
        c = SR.title_candidates("depot street the green ledger", T)[0]
        self.assertEqual([k[0] for k in c["keys"]], ["26"])
        c = SR.title_candidates("grendar the kettle is still warm", T)[0]
        self.assertEqual([k[0] for k in c["keys"]], ["27"])
        c = SR.title_candidates("bramble hey there kid", T)[0]
        self.assertEqual(([k[0] for k in c["keys"]], c["label"]), (["29", "30"], "Bramble"))
        # No family: one title.
        self.assertEqual(SR.title_candidates("undertow but we tried", self.T)[0]["keys"], [("5", "movie", "Undertow")])

    def test_longest_first(self):
        c = SR.title_candidates("undertow but we tried", self.T)
        self.assertEqual([(x["label"], x["rest"]) for x in c], [("Undertow", "but we tried")])


if __name__ == "__main__":
    unittest.main()
