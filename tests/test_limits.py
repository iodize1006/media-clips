"""Tests for friends' limits (limits.py), their enforcement on Export, and
/admin's Users routes. Run: python3 tools/run_tests.py test_limits"""
import os
import tempfile
import time
import unittest
from unittest import mock

from test_search_api import HAVE_HTTPX, setup_app
import servers as MS  # noqa: E402

H = {"X-Media-Clips": "1"}
FRIEND = "222"


@unittest.skipUnless(HAVE_HTTPX, "httpx not installed")
class Limits(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = setup_app(cls.tmp.name)
        import auth as AU
        import clipper as c
        import settings as S
        cls.AU, cls.S, cls.c = AU, S, c
        S.DB_PATH = os.path.join(cls.tmp.name, "s.db")      # fresh even after other modules' tests
        S._vals = None
        cls._old_db = (AU.DB_PATH, AU._ready, c.OWNER_PLEX_ID)
        cls._old_clips = c.CLIPS
        c.CLIPS = os.path.join(cls.tmp.name, "clips")       # the vault mounted (it is optional)
        os.makedirs(c.CLIPS)
        c.OWNER_PLEX_ID = "1"
        AU.DB_PATH = S.DB_PATH
        AU._ready = False
        con = AU._connect()
        now = time.time()
        con.execute("INSERT OR REPLACE INTO users (plex_id, username, first_seen, last_seen) VALUES (?, 'sam', ?, ?)",
                    (FRIEND, now, now))
        con.execute("INSERT OR REPLACE INTO users (plex_id, username, first_seen, last_seen) VALUES ('1', 'alex', ?, ?)",
                    (now, now))
        con.commit()
        con.close()
        cls.cl = TestClient(cls.app.app, base_url="https://testserver")

    @classmethod
    def tearDownClass(cls):
        cls.app.IW._worker.stop()
        cls.AU.DB_PATH, cls.AU._ready, cls.c.OWNER_PLEX_ID = cls._old_db
        cls.c.CLIPS = cls._old_clips
        cls.tmp.cleanup()

    def setUp(self):
        self.AU.update_user(FRIEND, blocked=False, limits={k: None for k in self.AU.LIMIT_KEYS})
        self.app.JB._jobs.jobs.clear()

    def as_(self, acct):
        self.app.app.dependency_overrides[self.app.AC.account] = lambda: acct
        self.addCleanup(self.app.app.dependency_overrides.pop, self.app.AC.account, None)

    def clip(self, start=0, end=60, height=720):
        return self.cl.post("/api/clips", json={"library_key": 700, "start": start, "end": end, "height": height,
                                                "vault": False, "confirmed": True}, headers=H)

    def test_no_clips_mounted_is_no_vault(self):
        """No /clips folder, no vault, for the owner too; a vault export or Keep in vault is refused plainly."""
        import unittest.mock as um
        import limits as LM
        with um.patch.object(self.c, "CLIPS", os.path.join(self.tmp.name, "nowhere")):
            self.assertFalse(LM.effective("1")["vault"])
            self.as_("1")
            r = self.cl.post("/api/clips", json={"library_key": 700, "start": 0, "end": 10, "height": 720,
                                                 "vault": True, "confirmed": True}, headers=H)
            self.assertEqual(r.status_code, 409, r.text)
            self.assertIn("no /clips folder", r.json()["error"])
            r = self.cl.post("/api/jobs/nope/keep", headers=H)
            self.assertEqual(r.status_code, 409, r.text)
        self.assertTrue(LM.effective("1")["vault"])

    def test_defaults(self):
        import limits as LM
        L = LM.effective(FRIEND)
        self.assertEqual((L["max_height"], L["max_clip_seconds"], L["confirm_above_seconds"], L["max_jobs"], L["vault"]),
                         (720, 180, 90, 1, False))
        A = LM.effective("1")
        self.assertTrue(A["admin"] and A["vault"])
        self.assertEqual((A["max_height"], A["max_jobs"], A["max_clip_seconds"], A["confirm_above_seconds"]),
                         (2160, 0, 0, 0))

    def test_overrides_and_snapping(self):
        import limits as LM
        self.AU.update_user(FRIEND, limits={"max_height": 1080, "max_clip_seconds": 600})
        L = LM.effective(FRIEND)
        self.assertEqual((L["max_height"], L["max_clip_seconds"]), (1080, 600))
        self.assertEqual(LM.snap_height(900), 720)
        self.assertEqual(LM.snap_height(100), 480)

    def test_owner_test_limits_only_for_the_owner(self):
        # The Dev panel's Test limits.
        import limits as LM
        t = {"max_clip_seconds": 30, "confirm_above_seconds": 20}
        A = LM.effective("1", t)
        self.assertEqual((A["max_clip_seconds"], A["confirm_above_seconds"]), (30, 20))
        F = LM.effective(FRIEND, t)
        self.assertEqual((F["max_clip_seconds"], F["confirm_above_seconds"]), (180, 90))

    def test_owner_test_limits_on_export(self):
        self.as_("1")
        body = {"library_key": 700, "start": 0, "end": 40, "height": 1080, "vault": False}
        with mock.patch.object(self.app.PX, "_get_item", side_effect=AssertionError("limits first")):
            r = self.cl.post("/api/clips", json={**body, "confirmed": True, "test_max_seconds": 30}, headers=H)
            self.assertEqual(r.status_code, 403)
            self.assertIn("limited to 0:30", r.json()["error"])
        # The confirm: past the limits check, so the item is opened (stubbed).
        item = mock.Mock(src="/x.mkv")
        with mock.patch.object(self.app.PX, "_get_item", return_value=item):
            r = self.cl.post("/api/clips", json={**body, "test_confirm_seconds": 20}, headers=H)
        self.assertEqual(r.status_code, 409)
        self.assertIn("long clip", r.json()["confirm"])

    def test_friend_cannot_send_test_limits_to_lift_theirs(self):
        self.as_(FRIEND)
        with mock.patch.object(self.app.PX, "_get_item", side_effect=AssertionError("limits first")):
            r = self.cl.post("/api/clips", json={"library_key": 700, "start": 0, "end": 181, "height": 720,
                                                 "vault": False, "confirmed": True, "test_max_seconds": 0}, headers=H)
        self.assertEqual(r.status_code, 403)

    def test_friend_cannot_keep_in_vault(self):
        self.as_(FRIEND)
        with mock.patch.object(self.app.PX, "_get_item", side_effect=AssertionError("refused first")):
            r = self.cl.post("/api/clips", json={"library_key": 700, "start": 0, "end": 10, "height": 720,
                                                 "vault": True, "confirmed": True}, headers=H)
        self.assertEqual(r.status_code, 403)
        self.assertIn("Only temporary clips", r.json()["error"])

    def test_export_refused_over_limits(self):
        self.as_(FRIEND)
        with mock.patch.object(self.app.PX, "_get_item", side_effect=AssertionError("limits first")):
            r = self.clip(end=181)
            self.assertEqual(r.status_code, 403)
            self.assertIn("limited to 3:00", r.json()["error"])
            r = self.clip(height=1080)
            self.assertEqual(r.status_code, 403)
            self.assertIn("720p", r.json()["error"])

    def test_one_job_at_a_time(self):
        self.as_(FRIEND)
        self.app.JB._jobs.jobs["x"] = {"state": "encoding", "meta": {"owner": FRIEND}}
        with mock.patch.object(self.app.PX, "_get_item", side_effect=AssertionError("limits first")):
            r = self.clip()
        self.assertEqual(r.status_code, 429)
        self.assertIn("Wait for your current export", r.json()["error"])
        # Someone else's job doesn't count against them.
        self.app.JB._jobs.jobs["x"]["meta"]["owner"] = "333"
        with mock.patch.object(self.app.PX, "_get_item", side_effect=RuntimeError("got past the limits")):
            with self.assertRaises(RuntimeError):
                self.clip()

    def test_held_clip_cap(self):
        self.as_(FRIEND)
        with tempfile.NamedTemporaryFile(dir=self.tmp.name, suffix=".mp4", delete=False) as f:
            on_disk = f.name
        jobs = self.app.JB._jobs.jobs
        jobs["a"] = {"state": "done", "final": on_disk, "meta": {"owner": FRIEND, "dest": "share"}}
        jobs["b"] = {"state": "done", "final": on_disk, "meta": {"owner": FRIEND, "dest": "share"}}
        jobs["gone"] = {"state": "done", "final": on_disk + ".missing", "meta": {"owner": FRIEND, "dest": "share"}}
        jobs["v"] = {"state": "done", "final": on_disk, "meta": {"owner": FRIEND, "dest": "vault"}}
        jobs["o"] = {"state": "done", "final": on_disk, "meta": {"owner": "333", "dest": "share"}}
        self.assertEqual(self.app.JB._jobs.held(FRIEND), 2)        # expired, vault and others' don't count
        with mock.patch.object(self.S, "get", side_effect=lambda k, _g=self.S.get: 2 if k == "default_max_temp_clips" else _g(k)):
            with mock.patch.object(self.app.PX, "_get_item", side_effect=AssertionError("limits first")):
                r = self.clip()
            self.assertEqual(r.status_code, 429)
            # No "delete one": users don't manage their temporary clips.
            msg = r.json()["error"]
            self.assertTrue(msg.startswith("Temporary clip limit reached (2). The oldest expires in "), msg)
            self.assertNotIn("Delete", msg)
        with mock.patch.object(self.S, "get", side_effect=lambda k, _g=self.S.get: 3 if k == "default_max_temp_clips" else _g(k)):
            with mock.patch.object(self.app.PX, "_get_item", side_effect=RuntimeError("got past the limits")):
                with self.assertRaises(RuntimeError):
                    self.clip()
            # An export in progress counts too (it becomes a held clip).
            jobs["q"] = {"state": "queued", "meta": {"owner": FRIEND, "dest": "share"}}
            self.assertEqual(self.app.JB._jobs.held(FRIEND), 3)

    def test_room_expired_clip_frees_its_slot_and_open_says_so(self):
        # The Clip screen learns the cap at open (drafts too),
        # and a clip past its expiry stops counting before the sweeper runs.
        import os, time
        self.as_(FRIEND)
        jobs = self.app.JB._jobs.jobs
        files = []
        for age in (1, 2, 30):          # hours old
            with tempfile.NamedTemporaryFile(dir=self.tmp.name, suffix=".mp4", delete=False) as f:
                files.append(f.name)
            t = time.time() - age * 3600
            os.utime(f.name, (t, t))
            jobs[f"h{age}"] = {"state": "done", "final": f.name, "meta": {"owner": FRIEND, "dest": "share"}}
        with mock.patch.object(self.S, "get", side_effect=lambda k, _g=self.S.get: 24 if k == "temp_clip_expiry_hours" else _g(k)):
            n, nxt = self.app.JB._jobs.room(FRIEND)
            self.assertEqual(n, 2)                                   # 30 h old: past 24 h, not counted
            self.assertAlmostEqual(nxt, os.path.getmtime(files[1]) + 24 * 3600, delta=1)   # the oldest held
            with mock.patch.object(self.S, "get", side_effect=lambda k, _g=self.S.get: 2 if k == "default_max_temp_clips"
                               else 24 if k == "temp_clip_expiry_hours" else _g(k)):
                r = self.cl.get("/api/clips/room", headers=H).json()
                self.assertEqual((r["full"], r["held"], r["max_temp_clips"]), (True, 2, 2))
                self.assertEqual(r["held_text"], "Temporary clip limit reached (2). The oldest expires in 21 h.")   # whole hours left, rounded down (the page's fmtLeft)
            with mock.patch.object(self.S, "get", side_effect=lambda k, _g=self.S.get: 3 if k == "default_max_temp_clips"
                               else 24 if k == "temp_clip_expiry_hours" else _g(k)):
                r = self.cl.get("/api/clips/room", headers=H).json()
                self.assertEqual((r["full"], r["held_text"]), (False, None))
        for k in ("h1", "h2", "h30"):
            jobs.pop(k, None)

    def test_held_text(self):
        import time
        import limits as LM
        self.assertEqual(LM.held_text(3), "Temporary clip limit reached (3).")
        self.assertEqual(LM.held_text(3, time.time() + 600), "Temporary clip limit reached (3). The oldest expires in 9 min.")

    def test_held_cap_is_atomic(self):
        from types import SimpleNamespace
        plan = SimpleNamespace(start=0, end=10, dest="share", item=SimpleNamespace(tag_title="X"))
        meta = {"owner": FRIEND, "dest": "share"}
        with mock.patch.object(self.app.CM.log, "info"), mock.patch.object(self.app.JB._jobs, "view", return_value={}):
            self.app.JB._jobs.submit(plan, dict(meta), held_cap=2)
            self.app.JB._jobs.submit(plan, dict(meta), held_cap=2)
            with self.assertRaises(self.app.c.ClipError) as e:
                self.app.JB._jobs.submit(plan, dict(meta), held_cap=2)
        self.assertEqual(e.exception.status, 429)
        self.app.JB._jobs.pending.clear()

    def test_admin_unlimited(self):
        self.as_("1")
        self.app.JB._jobs.jobs["x"] = {"state": "queued", "meta": {"owner": "1"}}
        with mock.patch.object(self.app.PX, "_get_item", side_effect=RuntimeError("got past the limits")):
            with self.assertRaises(RuntimeError):
                self.clip(end=3000, height=2160)

    def test_admin_users_routes(self):
        d = self.cl.get("/api/admin/users").json()
        sam = next(u for u in d["users"] if u["id"] == FRIEND)
        self.assertEqual(sam["effective"]["max_height"], 720)
        self.assertEqual(d["defaults"]["max_jobs"], 1)
        d = self.cl.put(f"/api/admin/users/{FRIEND}", json={"limits": {"max_height": 1080}}, headers=H).json()
        self.assertEqual(next(u for u in d["users"] if u["id"] == FRIEND)["effective"]["max_height"], 1080)
        d = self.cl.put(f"/api/admin/users/{FRIEND}", json={"clear": ["max_height"]}, headers=H).json()
        self.assertEqual(next(u for u in d["users"] if u["id"] == FRIEND)["effective"]["max_height"], 720)
        r = self.cl.put(f"/api/admin/users/{FRIEND}", json={"limits": {"max_height": 900}}, headers=H)
        self.assertEqual(r.status_code, 422)
        r = self.cl.put("/api/admin/users/1", json={"blocked": True}, headers=H)
        self.assertEqual(r.status_code, 400)
        d = self.cl.put(f"/api/admin/users/{FRIEND}", json={"blocked": True}, headers=H).json()
        self.assertTrue(next(u for u in d["users"] if u["id"] == FRIEND)["blocked"])
        r = self.cl.put("/api/admin/users/999", json={"blocked": True}, headers=H)
        self.assertEqual(r.status_code, 404)

    # ----- The owner's limits -----

    def owner_reset(self):
        self.AU.update_user("1", reset=True)
        self.S.update({"apply_to_owner": None})
        self.addCleanup(self.AU.update_user, "1", reset=True)
        self.addCleanup(self.S.update, {"apply_to_owner": None})

    def test_owner_apply_to_owner(self):
        import limits as LM
        self.owner_reset()
        self.assertIsNone(LM.effective("1")["source"])
        self.S.update({"apply_to_owner": 1})
        A = LM.effective("1")
        self.assertEqual((A["source"], A["max_height"], A["max_clip_seconds"], A["confirm_above_seconds"]),
                         ("default", 720, 180, 90))
        # The temporary-clip cap too (the switch says "default limits");
        # never the job cap; the vault stays.
        self.assertEqual((A["max_jobs"], A["max_temp_clips"], A["vault"]), (0, 10, True))
        self.S.update({"apply_to_owner": 0})
        self.assertEqual(LM.effective("1")["max_temp_clips"], 0)                         # Off: no cap

    def test_owner_own_limits_win(self):
        import limits as LM
        self.owner_reset()
        d = self.cl.put("/api/admin/users/1", json={"limits": {"max_clip_seconds": 0, "confirm_above_seconds": 120}},
                        headers=H).json()
        self.assertEqual(d["owner"]["source"], "own")
        A = LM.effective("1")
        self.assertEqual((A["max_clip_seconds"], A["confirm_above_seconds"], A["max_height"]), (0, 120, 2160))   # unset: no limit
        self.assertEqual(A["max_temp_clips"], 0)                                          # unset: no cap
        r = self.cl.put("/api/admin/users/1", json={"limits": {"max_temp_clips": 3}}, headers=H)
        self.assertEqual(r.status_code, 200)                   # an own cap for the owner
        self.assertEqual(LM.effective("1")["max_temp_clips"], 3)
        with self.assertRaises(self.c.ClipError) as e:
            LM.check("1", 10, 720, 0, held=3)
        self.assertEqual(e.exception.status, 429)
        d = self.cl.put("/api/admin/users/1", json={"reset": True}, headers=H).json()
        self.assertIsNone(d["owner"]["source"])

    def test_owner_one_own_limit_leaves_the_rest_unlimited(self):
        # One own limit doesn't pull in the defaults for the others.
        import limits as LM
        self.owner_reset()
        self.AU.update_user("1", limits={"max_height": 1080})
        A = LM.effective("1")
        self.assertEqual((A["max_height"], A["max_clip_seconds"], A["confirm_above_seconds"]), (1080, 0, 0))
        self.S.update({"apply_to_owner": 1})                  # with Apply to owner, the rest are the defaults
        A = LM.effective("1")
        self.assertEqual((A["max_height"], A["max_clip_seconds"], A["confirm_above_seconds"]), (1080, 180, 90))
        A = LM.effective("1", {"max_clip_seconds": 30, "confirm_above_seconds": None})
        self.assertEqual((A["max_clip_seconds"], A["confirm_above_seconds"]), (30, 90))   # each test value on its own

    def test_owner_limits_on_export(self):
        self.owner_reset()
        self.AU.update_user("1", limits={"confirm_above_seconds": 30})
        self.as_("1")
        body = {"library_key": 700, "start": 0, "end": 60, "height": 720, "vault": False}
        with mock.patch.object(self.app.PX, "_get_item", return_value=mock.Mock(src="/x.mkv")):
            r = self.cl.post("/api/clips", json=body, headers=H)
        self.assertEqual(r.status_code, 409, r.text)           # Export anyway first
        self.AU.update_user("1", limits={"max_height": 480})
        with mock.patch.object(self.app.PX, "_get_item", side_effect=AssertionError("limits first")):
            r = self.cl.post("/api/clips", json={**body, "confirmed": True}, headers=H)
        self.assertEqual(r.status_code, 403, r.text)

    # ----- Access, caps and history -----

    def test_unlimited_and_per_user_held(self):
        import limits as LM
        self.AU.update_user(FRIEND, limits={"max_clip_seconds": 0, "max_temp_clips": 2})
        L = LM.effective(FRIEND)
        self.assertEqual((L["max_clip_seconds"], L["max_temp_clips"], L["source"]), (0, 2, "own"))
        d = self.cl.put(f"/api/admin/users/{FRIEND}", json={"reset": True}, headers=H).json()
        sam = next(u for u in d["users"] if u["id"] == FRIEND)
        self.assertEqual((sam["source"], sam["effective"]["max_temp_clips"]), ("default", 10))
        self.S.update({"default_max_temp_clips": 0, "default_max_clip_seconds": 27})
        self.addCleanup(self.S.update, {"default_max_temp_clips": None, "default_max_clip_seconds": None})
        L = LM.effective(FRIEND)
        self.assertEqual((L["max_temp_clips"], L["max_clip_seconds"]), (0, 27))     # Unlimited; a custom 27 s

    def test_daily_recheck_signs_out_unshared(self):
        now = time.time()
        con = self.AU._connect()
        con.execute("INSERT OR REPLACE INTO sessions (id_hash, plex_id, created, last_seen) VALUES ('s1', ?, ?, ?)",
                    (FRIEND, now, now))
        con.execute("UPDATE users SET first_seen = ? WHERE plex_id = ?", (now - 7 * 86400, FRIEND))
        con.commit(); con.close()
        shared = lambda **kw: mock.patch.object(MS, "shared_with", **kw)
        ident = mock.patch.object(self.AU, "machine_id", return_value="abc")
        ident.start()
        self.addCleanup(ident.stop)
        with shared(return_value={"1": "tok"}):
            out = self.app.AC.access_recheck_once()
        self.assertIn(FRIEND, out)
        self.assertNotIn("1", out)
        # plex.tv down, or an answer that isn't the list: nobody signed out.
        with shared(side_effect=ValueError("not the list")):
            self.assertIsNone(self.app.AC.access_recheck_once())
        with shared(side_effect=OSError("down")):
            self.assertIsNone(self.app.AC.access_recheck_once())

    def test_the_last_person_unshared_is_signed_out(self):
        """plex.tv's list is then empty and says so."""
        now = time.time()
        con = self.AU._connect()
        con.execute("INSERT OR REPLACE INTO sessions (id_hash, plex_id, created, last_seen) VALUES ('s2', ?, ?, ?)",
                    (FRIEND, now, now))
        con.execute("UPDATE users SET first_seen = ? WHERE plex_id = ?", (now - 7 * 86400, FRIEND))
        con.commit(); con.close()
        with mock.patch.object(self.AU, "machine_id", return_value="abc"), \
                mock.patch.object(MS, "shared_with", return_value={}):
            self.assertIn(FRIEND, self.app.AC.access_recheck_once())

    def test_new_user_has_grace(self):
        now = time.time()
        con = self.AU._connect()
        con.execute("INSERT OR REPLACE INTO users (plex_id, username, first_seen, last_seen) VALUES ('555', 'new', ?, ?)",
                    (now, now))
        con.execute("INSERT OR REPLACE INTO sessions (id_hash, plex_id, created, last_seen) VALUES ('s5', '555', ?, ?)",
                    (now, now))
        con.commit(); con.close()
        out = self.AU.recheck(["1"])
        self.assertNotIn("555", out)

    def test_job_cap_is_atomic(self):
        meta = {"owner": FRIEND}
        from types import SimpleNamespace
        plan = SimpleNamespace(start=0, end=10, dest="share", item=SimpleNamespace(tag_title="X"))
        with mock.patch.object(self.app.CM.log, "info"), mock.patch.object(self.app.JB._jobs, "view", return_value={}):
            self.app.JB._jobs.submit(plan, meta, cap=1)
            with self.assertRaises(self.app.c.ClipError) as e:
                self.app.JB._jobs.submit(plan, meta, cap=1)
        self.assertEqual(e.exception.status, 429)
        self.app.JB._jobs.pending.clear()

    def test_unreadable_overrides_are_strict(self):
        import limits as LM
        with mock.patch.object(self.AU, "user_limits", side_effect=Exception("locked")):
            L = LM.effective(FRIEND)
        self.assertEqual((L["max_height"], L["max_clip_seconds"], L["max_jobs"]), (480, 60, 1))

    def test_history_greys_removed_items(self):
        import time as T
        rows = [{"row_id": 1, "rating_key": 700, "media_type": "movie", "title": "The Long Quiet", "date": int(T.time())},
                {"row_id": 2, "rating_key": 999, "media_type": "movie", "title": "Gone", "date": int(T.time())}]
        self.app.PX._md_cache.clear()
        self.app.PX._removed_off_until[0] = 0.0   # an earlier test's failed media-server call pauses the check for 60 s
        with mock.patch.object(MS.tautulli, "call", return_value={"data": rows, "recordsFiltered": 2}):
            d = self.cl.get("/api/history").json()
        by = {r["rating_key"]: r["removed"] for r in d["rows"]}
        self.assertEqual(by, {700: False, 999: True})

    def fake_history(self, movies, episodes, calls):
        """Tautulli's get_history by media type, paged like the real one."""
        def taut(cmd, **kw):
            calls.append((kw.get("media_type"), kw["start"]))
            src = {"movie": movies, "episode": episodes}[kw["media_type"]]
            return {"data": src[kw["start"]:kw["start"] + kw["length"]], "recordsFiltered": len(src)}
        return taut

    def test_history_merges_movies_and_episodes_never_music(self):
        # Music would fill Tautulli's page and leave History empty, so it's
        # never asked for. There's no day window either (an episode a year
        # old still shows).
        import time as T
        now = int(T.time())
        mv = [{"row_id": 1000 + i, "rating_key": 3000 + i, "media_type": "movie", "title": f"M{i}", "date": now - i * 7200}
              for i in range(20)]
        ep = [{"row_id": 2000 + i, "rating_key": 4000 + i, "media_type": "episode", "title": f"E{i}",
               "grandparent_title": "Show", "parent_media_index": 1, "media_index": i + 1, "date": now - 3600 - i * 7200}
              for i in range(20)]
        ep[-1]["date"] = now - 400 * 86400
        calls = []
        self.app.PX._md_cache.clear()
        with mock.patch.object(MS.tautulli, "call", side_effect=self.fake_history(mv, ep, calls)):
            d1 = self.cl.get("/api/history").json()
            d2 = self.cl.get("/api/history", params={"after": d1["next"]}).json()
        ids = [r["row_id"] for r in d1["rows"] + d2["rows"]]
        want = [r["row_id"] for r in sorted(mv + ep, key=lambda r: -r["date"])]
        self.assertEqual((ids, len(d1["rows"]), d2["next"]), (want, 25, None))   # newest first, nothing twice or missed
        self.assertEqual({k for k, _ in calls}, {"movie", "episode"})              # never track or live
        self.assertEqual(d1["next"], "13,12")

    def test_history_kind_is_one_stream(self):
        calls = []
        self.app.PX._md_cache.clear()
        with mock.patch.object(MS.tautulli, "call", side_effect=self.fake_history([], [], calls)):
            d = self.cl.get("/api/history", params={"kind": "movie"}).json()
        self.assertEqual((d["rows"], d["next"], calls), ([], None, [("movie", 0)]))
        self.assertEqual(self.cl.get("/api/history", params={"after": "x,1"}).status_code, 400)

    def test_me_carries_limits(self):
        self.assertEqual(self.cl.get("/api/me").json()["limits"]["max_jobs"], 0)


if __name__ == "__main__":
    unittest.main()
