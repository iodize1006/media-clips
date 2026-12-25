"""attribution.py: the fixed label."""
import unittest
from types import SimpleNamespace

import attribution as A


def item(kind):
    return SimpleNamespace(kind=kind, show="Bramble", year=1988, ep="S01E02" if kind == "episode" else "",
                           md={"parent_media_index": 1, "media_index": 2, "title": "An Episode"})


class Fixed(unittest.TestCase):
    def test_movie_and_episode_parts(self):
        self.assertEqual(A.fixed(item("movie")), {"corner": "tl", "parts": ["title", "year", "time"], "fade": 4})
        self.assertEqual(A.fixed(item("episode"))["parts"], ["title", "code", "time"])   # no year, no episode title
        self.assertEqual(A.check(A.fixed(item("movie"))), A.fixed(item("movie")))

    def test_fade_after_4s_only_on_clips_of_6s_or_more(self):
        opts = A.fixed(item("movie"))
        self.assertIn("fade=t=out:st=4:d=0.5", A.label_chain(opts, 6.0))
        self.assertNotIn("fade", A.label_chain(opts, 5.9))     # under 6 s: shown throughout
        self.assertNotIn("fade", A.label_chain(A.fixed(item("movie"), fade=0), 30))


if __name__ == "__main__":
    unittest.main()
