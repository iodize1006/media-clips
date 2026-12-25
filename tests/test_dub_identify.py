"""Whisper Identify's scoring and pairing (listen.py)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import listen as D  # noqa: E402

DUB = "Bye, Grandpa. I'll be home before the lamps go on, I promise you that."
SUB = "Farewell, Grandfather. Ere the beacon is kindled I shall return, on my oath."


class Scoring(unittest.TestCase):
    def test_exact_words_score_high(self):
        heard = D.words("bye grandpa ill be home before the lamps go on i promise you that")
        self.assertGreater(D.recall(heard, D.words(DUB)), 0.9)

    def test_translation_scores_low(self):
        heard = D.words(DUB)
        self.assertLess(D.recall(heard, D.words(SUB)), 0.25)

    def test_punctuation_and_case_blind(self):
        self.assertEqual(D.words("I'll BE back—soon!"), ["ill", "be", "back", "soon"])

    def test_repeats_count_once_each(self):
        # "no no no no" heard against one "no no" in the script: one pair of three.
        self.assertAlmostEqual(D.recall(["no"] * 4, ["no", "no"]), 1 / 3)

    def test_nothing_heard(self):
        self.assertEqual(D.recall([], D.words(DUB)), 0.0)

    def test_script_words_window_with_slack(self):
        lines = [(0, 1000, "a b"), (5000, 6000, "c d"), (20000, 21000, "e f")]
        self.assertEqual(D.script_words(lines, 7000, 18500), ["c", "d", "e", "f"])
        self.assertEqual(D.script_words(lines, 8500, 17000), [])


class Windows(unittest.TestCase):
    def test_one_per_part_where_lines_are(self):
        dur = 1_200_000                                   # 20 min
        lines = [(t, t + 2000) for t in range(300_000, 340_000, 3000)]     # a busy stretch at 5:00
        lines += [(t, t + 2000) for t in range(700_000, 740_000, 3000)]
        lines += [(t, t + 2000) for t in range(1_000_000, 1_040_000, 3000)]
        w = D.pick_windows(lines, dur, 3, 40)
        self.assertEqual(len(w), 3)
        for (a, n), busy in zip(w, (300_000, 700_000, 1_000_000)):
            self.assertEqual(n, 40_000)
            self.assertLessEqual(abs(a - busy), 10_000)

    def test_skips_opening_and_ending(self):
        dur = 1_200_000
        lines = [(t, t + 2000) for t in range(0, 90_000, 3000)]              # opening song only
        lines += [(t, t + 2000) for t in range(1_120_000, 1_200_000, 3000)]  # ending only
        self.assertEqual(D.pick_windows(lines, dur, 3, 40), [])

    def test_short_file(self):
        self.assertEqual(D.pick_windows([(0, 1000)], 30_000, 3, 40), [(0, 40_000)])


class Decide(unittest.TestCase):
    def test_one_dub_pairs(self):
        self.assertEqual(D.decide({1: {10: 0.85, 11: 0.12}}), {1: ("pair", 10)})

    def test_translations_only(self):
        self.assertEqual(D.decide({1: {10: 0.15, 11: 0.2}}), {1: ("none", None)})

    def test_close_call_is_unclear(self):
        self.assertEqual(D.decide({1: {10: 0.7, 11: 0.6}}), {1: ("unclear", None)})

    def test_middling_is_a_translation(self):
        # A dubbed series scored 0.49. Every 0.45-0.65 case checked by ear was
        # a translation reworded from the dub.
        self.assertEqual(D.decide({1: {10: 0.49, 11: 0.05}}), {1: ("none", None)})

    def test_high_translation_is_none(self):
        # An anime film's translation scored 0.40.
        self.assertEqual(D.decide({1: {10: 0.40}}), {1: ("none", None)})

    def test_close_translation_is_none(self):
        # Scores of 0.55, 0.63 and 0.64 on four anime titles, checked by
        # ear: all translations close to the dub.
        for sc in (0.55, 0.63, 0.64):
            self.assertEqual(D.decide({1: {10: sc}}), {1: ("none", None)})

    def test_at_the_bar_pairs(self):
        self.assertEqual(D.decide({1: {10: 0.66}}), {1: ("pair", 10)})

    def test_two_dubs_two_scripts(self):
        m = {0: {10: 0.88, 11: 0.30}, 2: {10: 0.25, 11: 0.81}}
        self.assertEqual(D.decide(m), {0: ("pair", 10), 2: ("pair", 11)})

    def test_same_dub_on_two_tracks(self):
        # An anime film: the dub in 5.1 and 2.0, both 0.89.
        m = {0: {10: 0.89}, 1: {10: 0.88}}
        self.assertEqual(D.decide(m), {0: ("pair", 10), 1: ("pair", 10)})

    def test_same_dub_two_tracks_and_a_translation(self):
        # A TrueHD track + its compatibility track, a translation beside.
        m = {1: {20: 0.22, 21: 0.90}, 2: {20: 0.22, 21: 0.90}}
        self.assertEqual(D.decide(m), {1: ("pair", 21), 2: ("pair", 21)})

    def test_same_dub_plus_a_different_track(self):
        # A film with two 5.1 tracks of the dub, and a stereo track that isn't.
        m = {0: {10: 0.69}, 1: {10: 0.68}, 2: {10: 0.12}}
        self.assertEqual(D.decide(m), {0: ("pair", 10), 1: ("pair", 10), 2: ("none", None)})

    def test_one_script_two_tracks_too_far_apart(self):
        # A film: 0.66 and 0.49 on one script: not one dub; the 0.66
        # isn't 0.20 clear of the other track, so unclear; 0.49 is under the bar.
        m = {0: {10: 0.66}, 1: {10: 0.49}}
        self.assertEqual(D.decide(m), {0: ("unclear", None), 1: ("none", None)})

    def test_second_dub_without_script(self):
        m = {0: {10: 0.86}, 2: {10: 0.20}}
        self.assertEqual(D.decide(m), {0: ("pair", 10), 2: ("none", None)})


def _script(words_per_line, start=0, gap=3000):
    return [(start + i * gap, start + i * gap + 2500, " ".join(ws)) for i, ws in enumerate(words_per_line)]


class Timing(unittest.TestCase):
    # Words from a 600-word list: like real dialogue, two scripts share few word pairs by chance.
    VOCAB = [f"w{n}" for n in range(600)]

    def lines_from(self, seed, n=1200):
        import random
        r = random.Random(seed)
        return [[r.choice(self.VOCAB) for _ in range(6)] for _ in range(n)]

    def heard_at(self, lines, start, w=40000):
        return [x for s, e, p in lines if s >= start and e <= start + w for x in p.split()]

    def score(self, st, lines):
        return sum(D.recall(h, D.script_words(lines, a, a + w)) * len(h) for a, w, h in st) / sum(len(h) for *_, h in st)

    def test_small_offset_needs_no_check(self):
        # 6 s off still scores as a match: 40 s stretches with 2 s slack.
        words = self.lines_from(7)
        st = [(a, 40000, self.heard_at(_script(words), a)) for a in (600000, 1800000, 3000000)]
        self.assertGreater(self.score(st, _script(words, start=6000)), D.PAIR_MIN)

    def test_another_cut(self):
        # The script timed for a release with a 90 s longer intro.
        words = self.lines_from(7)
        st = [(a, 40000, self.heard_at(_script(words), a)) for a in (600000, 1800000, 3000000)]
        late = _script(words, start=90000)
        base = self.score(st, late)
        sc, offs = D.best_shift(st, late)
        self.assertLess(base, D.PAIR_MIN)
        self.assertGreater(sc, 0.9)
        self.assertTrue(all(abs(o - 90000) <= 5000 for o in offs), offs)   # one step either way: the slack covers both
        self.assertIn("same words", D.timing_note(base, (sc, offs)))

    def test_pal_drift(self):
        # PAL speed-up: the script runs 4% slower, the offset grows through the film.
        words = self.lines_from(7)
        spoken = _script(words)
        slow = [(int(s * 1.04), int(e * 1.04), p) for s, e, p in spoken]
        st = [(a, 40000, self.heard_at(spoken, a)) for a in (600000, 1800000, 3000000)]
        sc, offs = D.best_shift(st, slow)
        self.assertGreater(sc, 0.8)
        self.assertEqual(offs, sorted(offs))
        self.assertGreater(offs[-1], offs[0])

    def test_different_words_stay_low(self):
        st = [(a, 40000, self.heard_at(_script(self.lines_from(7)), a)) for a in (600000, 1800000, 3000000)]
        sc, offs = D.best_shift(st, _script(self.lines_from(99)))
        self.assertLess(sc, 0.2)
        self.assertIsNone(D.timing_note(0.05, (sc, offs)))

    def test_no_note_at_zero_offset(self):
        self.assertIsNone(D.timing_note(0.3, (0.8, [0, 0, 0])))

    def test_no_note_when_already_paired(self):
        self.assertIsNone(D.timing_note(0.7, (0.95, [4000, 4000, 4000])))


class Verdict(unittest.TestCase):
    def test_agrees(self):
        self.assertEqual(D.verdict({0: ("pair", 10)}, {0: 10}), "AGREES")

    def test_new(self):
        self.assertEqual(D.verdict({0: ("pair", 10)}, {}), "NEW")

    def test_changes_moved(self):
        self.assertEqual(D.verdict({0: ("pair", 11)}, {0: 10}), "CHANGES")

    def test_changes_dropped(self):
        self.assertEqual(D.verdict({0: ("none", None)}, {0: 10}), "CHANGES")

    def test_no_match(self):
        self.assertEqual(D.verdict({0: ("none", None)}, {}), "NO MATCH")

    def test_unclear_wins(self):
        self.assertEqual(D.verdict({0: ("pair", 10), 2: ("unclear", None)}, {0: 10}), "UNCLEAR")


if __name__ == "__main__":
    unittest.main()
