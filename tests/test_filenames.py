"""Temporary clip filename template (naming.clip_filename, the Clip filename
setting). Run: python3 tools/run_tests.py test_filenames"""
import os
import tempfile
import unittest
from datetime import datetime

import naming as N
import settings as S

SAVED = datetime(2024, 10, 12, 1, 30, 5)


def name(template=N.DEFAULT_TEMPLATE, **kw):
    kw.setdefault("saved", SAVED)
    return N.clip_filename(template, **kw)


class Template(unittest.TestCase):
    def test_default_movie(self):
        self.assertEqual(name(title="Copper Kettle", year=2010, start=2470.4), "Copper Kettle (2010) - 00.41.10.mp4")

    def test_default_episode(self):
        self.assertEqual(name(title="Pine Hollow", year=2012, season=2, episode=8,
                              episode_title="Marta's Game", start=548),
                         "Pine Hollow - S02E08 - Marta's Game - 00.09.08.mp4")

    def test_episode_without_title_drops_its_separator(self):
        self.assertEqual(name(title="Show", season=1, episode=2, start=0), "Show - S01E02 - 00.00.00.mp4")

    def test_unsafe_characters(self):
        self.assertEqual(name(title="Tide/Zero", season=1, episode=105, episode_title="What: Is? This/That", start=60),
                         "Tide-Zero - S01E105 - What - Is This-That - 00.01.00.mp4")

    def test_year_already_in_title(self):
        self.assertEqual(name(title="Saltmarsh (2001)", year=2001, start=3600), "Saltmarsh (2001) - 01.00.00.mp4")

    def test_custom_fields(self):
        self.assertEqual(name("{date}_{title}_{time}_{start}", title="Copper Kettle", year=2010, start=5),
                         "2024-10-12_Copper Kettle (2010)_01.30.05_00.00.05.mp4")
        self.assertEqual(name("{title}.{episode}.{start}", title="Copper Kettle", year=2010, start=5),
                         "Copper Kettle (2010).00.00.05.mp4")

    def test_long_names_trimmed(self):
        n = name(title="A" * 300, start=1)
        self.assertLessEqual(len(n.encode()), N.NAME_BYTES + 4)
        self.assertTrue(n.endswith(" - 00.00.01.mp4"))      # the time survives

    def test_long_non_latin_names_fit_in_bytes(self):
        n = name(title="灯台守の歌" * 12, season=1, episode=2, episode_title="完全版" * 30, start=3)
        self.assertLessEqual(len(n.encode()), N.NAME_BYTES + 4)
        self.assertIn(" - S01E02 - ", n)
        self.assertTrue(n.endswith(" - 00.00.03.mp4"))

    def test_long_titles_make_vault_folders_and_names_that_fit(self):
        """The vault's folder and date-first name are shortened to fit too."""
        import clipper as c
        from types import SimpleNamespace
        for title in ("あ" * 85, "A" * 260, "灯台守の歌 " * 40, "é" * 200 + ": Part 2 (1999)"):
            folder = N.title_folder(title, 2020)
            self.assertLessEqual(len(folder.encode()), 255)
            self.assertRegex(folder, r" \((2020|1999)\)$")      # the year kept
            self.assertEqual(folder, N.sanitize(folder))
            it = SimpleNamespace(show=title, year="2020", ep="S01E002", top="Shows", md={}, kind="episode")
            saved = datetime(2024, 11, 16, 19, 4, 5).astimezone()
            for p in (c._gif_plan(it, 61, 63, "vault", saved, None),):
                name = os.path.basename(p.target)
                self.assertLessEqual(len(name.encode()), 255)
                self.assertTrue(name.startswith("2024-11-16_19-04-05_"), name)
                self.assertTrue(name.endswith("_S01E002_00-01-01.gif"), name)
                self.assertEqual(os.path.basename(os.path.dirname(p.target)), folder)
                with tempfile.TemporaryDirectory() as d:          # the OS takes both
                    os.makedirs(os.path.join(d, folder))
                    open(os.path.join(d, folder, name), "w").close()
        self.assertEqual(N.fit_bytes("aé", 2), "a")             # never half a character
        self.assertEqual(N.title_folder("Tide/Zero", 2011), "Tide-Zero (2011)")

    def test_separators_inside_titles_kept(self):
        self.assertEqual(name(title="Drip, Drip... Splash!", year=2021, start=5), "Drip, Drip... Splash! (2021) - 00.00.05.mp4")
        self.assertEqual(name(title="A -- B", year=2021, start=5), "A -- B (2021) - 00.00.05.mp4")
        self.assertEqual(name("{episode} - {title} - {start}", title="Copper Kettle", year=2010, start=5),
                         "Copper Kettle (2010) - 00.00.05.mp4")

    def test_check_template(self):
        self.assertEqual(N.check_template("  {title} - {start} "), "{title} - {start}")
        for bad in ["", "   ", "{foo}", "plain text", "{title} }", "{title} {", "x" * 201, 16.0]:
            with self.assertRaises(ValueError, msg=bad):
                N.check_template(bad)


class Setting(unittest.TestCase):
    """The filename and loudness are not settings; values stored for them are ignored."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = (S.DB_PATH, S._vals)
        S.DB_PATH, S._vals = os.path.join(self.tmp.name, "s.db"), None

    def tearDown(self):
        S.DB_PATH, S._vals = self.old
        self.tmp.cleanup()

    def test_removed_keys_are_refused(self):
        for k in ("filename_template", "loudness_target", "large_clip_mb", "error_days",
                  "confirm_above_seconds", "max_clip_seconds", "managed_max_jobs"):
            self.assertNotIn(k, S.SPECS)
            with self.assertRaises(S.SettingsError):
                S.update({k: 1})

    def test_stored_values_for_removed_keys_ignored(self):
        import sqlite3
        S.get("quality")                                       # creates the database
        with sqlite3.connect(S.DB_PATH) as con:
            con.execute("INSERT INTO settings VALUES ('filename_template', '{date} {title}', 0)")
        S._vals = None
        self.assertEqual(S.get("quality"), 20)
        self.assertNotIn("filename_template", {s["key"] for s in S.describe()["settings"]})

    def test_switches(self):
        d = {s["key"]: s for s in S.describe()["settings"]}
        self.assertEqual((d["hardware_acceleration"]["label"], d["hardware_acceleration"]["names"]), ("Hardware acceleration", {"0": "Off", "1": "On"}))
        self.assertEqual(d["usage_days"]["default"], 0)
        self.assertEqual(d["default_confirm_above_seconds"]["default"], 90)


if __name__ == "__main__":
    unittest.main()
