"""A word in very many lines is read unranked library-wide (bm25 scores
every match: "th" took 5.8 s on a 12.7M-line index), and library-wide
dialogue waits for 3 characters.
Run: python3 tools/run_tests.py test_search_cap"""
import os
import sys
import tempfile
import unittest

import index_db as IX
import search as SR

sys.path.insert(0, os.path.dirname(__file__))
from test_search_api import HAVE_HTTPX, setup_app  # noqa: E402


class Cap(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.con = IX.open_index(os.path.join(cls.tmp.name, "i.db"))
        for f in range(4):
            mid = cls.con.execute("INSERT INTO media (rating_key, kind, show_key, path, mtime_ns, stream_id, language,"
                                  " source, indexed_at) VALUES (?, 'episode', '9', ?, 1, '1', 'eng', 'text', 0)",
                                  (str(f), f"/m/{f}.mkv")).lastrowid
            # "the" everywhere; "the the the" a few times (bm25 puts those first).
            rows = [(i * 3000, i * 3000 + 2000, "the the the keeper" if i % 50 == 7 else f"the line {i} of {f}")
                    for i in range(100)]
            IX.insert_lines(cls.con, mid, rows)

    @classmethod
    def tearDownClass(cls):
        cls.con.close()
        cls.tmp.cleanup()

    def setUp(self):
        self.old = SR.RANK_CAP

    def tearDown(self):
        SR.RANK_CAP = self.old

    def test_under_the_cap_ranked(self):
        SR.RANK_CAP = 1000
        hits = SR.find(self.con, "the")
        self.assertTrue(all(h["rank"] != 0 for h in hits))

    def test_over_the_cap_unranked_library_wide(self):
        SR.RANK_CAP = 50                         # "the" is in 400 lines
        hits = SR.find(self.con, "the")
        self.assertEqual(len(hits), 400)
        self.assertTrue(all(h["rank"] == 0 for h in hits))

    def test_one_show_stays_ranked(self):
        SR.RANK_CAP = 50
        hits = SR.find(self.con, "the", show_key="9")
        self.assertTrue(all(h["rank"] != 0 for h in hits))

    def test_rare_word_stays_ranked(self):
        SR.RANK_CAP = 50
        hits = SR.find(self.con, "keeper")       # 8 lines
        self.assertEqual(len(hits), 8)
        self.assertTrue(all(h["rank"] != 0 for h in hits))


@unittest.skipUnless(HAVE_HTTPX, "httpx not installed")
class ShortQuery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = setup_app(cls.tmp.name)
        cls.app.app.dependency_overrides[cls.app.AC.account] = lambda: "1"
        cls.cl = TestClient(cls.app.app, base_url="https://testserver")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def get(self, **p):
        p.setdefault("hide", "thumbs,titles,dialogue")
        r = self.cl.get("/api/search", params=p)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_two_letters_library_wide_titles_only(self):
        d = self.get(q="on")                     # in "The Long Quiet" and "Nobody's ... on"
        self.assertIsNone(d["dialogue"])
        self.assertIsNotNone(d["titles"])

    def test_three_letters_library_wide_searches_dialogue(self):
        self.assertIsNotNone(self.get(q="low")["dialogue"])

    def test_two_letters_inside_a_show_searches_dialogue(self):
        self.assertIsNotNone(self.get(q="on", show="500")["dialogue"])


if __name__ == "__main__":
    unittest.main()
