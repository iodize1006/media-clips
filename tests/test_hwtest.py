import math
import unittest

import hwtest


class MatchQuality(unittest.TestCase):
    def test_between_points(self):
        # bitrate halves every 6 steps: 2000 at 20, 1000 at 26 -> 1414 at 23
        pts = [(20, 2000), (24, 2000 / 2 ** (4 / 6)), (26, 1000), (28, 1000 / 2 ** (2 / 6))]
        self.assertAlmostEqual(hwtest.match_quality(pts, 2000 / math.sqrt(2)), 23.0, places=6)

    def test_exact_point(self):
        self.assertAlmostEqual(hwtest.match_quality([(20, 4000), (24, 1800), (28, 900)], 1800), 24.0)

    def test_outside_sweep_extends_nearest_pair(self):
        # target above the top bitrate: extend the 20-24 line below 20
        self.assertAlmostEqual(hwtest.match_quality([(20, 1000), (26, 500)], 2000), 14.0, places=6)
        # below the bottom: extend the last pair past 28
        self.assertAlmostEqual(hwtest.match_quality([(22, 800), (28, 400)], 200), 34.0, places=6)

    def test_order_free(self):
        self.assertAlmostEqual(hwtest.match_quality([(28, 900), (20, 3600)], 1800), 24.0, places=6)

    def test_no_fit(self):
        self.assertIsNone(hwtest.match_quality([(20, 1000)], 500))
        self.assertIsNone(hwtest.match_quality([(20, 1000), (24, 1000)], 500))
        self.assertIsNone(hwtest.match_quality([(20, 0), (24, 0)], 500))


if __name__ == "__main__":
    unittest.main()
