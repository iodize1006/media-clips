"""Tautulli missing or misconfigured: each way it can go wrong
gets its own plain message and reason, and users never see the URL or .env."""
import http.server
import json
import threading
import unittest
import urllib.parse
from unittest import mock

import clipper as c
import servers as MS  # noqa: E402
from servers import config as CFG  # noqa: E402


class Fake(http.server.BaseHTTPRequestHandler):
    mode = "ok"

    def log_message(self, *a):
        pass

    def do_GET(self):
        if Fake.mode == "404":
            self.send_response(404); self.end_headers(); return
        if Fake.mode == "html":
            self.send_response(200); self.end_headers()
            self.wfile.write(b"<html>not tautulli</html>"); return
        if Fake.mode == "html400":           # another service that rejects the request
            self.send_response(400); self.end_headers()
            self.wfile.write(b"<html>Bad Request</html>"); return
        cmd = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("cmd", [""])[0]
        # As Tautulli's api2.py answers: an error result goes out with a 4xx
        # status (401 for the key, 400 for a failed command) and the JSON body.
        if Fake.mode == "badkey":
            code, body = 401, {"result": "error", "message": "Invalid apikey", "data": {}}
        elif cmd == "get_users":
            code, body = 200, {"result": "success", "message": None, "data": [{"user_id": 42, "username": "alex"}]}
        else:
            code, body = 400, {"result": "error", "message": "Unknown command", "data": {}}
        self.send_response(code); self.end_headers()
        self.wfile.write(json.dumps({"response": body}).encode())


class TautulliErrors(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.HTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        Fake.mode = "ok"
        server = mock.patch.multiple(CFG, TAUTULLI_URL=self.url, TAUTULLI_API_KEY="k")
        server.start()
        self.addCleanup(server.stop)
        self.p = mock.patch.object(c, "OWNER_PLEX_ID", "42")
        self.p.start()

    def tearDown(self):
        self.p.stop()

    def reason(self):
        with self.assertRaises(c.TautulliError) as cm:
            MS.tautulli.call("get_users")
        e = cm.exception
        self.assertIsInstance(e, c.ClipError)                 # still caught where ClipError is
        self.assertNotIn(self.url, e.public)                   # users never see the address
        self.assertEqual(e.public, "Play history unavailable")   # no "(Tautulli not responding)" for users
        self.assertNotIn(";", str(e))                          # admin copy: no semicolons
        return e.reason, str(e)

    def test_ok(self):
        self.assertIsNone(c.tautulli_check())

    def test_unset(self):
        with mock.patch.object(CFG, "TAUTULLI_API_KEY", ""):
            r, m = self.reason()
        self.assertEqual(r, "unset")
        self.assertIn("TAUTULLI_API_KEY", m)

    def test_unreachable(self):
        with mock.patch.object(CFG, "TAUTULLI_URL", "http://127.0.0.1:9"):
            r, m = self.reason()
        self.assertEqual(r, "unreachable")
        self.assertIn("Can't reach Tautulli at http://127.0.0.1:9", m)

    def test_not_tautulli(self):
        for mode in ("html", "404", "html400"):
            Fake.mode = mode
            self.assertEqual(self.reason()[0], "not_tautulli", mode)

    def test_bad_key(self):
        Fake.mode = "badkey"
        r, m = self.reason()
        self.assertEqual(r, "bad_key")
        self.assertIn("TAUTULLI_API_KEY", m)

    def test_failed_command_keeps_tautullis_message(self):
        # A 400 from Tautulli itself is its refusal, not a wrong address.
        with self.assertRaises(c.TautulliError) as cm:
            MS.tautulli.call("get_nothing")
        self.assertEqual(cm.exception.reason, "failed")
        self.assertIn("Unknown command", str(cm.exception))
        self.assertNotIn("TAUTULLI_URL", str(cm.exception))

    def test_user_id(self):
        with mock.patch.object(c, "OWNER_PLEX_ID", "7"):
            e = c.tautulli_check()
        self.assertEqual(e.reason, "bad_user")
        with mock.patch.object(c, "OWNER_PLEX_ID", ""):
            self.assertEqual(c.tautulli_check().reason, "unset")


class WithoutTautulli(unittest.TestCase):
    """Neither variable set: off, and nothing to warn about, unless the
    token isn't the owner's."""
    def setUp(self):
        p = mock.patch.multiple(CFG, TAUTULLI_URL="", TAUTULLI_API_KEY="", PLEX_TOKEN="t")
        p.start()
        self.addCleanup(p.stop)

    def check(self, answer):
        with mock.patch.object(MS.plex, "tv", side_effect=[answer]), mock.patch.object(c, "OWNER_PLEX_ID", "7"):
            return c.tautulli_check()

    def test_off_is_fine(self):
        self.assertFalse(MS.tracker())
        self.assertIsNone(self.check({"id": 7}))

    def test_someone_elses_token(self):
        e = self.check({"id": 8})
        self.assertEqual(e.reason, "bad_user")
        self.assertIn("account 8", str(e))
        self.assertNotIn("8", e.public)

    def test_plex_tv_not_answering_isnt_a_warning(self):
        for bad in (OSError("down"), {}, [], {"id": "x"}):
            self.assertIsNone(self.check(bad), bad)

    def test_half_set_up_is_still_wrong(self):
        with mock.patch.object(CFG, "TAUTULLI_URL", "http://t"):
            self.assertTrue(MS.tracker())
            self.assertEqual(c.tautulli_check().reason, "unset")

    def test_the_two_variables(self):
        import importlib.util
        import os
        def read(**env):
            with mock.patch.dict(os.environ, {"TAUTULLI_URL": "", "TAUTULLI_API_KEY": "", **env}):
                spec = importlib.util.spec_from_file_location("cfg_try", CFG.__file__)
                m = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(m)
            return m.TAUTULLI_URL, m.TAUTULLI_API_KEY
        self.assertEqual(read(), ("", ""))
        self.assertEqual(read(TAUTULLI_API_KEY="k"), ("http://tautulli:8181", "k"))       # as in 1.0
        self.assertEqual(read(TAUTULLI_URL="http://t:1/"), ("http://t:1", ""))
        self.assertEqual(read(TAUTULLI_URL="http://t:1", TAUTULLI_API_KEY="k"), ("http://t:1", "k"))

    def test_the_start_log(self):
        from web import indexwork as IW
        with mock.patch.object(c, "tautulli_check", lambda: None), self.assertLogs("uvicorn.error", "INFO") as lg:
            IW._tautulli_startup_check(sleep=lambda s: self.fail("waited"))
        self.assertEqual([r.levelname for r in lg.records], ["INFO"])


class OwnerWarningAtStart(unittest.TestCase):
    """The start-up check: one warning when OWNER_PLEX_ID isn't one of
    Tautulli's users, never a stop; tried again while Tautulli is still
    starting, then given up quietly."""

    def run_check(self, answers):
        from web import indexwork as IW
        answers, waits = list(answers), []
        with mock.patch.object(c, "tautulli_check", lambda: answers.pop(0)), \
                mock.patch.object(c, "unmounted_folders", lambda: []), \
                mock.patch.object(c, "OWNER_PLEX_ID", "12345"), \
                self.assertLogs("uvicorn.error", "INFO") as lg:
            IW._tautulli_startup_check(sleep=waits.append)
        self.assertEqual(answers, [], "asked no more often than needed")
        return lg.output, waits

    def test_owner_among_the_users(self):
        out, waits = self.run_check([None])
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].startswith("INFO:uvicorn.error:tautulli: ok"))
        self.assertEqual(waits, [])

    def test_owner_not_a_user_warns_once(self):
        out, _ = self.run_check([c.TautulliError("x", "bad_user")])
        self.assertEqual(out, ["WARNING:uvicorn.error:OWNER_PLEX_ID 12345 isn't a user on this Tautulli. Nobody will "
                               "have /admin until it's the server owner's Plex account ID (open yourself in Tautulli → "
                               "Users; the number after user_id= in the address)."])

    def test_tautulli_still_starting_then_up(self):
        down = c.TautulliError("Can't reach Tautulli.", "unreachable")
        out, waits = self.run_check([down, down, c.TautulliError("x", "bad_user")])
        self.assertEqual(waits, [30, 30])
        self.assertEqual([x.split(":")[0] for x in out], ["ERROR", "WARNING"])     # down said once, then the warning

    def test_tautulli_never_answers_gives_up_quietly(self):
        from web import indexwork as IW
        down = c.TautulliError("Can't reach Tautulli.", "unreachable")
        out, waits = self.run_check([down] * IW.STARTUP_TRIES)
        self.assertEqual(len(waits), IW.STARTUP_TRIES - 1)
        self.assertEqual([x.split(":")[0] for x in out], ["ERROR", "INFO"])
        self.assertNotIn("isn't a user", " ".join(out))


class SubtitleFormatPublic(unittest.TestCase):
    """A subtitle format that can't be burned in: users get a plain message,
    without the codec's name."""

    def test_unsupported_format(self):
        from types import SimpleNamespace
        it = SimpleNamespace(sd={}, unclippable=None, duration=100, size=(1280, 720),
                             part={"streams": [{"type": "1", "id": 1},
                                               {"type": "3", "id": 3, "subtitle_language_code": "eng",
                                                "subtitle_codec": "dvb_teletext", "selected": "0"}]})
        with self.assertRaises(c.ClipError) as cm:
            c.plan(it, 1, 5, sub_id=3)
        self.assertIn("dvb_teletext", str(cm.exception))                # the owner's detail
        self.assertNotIn("teletext", cm.exception.public)
        self.assertTrue(cm.exception.public.startswith("This subtitle track can't be burned in"))


if __name__ == "__main__":
    unittest.main()
