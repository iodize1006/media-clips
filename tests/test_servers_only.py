"""The media-server layer: nothing outside servers/ talks to Plex, plex.tv or
Tautulli, and an account's call never runs with the owner's token."""
import os
import re
import unittest
from unittest import mock

import servers as MS
from servers import config as CFG

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Addresses and keys being read, or a server's own API being called.
REACHES = re.compile(r"\b(?:c|CFG|clipper)\.(?:PLEX_TOKEN|TAUTULLI_API_KEY)\b"
                     r"|[\"'](?:X-Plex-Token|apikey)[\"']|https://plex\.tv|/api/v2\?"
                     r"|\btautulli\.call\(|\burlopen\(")
# What is left on purpose: (file, text).
ALLOWED = {("watchstate.py", "MS.CFG.PLEX_TOKEN")}       # only whether one is set


def app_files():
    for folder in ("", "web"):
        for name in sorted(os.listdir(os.path.join(ROOT, folder))):
            if name.endswith(".py"):
                yield os.path.join(folder, name)


class OnlyServers(unittest.TestCase):
    def test_no_other_file_reaches_a_server(self):
        found = []
        for path in app_files():
            with open(os.path.join(ROOT, path), encoding="utf-8") as f:
                for n, line in enumerate(f, 1):
                    code = line.split("#")[0]
                    if REACHES.search(code) and not any(path == p and x in code for p, x in ALLOWED):
                        found.append(f"{path}:{n}: {line.strip()}")
        self.assertEqual(found, [])


class WhoseToken(unittest.TestCase):
    def test_no_token_is_refused_before_any_call(self):
        with mock.patch.object(CFG, "PLEX_TOKEN", "owner-token"), \
                mock.patch("urllib.request.urlopen", side_effect=AssertionError("a call went out")):
            for empty in (None, ""):
                with self.assertRaises(ValueError):
                    MS.query_as("/library/metadata/1", empty)
                with self.assertRaises(ValueError):
                    MS.library_list(empty)

    def test_each_call_carries_its_own_token(self):
        sent = []

        class Resp:
            def read(self): return b'{"MediaContainer": {}}'
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def urlopen(req, timeout=None):
            sent.append(req.get_header("X-plex-token"))
            return Resp()
        with mock.patch.multiple(CFG, PLEX_URL="http://plex", PLEX_TOKEN="owner-token"), \
                mock.patch("urllib.request.urlopen", urlopen):
            MS.library_list()
            MS.query("/library/sections")
            MS.library_list("sam-token")
            MS.query_as("/library/metadata/1", "sam-token")
        self.assertEqual(sent, ["owner-token", "owner-token", "sam-token", "sam-token"])


if __name__ == "__main__":
    unittest.main()
