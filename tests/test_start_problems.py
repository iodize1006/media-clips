"""Start-up checks: no owner set, or /config or /share missing or not
writable (a folder Docker created as root), keep the app from starting,
each with a message naming the fix. Run: python3 tools/run_tests.py test_start_problems"""
import os
import tempfile
import unittest
from unittest import mock

import clipper as c
import settings as S
from web import api_system as ASY


class StartProblems(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.config = os.path.join(self.tmp.name, "config")
        self.share = os.path.join(self.tmp.name, "share")
        self.clips = os.path.join(self.tmp.name, "clips")
        for d in (self.config, self.share, self.clips):
            os.makedirs(d)
        for p in (mock.patch.object(S, "CONFIG_DIR", self.config), mock.patch.object(c, "SHARE", self.share),
                  mock.patch.object(c, "CLIPS", self.clips), mock.patch.object(c, "OWNER_PLEX_ID", "1")):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_all_well(self):
        self.assertEqual(ASY.start_problems(), [])

    def test_no_owner(self):
        with mock.patch.object(c, "OWNER_PLEX_ID", ""):
            ((_key, p),) = ASY.start_problems()
        self.assertIn("OWNER_PLEX_ID isn't set", p)

    def test_no_owner_names_the_tokens_account(self):
        import servers as MS
        with mock.patch.object(c, "OWNER_PLEX_ID", ""), mock.patch.object(MS, "token_account", return_value="4242"):
            ((_key, p),) = ASY.start_problems()
        self.assertIn("account 4242", p)
        with mock.patch.object(c, "OWNER_PLEX_ID", ""), mock.patch.object(MS, "token_account", side_effect=OSError("down")):
            ((_key, p),) = ASY.start_problems()
        self.assertIn("couldn't be read", p)

    def test_owner_must_be_a_number(self):
        with mock.patch.object(c, "OWNER_PLEX_ID", '"123"'):      # quotes kept by docker run --env-file
            ((_key, p),) = ASY.start_problems()
        self.assertIn("must be a number", p)

    def test_missing_folder(self):
        os.rmdir(self.share)
        ((_key, p),) = ASY.start_problems()
        self.assertIn(f"{self.share} is missing", p)

    def test_no_clips_folder_is_no_vault_not_a_stop(self):
        """/clips is optional. Not mounted: the app starts, the vault is off.
        Mounted but not writable: still a stop."""
        os.rmdir(self.clips)
        self.assertEqual(ASY.start_problems(), [])
        self.assertFalse(c.vault_on())
        import limits as LM
        self.assertFalse(LM.effective("1")["vault"])
        os.makedirs(self.clips)
        self.assertTrue(c.vault_on())
        real = os.access
        with mock.patch.object(ASY.os, "access", lambda path, mode: False if path == self.clips else real(path, mode)), \
             mock.patch.object(ASY.os, "stat", lambda path: os.stat_result((0o40755, 0, 0, 0, 0, 0, 0, 0, 0, 0))):
            ((_key, p),) = ASY.start_problems()
        self.assertIn(f"{self.clips} isn't writable", p)

    def test_unwritable_folder_names_the_fix(self):
        real = os.access
        with mock.patch.object(ASY.os, "access", lambda path, mode: False if path == self.config else real(path, mode)), \
             mock.patch.object(ASY.os, "stat", lambda path: os.stat_result((0o40755, 0, 0, 0, 0, 0, 0, 0, 0, 0))):
            ((_key, p),) = ASY.start_problems()
        self.assertIn(f"{self.config} isn't writable by UID {os.getuid()} (owned by root)", p)
        self.assertIn(f"sudo chown {os.getuid()}:{os.getgid()} <the folder mounted at {self.config}>", p)


    def test_start_logs_the_lines_and_stays_up_in_setup_mode(self):
        # The lifespan logs each problem once and goes into setup mode: no exit
        # (under restart: unless-stopped an exit is a restart loop). The rest: test_setup_mode.
        import asyncio
        import app as A
        self.addCleanup(A.SM.problems.clear)
        with mock.patch.object(c, "OWNER_PLEX_ID", ""), mock.patch.object(A.os, "_exit") as ex, \
                self.assertLogs(A.CM.log, "ERROR") as logs:
            asyncio.run(A.lifespan(A.app).__aenter__())
        ex.assert_not_called()
        self.assertEqual(sum("OWNER_PLEX_ID isn't set" in m for m in logs.output), 1)
        self.assertEqual(A.SM.problems, ["owner_unset"])


if __name__ == "__main__":
    unittest.main()
