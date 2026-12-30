"""Tests for the Done screen's server side: size limits and Make smaller
(smaller.py, POST /api/jobs/{id}/smaller, the larger copy swapped out once
the smaller one is done), and the typed download name.
Run: python3 tools/run_tests.py test_smaller"""
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import smaller as SM
from test_search_api import HAVE_HTTPX, setup_app

H = {"X-Media-Clips": "1"}


class Options(unittest.TestCase):
    def test_not_offered_up_to_20_mb(self):
        self.assertEqual(SM.options(20_000_000, 22, 720), [])
        self.assertEqual(SM.options(6_000_000, 22, 720), [])
        self.assertEqual(SM.options(None, 22, 720), [])

    def test_amber_clip(self):
        o = SM.options(24_600_000, 22, 720)
        self.assertEqual([x["name"] for x in o], ["Discord", "MMS"])     # biggest first; RCS isn't smaller
        self.assertEqual([x["height"] for x in o], [720, 480])           # never above the clip's own 720p
        self.assertTrue(all(x["fits"] for x in o))
        self.assertEqual(o[0]["est"], 19_000_000)

    def test_long_clip_greys_what_cannot_fit(self):
        o = {x["name"]: x for x in SM.options(142_000_000, 180, 1080)}
        self.assertEqual((o["RCS"]["height"], o["Discord"]["height"]), (1080, 480))
        self.assertFalse(o["MMS"]["fits"])
        self.assertIsNone(o["MMS"]["height"])

    def test_budget_lands_under_the_limit(self):
        for target, secs in [(20_000_000, 22), (3_500_000, 22), (20_000_000, 180), (100_000_000, 600)]:
            v, a = SM.budget(target, secs)
            self.assertLess((v + a) * 1000 / 8 * secs, target * SM.MARGIN)


@unittest.skipUnless(HAVE_HTTPX, "httpx not installed")
class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = setup_app(cls.tmp.name)
        cls.cl = TestClient(cls.app.app, base_url="https://testserver")
        cls.me = str(cls.app.c.OWNER_PLEX_ID)

    @classmethod
    def tearDownClass(cls):
        cls.app.IW._worker.stop()
        cls.tmp.cleanup()

    def setUp(self):
        self.app.JB._jobs.jobs.clear()
        self.app.JB._jobs.pending.clear()
        self.app.app.dependency_overrides[self.app.AC.account] = lambda: self.me
        self.addCleanup(self.app.app.dependency_overrides.pop, self.app.AC.account, None)

    def file(self, name, size):
        path = os.path.join(self.tmp.name, name)
        with open(path, "wb") as f:
            f.truncate(size)
        return path

    def done(self, jid, path, **meta):
        m = {"owner": self.me, "dest": "share", "format": "mp4", "start": 100.0, "end": 122.0, "height": 720,
             "sub_id": None, "audio_index": 1, "attrib": None, "saved": "2024-11-16T10:00:00-07:00",
             "back": "lib/700", **meta}
        self.app.JB._jobs.jobs[jid] = {"plan": None, "meta": m, "state": "done", "final": path, "kept": None,
                                    "progress": 1.0, "error": None, "created": 0, "proc": None, "cancel": False}

    def test_download_name(self):
        dn = self.app.ACL.download_name
        self.assertEqual(dn("", "a b.mp4"), "a b.mp4")
        self.assertEqual(dn("Mara pier", "a.mp4"), "Mara pier.mp4")
        self.assertEqual(dn("Mara pier.MP4", "a.mp4"), "Mara pier.mp4")
        self.assertEqual(dn("../../etc/pass:wd", "a.mp4"), "etc pass wd.mp4")
        self.assertEqual(dn("  . ", "a.gif"), "a.gif")
        self.assertEqual(len(dn("x" * 400, "a.mp4")), 154)

    def test_refused(self):
        self.done("small", self.file("small.mp4", 5_000_000))
        r = self.cl.post("/api/jobs/small/smaller", json={"target": 3_500_000}, headers=H)
        self.assertEqual(r.status_code, 400)
        self.done("gif", self.file("big.gif", 30_000_000), format="gif")
        r = self.cl.post("/api/jobs/gif/smaller", json={"target": 20_000_000}, headers=H)
        self.assertEqual(r.status_code, 400)
        self.done("long", self.file("long.mp4", 142_000_000), end=280.0)
        r = self.cl.post("/api/jobs/long/smaller", json={"target": 3_500_000}, headers=H)
        self.assertEqual(r.status_code, 400)
        self.assertIn("can't be made that small", r.json()["error"])

    def test_queues_a_budgeted_copy(self):
        self.done("big", self.file("big.mp4", 24_600_000))
        got = {}

        def plan(item, start, end, **kw):
            got.update(kw, start=start, end=end)
            return SimpleNamespace()
        with mock.patch.object(self.app.ACL, "_source_item", return_value=SimpleNamespace()), \
                mock.patch.object(self.app.c, "plan", side_effect=plan), \
                mock.patch.object(self.app.JB, "_meta", return_value={"owner": self.me, "dest": "share"}), \
                mock.patch.object(self.app.JB._jobs, "submit", return_value={"id": "new"}) as sub:
            r = self.cl.post("/api/jobs/big/smaller", json={"target": 3_500_000}, headers=H)
        self.assertEqual(r.status_code, 202, r.text)
        self.assertEqual((got["height"], got["dest"], got["start"], got["end"]), (480, "share", 100.0, 122.0))
        self.assertTrue(got["kbps"] > 0)
        self.assertIn(got["akbps"], (96, 128))
        self.assertEqual(sub.call_args[0][1]["replaces"], "big")

    def test_view_offers_and_limits(self):
        self.done("big", self.file("big.mp4", 24_600_000), title="X", show="X", label="", poster="",
                  target="/x.mp4", share_text="X · S01E06 · 1:40", res="720p")
        v = self.app.JB._jobs.view("big")
        self.assertEqual([o["name"] for o in v["smaller"]], ["Discord", "MMS"])
        self.assertEqual([x["name"] for x in v["limits"]], ["MMS", "Discord", "RCS"])
        self.assertEqual((v["share_text"], v["res"]), ("X · S01E06 · 1:40–2:02", "720p"))

    def test_the_text_row_has_the_whole_stretch(self):
        t = lambda text, a, b: self.app.JB._text_row({"share_text": text, "title": "X", "start": a, "end": b})
        self.assertEqual(t("X · S1 E6 · 1:40", 100.4, 118.9), "X · S1 E6 · 1:40–1:58")
        self.assertEqual(t("X · S1 E6 · 1:40", 100.1, 100.6), "X · S1 E6 · 1:40")      # under a second
        self.assertEqual(t("X · S1 E6", 100.4, 118.9), "X · S1 E6")                    # a line without the time
        self.assertEqual(t(None, 100.4, 118.9), "X")

    def test_done_replaces_the_old_copy_and_takes_its_name(self):
        old = self.file("Show - S01E06 - 1m40s.mp4", 24_600_000)
        new = self.file("Show - S01E06 - 1m40s_2.mp4", 3_000_000)
        self.done("old", old)
        self.app.JB._jobs.jobs["old"]["kept"] = "vault1"
        self.done("new", new, replaces="old")
        with mock.patch.object(self.app.JB._jobs, "save"):
            self.app.JB._jobs._replace("new", self.app.JB._jobs.jobs["new"])
        self.assertNotIn("old", self.app.JB._jobs.jobs)
        self.assertEqual(self.app.JB._jobs.jobs["new"]["final"], old)
        self.assertEqual(os.path.getsize(old), 3_000_000)
        self.assertFalse(os.path.exists(new))
        self.assertEqual(self.app.JB._jobs.jobs["new"]["kept"], "vault1")

    def test_replace_keeps_the_clock_and_moves_the_keep(self):
        old = self.file("Clock - 1m40s.mp4", 24_600_000)
        new = self.file("Clock - 1m40s_2.mp4", 3_000_000)
        os.utime(old, (1_000_000, 1_000_000))
        self.done("old2", old)
        self.done("vault2", self.file("vault.mp4", 1), dest="vault", kept_from="old2")
        self.app.JB._jobs.jobs["old2"]["kept"] = "vault2"
        self.done("new2", new, replaces="old2")
        with mock.patch.object(self.app.JB._jobs, "save"):
            self.app.JB._jobs._replace("new2", self.app.JB._jobs.jobs["new2"])
        self.assertEqual(os.path.getmtime(old), 1_000_000)          # no extra time on the server
        self.assertEqual(self.app.JB._jobs.jobs["vault2"]["meta"]["kept_from"], "new2")

    def test_adjusted_clip_replaces_the_one_it_came_from(self):
        # Adjust clip: the original clip goes once the adjusted one is done;
        # the adjusted one keeps its own name and clock, and gets no In vault
        # mark from the original.
        old = self.file("Show - S01E06 - 1m40s.mp4", 24_600_000)
        new = self.file("Show - S01E06 - 1m45s.mp4", 3_000_000)
        os.utime(old, (1_000_000, 1_000_000))
        self.done("oldA", old)
        self.app.JB._jobs.jobs["oldA"]["kept"] = "vaultA"
        self.done("newA", new, replaces="oldA", replaces_as="adjust")
        with mock.patch.object(self.app.JB._jobs, "save"):
            self.app.JB._jobs._replace("newA", self.app.JB._jobs.jobs["newA"])
        self.assertNotIn("oldA", self.app.JB._jobs.jobs)
        self.assertFalse(os.path.exists(old))
        self.assertEqual(self.app.JB._jobs.jobs["newA"]["final"], new)
        self.assertNotEqual(os.path.getmtime(new), 1_000_000)
        self.assertIsNone(self.app.JB._jobs.jobs["newA"]["kept"])

    def test_export_names_the_clip_it_replaces(self):
        self.done("a1", self.file("mine.mp4", 5_000_000))
        self.done("b2", self.file("theirs.mp4", 5_000_000), owner="someone-else")
        self.done("c3", self.file("v.mp4", 5_000_000), dest="vault")

        def post(replaces):
            # sd: the viewing's details; an export that names no subtitle track reads it to pick the
            # default track. {} = watched without subtitles.
            with mock.patch.object(self.app.PX, "_get_item", return_value=SimpleNamespace(sd={})), \
                    mock.patch.object(self.app.c, "plan", return_value=SimpleNamespace()), \
                    mock.patch.object(self.app.JB, "_meta", return_value={"owner": self.me, "dest": "share"}), \
                    mock.patch.object(self.app.JB._jobs, "submit", return_value={"id": "new"}) as sub:
                r = self.cl.post("/api/clips", json={"library_key": 700, "start": 100, "end": 110, "vault": False,
                                                     "replaces": replaces}, headers=H)
            self.assertEqual(r.status_code, 202, r.text)
            return sub.call_args[0][1]
        m = post("a1")
        self.assertEqual((m["replaces"], m["replaces_as"]), ("a1", "adjust"))
        for other in ("b2", "c3", "d4"):          # someone else's, a vault clip, gone: just a new clip
            self.assertNotIn("replaces", post(other))

    def test_one_make_smaller_at_a_time(self):
        plan = SimpleNamespace(start=0, end=10, dest="share", item=SimpleNamespace(tag_title="X"))
        meta = {"owner": self.me, "dest": "share", "replaces": "big"}
        with mock.patch.object(self.app.CM.log, "info"), mock.patch.object(self.app.JB._jobs, "view", return_value={}):
            self.app.JB._jobs.submit(plan, dict(meta))
            with self.assertRaises(self.app.c.ClipError) as e:
                self.app.JB._jobs.submit(plan, dict(meta))
        self.assertEqual(e.exception.status, 429)

    def test_ceiling_is_the_picture(self):
        self.assertEqual(self.app.JB._max_h({"height": 1080, "res": "720p"}), 720)
        self.assertEqual(self.app.JB._max_h({"height": 720, "res": None}), 720)


class SizeCheck(unittest.TestCase):
    """Make smaller's file is checked against its limit after the encode."""

    def run_with(self, sizes):
        # The fake encode names its file as the real one does (unique_path) and
        # writes it, so a copy left behind would show.
        import os
        import tempfile
        import clipper as c
        d = tempfile.mkdtemp()
        p = mock.Mock(size_cap=3_500_000, kbps=8561, fmt="mp4", target=os.path.join(d, "clip.mp4"))
        calls, it = [], iter(sizes)
        def fake(p_, *a):
            calls.append(p_.kbps)
            final = c.unique_path(p_.target)
            with open(final, "wb") as f:
                f.write(b"x" * next(it))
            return final, ""
        with mock.patch.object(c, "_encode", side_effect=fake):
            final, _ = c.encode(p)
        self.files = sorted(os.listdir(d))
        self.final = os.path.basename(final)
        return calls

    def test_over_the_limit_encodes_once_more_at_a_lower_bitrate(self):
        calls = self.run_with([3_820_000, 3_300_000])
        self.assertEqual(len(calls), 2)
        self.assertEqual((self.files, self.final), (["clip.mp4"], "clip.mp4"))   # no too-big copy left
        self.assertLess(calls[1], calls[0] * 3_500_000 / 3_820_000)

    def test_under_the_limit_once(self):
        self.assertEqual(len(self.run_with([3_300_000])), 1)


if __name__ == "__main__":
    unittest.main()
