"""Tests for diagnostics.py (the bug-report export): the
scrubber, pseudonyms, the file's sections, and the two routes.
Run: python3 tools/run_tests.py test_diagnostics"""
import os
import tempfile
import unittest
from unittest import mock

import diagnostics as D
from test_search_api import HAVE_HTTPX, setup_app


class Scrub(unittest.TestCase):
    def test_tokens_and_keys(self):
        s = D.scrub("GET http://plex:32400/library/metadata/5?X-Plex-Token=AbCdEf123_xyz-QQ&foo=1")
        self.assertNotIn("AbCdEf123_xyz-QQ", s)
        self.assertIn("X-Plex-Token=[removed]", s)
        self.assertIn("foo=1", s)
        s = D.scrub('{"token": "zzz9Y8x7", "apikey": "0123abcd", "Authorization": "Bearer abc.def"}')
        for secret in ("zzz9Y8x7", "0123abcd", "abc.def"):
            self.assertNotIn(secret, s)
        self.assertEqual(D.scrub("tautulli apikey=deadbeefcafe"), "tautulli apikey=[removed]")
        self.assertIn("[removed]", D.scrub("key a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8"))

    def test_ips_and_emails(self):
        s = D.scrub("from 192.168.1.20 and 2001:db8::8a2e:370:7334, alex@example.com wrote")
        self.assertNotIn("192.168.1.20", s)
        self.assertNotIn("2001:db8", s)
        self.assertNotIn("alex@example.com", s)
        self.assertEqual(s.count("[ip]"), 2)

    def test_ffmpeg_stream_specifiers_stay(self):
        # An export's "-map 0:a:0" has the shape of an IPv6 address.
        line = "ffmpeg -i a.mkv -map [out] -map 0:a:0 -map 1:a:2 [0:s:0]scale=1280:720 -map 0:V:0"
        self.assertEqual(D.scrub(line), line)
        self.assertNotIn("2001:a:0", D.scrub("from 2001:a:0:0:0:0:0:1"))   # an address that starts like one

    def test_names_and_times_stay(self):
        line = "/data/media/Movies/Harbor Lights 3150 (2014)/Harbor.Lights.3150.2014.2160p.UHD.BluRay.x265-GROUP.mkv at 1:23:45"
        self.assertEqual(D.scrub(line), line)
        long_name = "The_Keeper_and_the_Long_Winter_Extended_Edition_2001.mkv"
        self.assertEqual(D.scrub(long_name), long_name)

    def test_secrets_in_other_forms(self):
        # Dict reprs, URL-encoding, plex.direct, digit-only IPv6, names and IDs.
        s = D.scrub("{'token': 'abcd1234xyz'} token%3Dqwerty99 https://192-168-1-20.0123456789abcdef0123456789abcdef.plex.direct:32400 "
                    "from 2600:1700:5:10::1 at 1:23:45; auth: Sam (12345678) signed in; admin: user 87654321 updated; "
                    "plex.example.net up; session: 3 streams",
                    people=[("12345678", "Sam"), ("1", "alex")], hosts={"plex.example.net"}, owner_ids={"1"})
        for leak in ("abcd1234xyz", "qwerty99", "192-168-1-20", "0123456789abcdef", "2600:1700", "Sam", "12345678",
                     "87654321", "example"):
            self.assertNotIn(leak, s, s)
        self.assertIn("1:23:45", s)
        self.assertIn("auth: user 1 signed in", s)
        self.assertIn("session: 3 streams", s)

    def test_pseudonyms(self):
        self.assertEqual(D.pseudonyms(["9", "1", "7", "9"], {"1"}), {"9": "user 1", "1": "owner", "7": "user 2"})


class ScrubTable(unittest.TestCase):
    """Every row checks the exact output, not only that something changed
    (a half-redaction would pass that)."""
    PEOPLE = [("12345678", "Sam"), ("1", "alex")]
    HOSTS = {"clips.example.net"}

    def check(self, rows, **kw):
        for given, want in rows:
            with self.subTest(given=given):
                self.assertEqual(D.scrub(given, self.PEOPLE, self.HOSTS, {"1"}, secrets=kw.get("secrets", ())), want)

    def test_keep(self):
        same = ["Mozilla/5.0 (Linux; Android 10; K) Chrome/120.0.0.0 Mobile Safari/537.36",
                "https://clips.example/:4021:18", "Error at (index):12:34", "pts 1:2:3:4:5",
                "at 12:34:56", "[0:s:0]scale=1280:720", "map 0:a:0", "std::vector", "Version/17.1.2",
                "libavcodec 60.31.102", "ffmpeg 7.1", "#a1b2c3", "job 0f8a2c1e-3b4d-4e5f-8a9b-0c1d2e3f4a5b",
                "model rev 3e1c4b2a9d8f7e6d5c4b3a2918f7e6d5c4b3a291",
                "sha256 8280aed0782fe27257a68ea10fe7ef324ca0f8d85bd2fd145d1c2b560bcb66ba",
                "session: 3 streams", "tokens: 3 left", "max_tokens=512", "http://plex:32400/",
                "/data/media/movies/Undertow (2010)/Undertow.mkv"]
        self.check([(x, x) for x in same])

    def test_redact(self):
        self.check([
            ("from 192.168.1.20 ok", "from [ip] ok"),
            ("GET /api/clients/192.168.1.5 ok", "GET /api/clients/[ip] ok"),
            ("from 10.0.0.5.", "from [ip]."),
            ("http://192.168.1.20:32400/x", "http://[ip]:32400/x"),
            ("at 2001:0db8:85a3:0000:0000:8a2e:0370:7334 now", "at [ip] now"),
            ("fd00::abcd and ::1 and 2001:db8::", "[ip] and [ip] and [ip]"),
            ("[2001:db8::1]:8443", "[[ip]]:8443"),
            ("X-Plex-Token=AbCdEf123_xyz&a=1", "X-Plex-Token=[removed]&a=1"),
            ("access_token=abcdefghij0123456789", "access_token=[removed]"),
            ('{"authToken": "abcdefghij0123456789"}', '{"authToken": "[removed]"}'),
            ("tautulli_api_key=abc", "tautulli_api_key=[removed]"),
            ("INTERNAL_SECRET=zz", "INTERNAL_SECRET=[removed]"),
            ("Authorization: Bearer abc.def", "Authorization: [removed]"),
            ("plain token AbC123dEf456GhI789jK alone", "plain token [removed] alone"),
            ("auth: StrangerDanger (87654321) has no access to this server", "auth: someone has no access to this server"),
            ("auth: blocked user OldSamName (12345678) tried to sign in", "auth: blocked user user 1 tried to sign in"),
            ("auth: alex (1234) signed in", "auth: someone signed in"),
            ("accountID=87654321", "accountID=[id]"),
            ("/home/alex/x and /Users/alex/y and C:\\Users\\Alex\\z", "/home/[user]/x and /Users/[user]/y and C:\\Users\\[user]\\z"),
            ("https://example.net/x and auth.example.net", "https://[host]/x and [host]"),
            ("https://sam:hunter2@host.example/x", "https://[removed]@host.example/x"),
            ("mail alex@example.com", "mail [email]"),
            ("Sam opened it", "user 1 opened it"),
        ])

    def test_owner_sign_in_line(self):
        self.assertEqual(D.scrub("auth: Alex (99999) signed in",
                                 [("99999", "Alex")], (), {"99999"}, secrets=()), "auth: owner signed in")

    def test_configured_secrets(self):
        with mock.patch.dict(os.environ, {"PLEX_TOKEN": "lowercaseonlytoken20", "TAUTULLI_API_KEY": "k3y-value",
                                          "PLEX_URL": "http://plex:32400"}):
            self.assertEqual(D.scrub("got lowercaseonlytoken20 and k3y-value from http://plex:32400"),
                             "got [removed] and [removed] from http://plex:32400")


class Report(unittest.TestCase):
    def test_sections_and_scrub(self):
        tmp = tempfile.mkdtemp()
        log = os.path.join(tmp, "media-clips.log")
        with open(log, "w") as f:
            for i in range(300):
                f.write(f"line {i} from 10.0.0.{i % 250} token=SECRET{i}\n")
        with mock.patch.object(D, "error_text", return_value="Media Clips error · Export"):
            t = D.report("built 2020-01-15 15:00", {"Decoding": {"ok": True, "detail": "VA-API (Intel)"}},
                         {"Encode quality": 20}, {"Background index": "Everything"}, ["abc"], log)
        for h in ("## Version", "## Hardware", "## Settings", "## Background tasks", "## Open errors (1)", "## Log (last 200 lines)"):
            self.assertIn(h, t)
        self.assertIn("line 299", t)
        self.assertNotIn("line 99 ", t)
        self.assertNotIn("SECRET", t)
        self.assertNotIn("10.0.0.", t)


class ErrorText(unittest.TestCase):
    def test_count_and_first_seen_from_the_whole_group(self):
        """Count and first seen cover every report, not only the 5 newest."""
        import settings as S
        import telemetry as T
        db = os.path.join(tempfile.mkdtemp(), "t.db")
        for p in (mock.patch.object(S, "DB_PATH", db), mock.patch.object(T, "_ready", False),
                  mock.patch.object(T, "_counts", {}), mock.patch.object(T, "_pruned", 9e18),
                  mock.patch.object(T, "errors_on", lambda: True), mock.patch.object(T, "usage_on", lambda: False)):
            p.start()
            self.addCleanup(p.stop)
        day = 86400
        start = 1_793_000_000.0
        for i in range(12):
            T.error("server", "Plex answered 500", account=str(i % 3 + 1), ts=start + i * day)
        fp = T.fingerprint("server", "Plex answered 500")
        t = D.error_text(fp, owner_ids=("1",))
        self.assertIn(f"Seen: 12 time(s), last {D._when(start + 11 * day)}, first {D._when(start)}", t)
        self.assertIn("Who: owner, user 1, user 2", t)


@unittest.skipUnless(HAVE_HTTPX, "httpx not installed")
class Routes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = setup_app(cls.tmp.name)
        cls.cl = TestClient(cls.app.app, base_url="https://testserver")

    @classmethod
    def tearDownClass(cls):
        cls.app.IW._worker.stop()
        cls.tmp.cleanup()

    def test_file_download(self):
        r = self.cl.get("/api/admin/diagnostics")
        self.assertEqual(r.status_code, 200)
        self.assertIn("attachment", r.headers["content-disposition"])
        self.assertIn("# Media Clips diagnostics", r.text)

    def test_one_error(self):
        rows = [{"account": "222", "ts": 1.0e9, "source_label": "Export", "message": "ffmpeg failed from 10.1.2.3",
                 "screen": "clip", "user_agent": "Firefox", "detail": {"file": "/x/a.mkv"}, "trail": []}]
        with mock.patch.object(D.T, "problem", return_value=rows):
            r = self.cl.get("/api/admin/diagnostics/error/0123456789ab")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Who: user 1", r.text)
        self.assertNotIn("10.1.2.3", r.text)
        self.assertNotIn("222", r.text)
        with mock.patch.object(D.T, "problem", return_value=[]):
            self.assertEqual(self.cl.get("/api/admin/diagnostics/error/0123456789ab").status_code, 404)


if __name__ == "__main__":
    unittest.main()
