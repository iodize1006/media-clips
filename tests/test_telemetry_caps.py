"""telemetry.py: the per-account ceiling on kept error reports and usage
events."""
import os
import tempfile
import unittest
from unittest import mock

import settings as S
import telemetry as T


class Caps(unittest.TestCase):
    def setUp(self):
        db = os.path.join(tempfile.mkdtemp(), "t.db")
        for p in (mock.patch.object(S, "DB_PATH", db), mock.patch.object(T, "_ready", False),
                  mock.patch.object(T, "_counts", {}), mock.patch.object(T, "_pruned", 9e18),
                  mock.patch.object(T, "ERRORS_PER_ACCOUNT", 5), mock.patch.object(T, "EVENTS_PER_ACCOUNT", 7),
                  mock.patch.object(T, "errors_on", lambda: True), mock.patch.object(T, "usage_on", lambda: True)):
            p.start()
            self.addCleanup(p.stop)

    def count(self, table, acct):
        con = T._connect()
        try:
            return con.execute(f"SELECT COUNT(*), MIN(id) FROM {table} WHERE account = ?", (acct,)).fetchone()
        finally:
            con.close()

    def test_errors_capped_per_account_oldest_first(self):
        ids = [T.error("client", f"boom {i}", account="9") for i in range(8)]
        T.error("client", "other person", account="10")
        n, first = self.count("error_reports", "9")
        self.assertEqual((n, first), (5, ids[3]))
        self.assertEqual(self.count("error_reports", "10")[0], 1)

    def test_server_reports_without_account_uncapped(self):
        for i in range(8):
            T.error("server", f"bug {i}")
        con = T._connect()
        try:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM error_reports WHERE account IS NULL").fetchone()[0], 8)
        finally:
            con.close()

    def test_one_group_keeps_its_newest_reports_and_the_count(self):
        """One error in a loop keeps REPORTS_PER_GROUP full reports;
        the rest fold into a count, so the account's other reports stay."""
        T.error("client", "TypeError: other", account="9", ts=1000.0)
        with mock.patch.object(T, "REPORTS_PER_GROUP", 3), mock.patch.object(T, "ERRORS_PER_ACCOUNT", 50):
            for i in range(10):
                T.error("client", f"loop {i}", account="9", ts=2000.0 + i)
            for i in range(4):
                T.error("server", f"bug {i}", ts=3000.0 + i)             # no account: bounded too
        con = T._connect()
        try:
            per = dict(con.execute("SELECT message, COUNT(*) FROM error_reports GROUP BY fingerprint").fetchall())
        finally:
            con.close()
        self.assertEqual(sorted(per.values()), [1, 3, 3])
        g = {r["message"]: r for r in T.problems("all")["rows"]}
        self.assertEqual((g["loop 9"]["count"], g["loop 9"]["first"], g["loop 9"]["last"]), (10, 2000.0, 2009.0))
        self.assertEqual((g["bug 3"]["count"], g["bug 3"]["first"]), (4, 3000.0))
        self.assertEqual(g["TypeError: other"]["count"], 1)
        self.assertEqual(g["loop 9"]["open"], 10)

    def test_older_table_gets_the_new_columns(self):
        import sqlite3
        con = sqlite3.connect(S.DB_PATH)
        con.execute("CREATE TABLE error_reports (id INTEGER PRIMARY KEY, ts REAL NOT NULL, source TEXT NOT NULL,"
                    " fingerprint TEXT NOT NULL, account TEXT, session TEXT, screen TEXT, message TEXT NOT NULL,"
                    " detail TEXT, trail TEXT, user_agent TEXT, resolved INTEGER NOT NULL DEFAULT 0)")
        con.execute("INSERT INTO error_reports (ts, source, fingerprint, message) VALUES (5, 'server', 'abc', 'old')")
        con.commit()
        con.close()
        self.assertEqual(T.problems("all")["rows"][0]["count"], 1)

    def test_events_capped_per_account(self):
        now = 1_700_000_000_000
        for b in range(3):
            T.ingest("9", {"session": "s", "now": now, "events": [{"t": now, "kind": "tap", "target": f"x{b}{i}"}
                                                                  for i in range(4)]})
        self.assertEqual(self.count("usage_events", "9")[0], 7)


if __name__ == "__main__":
    unittest.main()
