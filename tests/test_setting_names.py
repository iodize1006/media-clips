"""Settings are named to match their labels: each env name follows its key,
and names that don't match a label (OLD_KEYS) are refused."""
import os
import sqlite3
import tempfile
import unittest

import settings as S
import spoilers as SP

OLD_KEYS = ("share_ttl_hours", "gpu_decode", "managed_max_height", "managed_max_clip_seconds",
            "managed_confirm_above_seconds", "managed_max_held", "owner_limits")


class SettingNames(unittest.TestCase):
    def test_old_keys_are_not_settings(self):
        self.assertFalse(set(OLD_KEYS) & set(S.SPECS))
        with self.assertRaises(S.SettingsError):
            S.update({"gpu_decode": 0})

    def test_env_names_follow_the_keys(self):
        for k, s in S.SPECS.items():
            if k not in ("quality",):
                self.assertEqual(s["env"], k.upper(), k)
            self.assertNotIn("old_env", s, k)


class NoDefaultClipLength(unittest.TestCase):
    """Default clip length isn't a setting: 10 s is built in."""
    def test_not_a_setting(self):
        self.assertNotIn("default_clip_seconds", S.SPECS)
        self.assertEqual(S.CLIP_SECONDS, 10)
        with self.assertRaises(S.SettingsError):
            S.update({"default_clip_seconds": 20})

    def test_a_stored_value_is_ignored(self):
        old = (S.DB_PATH, S._vals)
        with tempfile.TemporaryDirectory() as tmp:
            try:
                S.DB_PATH, S._vals = os.path.join(tmp, "s.db"), None
                S.get("quality")                               # creates the tables
                con = sqlite3.connect(S.DB_PATH)
                con.execute("INSERT OR REPLACE INTO settings VALUES ('default_clip_seconds', '30', 0)")
                con.commit()
                con.close()
                S._vals = None
                self.assertNotIn("default_clip_seconds", [r["key"] for r in S.describe()["settings"]])
            finally:
                S.DB_PATH, S._vals = old


class CountsAsWatched(unittest.TestCase):
    def test_finished_is_the_rule(self):
        self.assertIn("finished", SP.RULES)
        self.assertNotIn("watched", SP.RULES)
        self.assertEqual(SP.Prefs.from_query("", "finished").rule, "finished")
        self.assertEqual(SP.Prefs.from_query("", "watched").rule, SP.DEFAULT_RULE)   # unknown: the default


if __name__ == "__main__":
    unittest.main()
