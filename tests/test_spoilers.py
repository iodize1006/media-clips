"""Tests for spoilers.py. Run: python3 tools/run_tests.py test_spoilers"""
import math
import unittest

import spoilers as SP

UNSEEN = SP.Watch()
PART = SP.Watch(offset=600, duration=1500)
DONE = SP.Watch(watched=True, duration=1500)


class Rules(unittest.TestCase):
    def test_watched_sees_everything(self):
        for rule in SP.RULES:
            self.assertEqual(SP.seen_until(DONE, rule), math.inf)

    def test_unseen_sees_nothing(self):
        for rule in SP.RULES:
            self.assertEqual(SP.seen_until(UNSEEN, rule), 0)

    def test_stop_rule_up_to_the_stop(self):
        self.assertEqual(SP.seen_until(PART, "stop"), 600)
        self.assertEqual(SP.seen_until(PART, "finished"), 0)

    def test_furthest_rule(self):
        self.assertEqual(SP.seen_until(UNSEEN, "furthest", reached=True), math.inf)
        self.assertEqual(SP.seen_until(PART, "furthest", reached=False), 600)


class Episodes(unittest.TestCase):
    row = {"rating_key": "1", "label": "S01E005 · The Big Reveal", "thumb": "/api/poster/1?w=192&wide=1"}

    def test_unstarted_is_masked(self):
        out = SP.redact_episode(self.row, UNSEEN, SP.Prefs.from_query("thumbs,titles"))
        self.assertTrue(out["hidden"])
        self.assertEqual(out["label"], f"S01E005 · {SP.MASK}")
        self.assertNotIn("Reveal", str(out))
        self.assertTrue(out["thumb_blur"])

    def test_started_is_shown(self):
        out = SP.redact_episode(self.row, PART, SP.Prefs.from_query("thumbs,titles"))
        self.assertFalse(out["hidden"])
        self.assertEqual(out["label"], self.row["label"])
        self.assertFalse(out["thumb_blur"])

    def test_toggles_off(self):
        out = SP.redact_episode(self.row, UNSEEN, SP.Prefs.from_query(""))
        self.assertFalse(out["hidden"])
        self.assertEqual(out["label"], self.row["label"])

    def test_missing_param_hides_everything(self):
        self.assertEqual(SP.Prefs.from_query(None).hide, frozenset(SP.TOGGLES))

    def test_unknown_rule_falls_back(self):
        self.assertEqual(SP.Prefs.from_query("", "bogus").rule, SP.DEFAULT_RULE)

    def test_furthest_reached_unmasks_skipped(self):
        furthest = SP.furthest_reached([(1, 3, UNSEEN), (1, 5, PART), (1, 6, UNSEEN)])
        self.assertEqual(furthest, (1, 5))
        self.assertTrue(SP.is_reached(1, 3, furthest))
        self.assertFalse(SP.is_reached(1, 6, furthest))
        prefs = SP.Prefs(rule="furthest")
        self.assertFalse(SP.redact_episode(self.row, UNSEEN, prefs, reached=True)["hidden"])
        self.assertTrue(SP.redact_episode(self.row, UNSEEN, SP.Prefs(), reached=True)["hidden"])

    def test_from_plex(self):
        w = SP.from_plex({"viewOffset": "754000", "duration": 1500000})
        self.assertEqual((w.watched, w.offset, w.duration), (False, 754, 1500))


if __name__ == "__main__":
    unittest.main()


class SpecialsAndSearch(unittest.TestCase):
    """Specials beside the regular seasons, and the furthest rule in search."""

    def test_specials_not_reached_by_regular_seasons(self):
        self.assertFalse(SP.is_reached(0, 1, (1, 1)))
        self.assertFalse(SP.is_reached(0, 9, (5, 3)))
        self.assertTrue(SP.is_reached(0, 1, (0, 4)))     # a later special started
        self.assertTrue(SP.is_reached(1, 2, (1, 5)))

    def test_search_uses_the_furthest_rule(self):
        import app as A
        from unittest import mock
        eps = [{"type": "episode", "ratingKey": str(k), "grandparentRatingKey": "9", "parentIndex": s, "index": e}
               for k, s, e in ((1, 3, 6), (2, 3, 9), (3, 0, 1), (4, 3, 10))]
        state = {"1": UNSEEN, "2": PART, "3": UNSEEN, "4": UNSEEN}
        prefs = SP.Prefs(rule="furthest")
        with mock.patch.object(A.PX, "_show_leaves", lambda k: eps), \
                mock.patch.object(A.LB, "_watch", lambda acct, m: state[str(m["ratingKey"])]):
            self.assertTrue(A.LB._reached("1", eps[0], prefs))                     # skipped S3E6: before S3E9
            self.assertEqual(A.LB._seen_s("1", eps[0], prefs), math.inf)
            self.assertFalse(A.LB._reached("1", eps[2], prefs))                    # the special
            self.assertFalse(A.LB._reached("1", eps[3], prefs))                    # after the furthest
            self.assertFalse(A.LB._reached("1", eps[0], SP.Prefs(rule="stop")))
            # A started episode before the furthest counts too; a later special started reaches a special.
            A.LB._furthest_memo.clear()
            state.update({"1": PART, "4": PART, "5": PART})
            eps.append({"type": "episode", "ratingKey": "5", "grandparentRatingKey": "9", "parentIndex": 0, "index": 4})
            self.assertTrue(A.LB._reached("1", eps[0], prefs))
            self.assertTrue(A.LB._reached("1", eps[2], prefs))
        A.LB._furthest_memo.clear()

    def test_furthest_read_once_per_show(self):
        import app as A
        from unittest import mock
        eps = [{"type": "episode", "ratingKey": str(k), "grandparentRatingKey": "8", "parentIndex": 1, "index": k}
               for k in range(1, 201)]
        calls = []
        A.LB._furthest_memo.clear()
        with mock.patch.object(A.PX, "_show_leaves", lambda k: eps), \
                mock.patch.object(A.LB, "_watch", lambda acct, m: calls.append(1) or UNSEEN):
            for m in eps[:50]:
                A.LB._reached("1", m, SP.Prefs(rule="furthest"))
        self.assertEqual(len(calls), 200)        # one pass over the show, not one per result
        A.LB._furthest_memo.clear()
