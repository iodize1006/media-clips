"""Compaction of the dialogue index: the search index merged in steps, free
pages given back in steps, a legacy index switched over by one VACUUM, and
the worker's step loop."""
import os
import random
import shutil
import sqlite3
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import index_db as IX
import worker as W

WORDS = None


def fill(con, files=150, lines=300, rounds=1, seed=3):
    """files x lines, written `rounds` times the way write_index does
    (delete the media row, re-insert its lines), counting churn."""
    global WORDS
    rnd = random.Random(seed)
    WORDS = WORDS or ["".join(rnd.choice("abcdefghijklmnop") for _ in range(rnd.randint(3, 8))) for _ in range(3000)]
    for _ in range(rounds):
        for f in range(files):
            con.execute("BEGIN IMMEDIATE")
            con.execute("DELETE FROM media WHERE path = ?", (f"/m/{f}.mkv",))
            mid = con.execute("INSERT INTO media (rating_key, kind, path, mtime_ns, stream_id, language, source,"
                              " indexed_at) VALUES (?, 'movie', ?, 1, '1', 'eng', 'text', 0)",
                              (str(f), f"/m/{f}.mkv")).lastrowid
            rows = [(i * 3000, i * 3000 + 2000, " ".join(rnd.choice(WORDS) for _ in range(6))) for i in range(lines)]
            IX.insert_lines(con, mid, rows)
            IX.note_churn(con, len(rows))
            con.execute("COMMIT")


def fts_pages(con):
    return con.execute("SELECT COUNT(*) FROM lines_fts_data").fetchone()[0]


def hits(con, qs):
    return [[r[0] for r in con.execute("SELECT rowid FROM lines_fts WHERE lines_fts MATCH ? ORDER BY rowid", (q,))]
            for q in qs]


class Compaction(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(IX, "CHURN_MIN", 1000)        # test indexes are small
        p.start()
        self.addCleanup(p.stop)
        self.tmp = tempfile.mkdtemp(prefix="compact-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, "i.db")

    def test_new_index_frees_in_steps(self):
        con = IX.open_index(self.path)
        self.assertTrue(IX.incremental(con))
        con.close()

    def test_merge_in_steps_shrinks_and_keeps_results(self):
        con = IX.open_index(self.path)
        fill(con, rounds=3)
        qs = [f'"{w}"' for w in WORDS[:40]] + [f'"{w[:3]}"*' for w in WORDS[40:60]]
        before, pages = hits(con, qs), fts_pages(con)
        self.assertEqual(IX.compaction_due(con)[0], True)
        steps, longest = 0, 0
        while True:
            t = time.time()
            more = IX.merge_step(con)
            longest = max(longest, time.time() - t)
            steps += 1
            if not more:
                break
            self.assertLess(steps, 10000)
        self.assertLess(fts_pages(con), pages * 0.6, "the re-cleans' stale copies are merged away")
        self.assertEqual(hits(con, qs), before)
        self.assertGreater(steps, 1)
        self.assertEqual(IX.compaction_due(con)[0], False)       # churn reset
        # Giving back: the merge left free pages; steps return them to the disk.
        self.assertTrue(IX.compaction_due(con)[1])
        size = os.path.getsize(self.path)
        free0, steps = con.execute("PRAGMA freelist_count").fetchone()[0], 0
        while IX.give_back_step(con) > 0:
            steps += 1
        # Up to VACUUM_PAGES a step (a bare execute() frees one page a step).
        self.assertLessEqual(steps, free0 // IX.VACUUM_PAGES + 1)
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.assertEqual(con.execute("PRAGMA freelist_count").fetchone()[0], 0)
        self.assertLess(os.path.getsize(self.path), size)
        self.assertEqual(hits(con, qs), before)
        con.close()

    def test_due_needs_a_quarter_rewritten(self):
        con = IX.open_index(self.path)
        fill(con, files=20, lines=100)                     # a first build: 2,000 lines of churn
        self.assertTrue(IX.compaction_due(con)[0])
        while IX.merge_step(con):
            pass
        fill(con, files=3, lines=100)                      # 300 of 2,000: not yet
        self.assertFalse(IX.compaction_due(con)[0])
        fill(con, files=8, lines=100)                      # 1,100: due
        self.assertTrue(IX.compaction_due(con)[0])
        con.close()

    def test_legacy_index_switches_over_once(self):
        # A legacy index: no auto_vacuum, never merged.
        raw = sqlite3.connect(self.path)
        raw.execute("PRAGMA auto_vacuum = NONE")
        raw.execute("CREATE TABLE x (a)")
        raw.close()
        con = IX.open_index(self.path)
        self.assertFalse(IX.incremental(con))
        fill(con, rounds=2)
        con.execute("DELETE FROM meta WHERE key = ?", (IX.CHURN_KEY,))     # never counted
        self.assertTrue(IX.compaction_due(con)[0])
        while IX.merge_step(con):
            pass
        self.assertGreater(con.execute("PRAGMA freelist_count").fetchone()[0], 0)
        self.assertGreater(IX.vacuum_bytes(con), 512 * 2 ** 20)
        IX.to_incremental(con)
        self.assertTrue(IX.incremental(con))
        self.assertEqual(con.execute("PRAGMA freelist_count").fetchone()[0], 0)
        con.close()


class WorkerCompacts(unittest.TestCase):
    """Worker._compact's step loop against a real index file."""

    def setUp(self):
        p = mock.patch.object(IX, "CHURN_MIN", 1000)
        p.start()
        self.addCleanup(p.stop)
        self.tmp = tempfile.mkdtemp(prefix="compactw-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, "i.db")
        con = IX.open_index(self.path)
        fill(con, rounds=3)
        con.close()
        p = mock.patch.object(IX, "DB_PATH", self.path)
        p.start()
        self.addCleanup(p.stop)

    def fake(self, owed=lambda: False, idle=True):
        status = {"state": "idle"}
        return SimpleNamespace(
            open_index=lambda: IX.open_index(self.path), _status=status,
            _set=lambda **kw: status.update(kw), _gen=1, _owed=owed, _reclean_req=False, _reread=False,
            _idle_now=lambda: idle), status

    def test_runs_to_the_end_when_idle(self):
        f, status = self.fake()
        size = os.path.getsize(self.path)
        with mock.patch.object(W.time, "sleep"), self.assertLogs("uvicorn.error", "INFO") as logs:
            W.Worker._compact(f, 1)
        con = IX.open_index(self.path)
        self.assertEqual(IX.compaction_due(con), (False, False))
        con.close()
        self.assertLess(os.path.getsize(self.path), size)
        self.assertEqual(status["state"], "idle")             # restored
        self.assertTrue(any("compacted the index" in m for m in logs.output))

    def test_stops_for_other_work_and_carries_on(self):
        n = [0]

        def owed():
            n[0] += 1
            return n[0] > 2
        f, status = self.fake(owed=owed)
        with mock.patch.object(W.time, "sleep"), self.assertLogs("uvicorn.error", "INFO") as logs:
            W.Worker._compact(f, 1)
        self.assertTrue(any("compacting paused" in m for m in logs.output))
        self.assertEqual(status["state"], "idle")
        con = IX.open_index(self.path)
        self.assertTrue(IX.compaction_due(con)[0])           # not finished
        con.close()
        f, _ = self.fake()
        with mock.patch.object(W.time, "sleep"), self.assertLogs("uvicorn.error", "INFO"):
            W.Worker._compact(f, 1)
        con = IX.open_index(self.path)
        self.assertEqual(IX.compaction_due(con), (False, False))
        con.close()

    def test_waits_while_playing(self):
        f, status = self.fake(idle=False)
        W.Worker._compact(f, 1)
        con = IX.open_index(self.path)
        self.assertTrue(IX.compaction_due(con)[0])
        con.close()
        self.assertEqual(status["state"], "idle")


if __name__ == "__main__":
    unittest.main()
