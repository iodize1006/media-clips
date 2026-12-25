"""Tests for index_db.py. Run: python3 tools/run_tests.py test_index_db"""
import os
import sqlite3
import tempfile
import unittest

import index_db as IX


class Schema(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "idx.db")

    def tearDown(self):
        self.dir.cleanup()

    def _media(self, con, **kw):
        row = dict(rating_key="1", kind="episode", path="/data/media/a.mkv", mtime_ns=1,
                   stream_id="9", language="eng", source="text", indexed_at=0)
        row.update(kw)
        cur = con.execute(f"INSERT INTO media ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                          list(row.values()))
        return cur.lastrowid

    def test_new_database_is_latest(self):
        con = IX.open_index(self.path)
        self.assertEqual(IX.version(con), IX.LATEST)
        con.close()
        # Opening again changes nothing.
        con = IX.open_index(self.path)
        self.assertEqual(IX.migrate(con), (IX.LATEST, IX.LATEST))

    def test_search_and_cascade(self):
        con = IX.open_index(self.path)
        mid = self._media(con)
        IX.insert_lines(con, mid, [(0, 1000, "We were on a boat!"), (2000, 3000, "Café crème")])
        hit = lambda q: [r[0] for r in con.execute(
            "SELECT l.text FROM lines_fts JOIN lines l ON l.id = lines_fts.rowid WHERE lines_fts MATCH ?", (q,))]
        self.assertEqual(hit('"on a boa" *'), ["We were on a boat!"])  # the last word as a prefix, any case
        self.assertEqual(hit('"oat"'), [])                               # whole words: not inside "boat"
        self.assertEqual(hit('"cafe creme"'), ["Café crème"])            # accents ignored
        con.execute("DELETE FROM media WHERE id = ?", (mid,))
        self.assertEqual(con.execute("SELECT count(*) FROM lines").fetchone()[0], 0)
        self.assertEqual(hit('"boat"'), [])                              # FTS kept in step

    def test_same_file_track_is_unique(self):
        con = IX.open_index(self.path)
        self._media(con)
        with self.assertRaises(sqlite3.IntegrityError):
            self._media(con)

    def test_newer_database_refused(self):
        con = sqlite3.connect(self.path)
        con.execute(f"PRAGMA user_version = {IX.LATEST + 1}")
        con.close()
        with self.assertRaises(IX.IndexDBError):
            IX.open_index(self.path)

    def test_pre_release_database_refused(self):
        # Builds before 1.0 had schemas 1 to 16, folded into BASELINE: such
        # a database isn't guessed at (moved aside, it's rebuilt from the media).
        con = sqlite3.connect(self.path)
        con.execute("CREATE TABLE media (id INTEGER PRIMARY KEY)")
        con.execute(f"PRAGMA user_version = {IX.BASE - 1}")
        con.close()
        with self.assertRaises(IX.IndexDBError) as e:
            IX.open_index(self.path)
        self.assertIn("before 1.0", str(e.exception))

    def test_a_later_migration_runs_from_the_baseline(self):
        con = sqlite3.connect(self.path, isolation_level=None)
        IX.migrate(con)
        saved = IX.MIGRATIONS[:]
        IX.MIGRATIONS.append("CREATE TABLE extra (x);")
        IX.LATEST = IX.BASE + len(IX.MIGRATIONS)
        try:
            self.assertEqual(IX.migrate(con), (IX.BASE, IX.BASE + 1))
            self.assertIsNotNone(con.execute("SELECT name FROM sqlite_master WHERE name = 'extra'").fetchone())
        finally:
            IX.MIGRATIONS[:] = saved
            IX.LATEST = IX.BASE + len(saved)

    def test_failed_migration_rolls_back(self):
        con = sqlite3.connect(self.path, isolation_level=None)
        saved = IX.MIGRATIONS[:]
        IX.MIGRATIONS.append("CREATE TABLE extra (x); CREATE TABLE extra (x);")
        IX.LATEST = IX.BASE + len(IX.MIGRATIONS)
        try:
            with self.assertRaises(IX.IndexDBError):
                IX.migrate(con)
            self.assertEqual(IX.version(con), IX.BASE)           # the baseline kept
            self.assertIsNone(con.execute("SELECT name FROM sqlite_master WHERE name = 'extra'").fetchone())
        finally:
            IX.MIGRATIONS[:] = saved
            IX.LATEST = IX.BASE + len(saved)

    def test_labels_take_empty_and_any_layout(self):
        con = IX.open_index(self.path)
        con.execute("INSERT INTO track_labels (scope, sig, script, set_at) VALUES ('500', 'sig', 'empty', 1.0)")
        self.assertEqual(con.execute("SELECT layout FROM track_labels").fetchone(), ("",))


if __name__ == "__main__":
    unittest.main()
