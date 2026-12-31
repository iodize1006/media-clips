"""Tests for worker.py: costing, the resume plan, and the worker's passes
on small generated MKVs (real ffmpeg reads), with a fake media server.
Skipped without ffmpeg. Run: python3 tools/run_tests.py test_worker"""
import os
import shutil
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import clipper as c
import servers as MS  # noqa: E402
import index_db as IX
import indexer as X
import ingest as I
import worker as W
from test_indexer import TRANSLATED, make_mkv, plex_item

HAVE_FFMPEG = bool(shutil.which("ffmpeg"))


class CostTest(unittest.TestCase):
    def s(self, t, codec=None, lang=None, **kw):
        return {"streamType": t, "codec": codec, "languageCode": lang, **kw}

    def test_embedded_text_in_a_wanted_language_is_a_read(self):
        self.assertEqual(W.cost([self.s(2, "aac", "jpn"), self.s(3, "ass", "jpn", index=3)]), "read")

    def test_other_language_text_costs_nothing(self):
        self.assertEqual(W.cost([self.s(2, "aac", "eng"), self.s(3, "srt", "spa", index=3)]), "no_text")

    def test_pgs_only_costs_nothing_with_ocr_off(self):
        with mock.patch.object(X, "OCR_ENABLED", False):
            self.assertEqual(W.cost([self.s(2, "aac", "eng"), self.s(3, "pgs", "eng", index=3)]), "no_text")

    def test_sidecar_only_is_a_download(self):
        side = self.s(3, "srt", "eng", key="/library/streams/9")
        with mock.patch.object(X, "OCR_ENABLED", False):
            self.assertEqual(W.cost([self.s(2, "aac", "eng"), self.s(3, "pgs", "eng", index=3), side]), "sidecar")

    def test_selected_track_counts_whatever_its_language(self):
        self.assertEqual(W.cost([self.s(2, "aac", "eng"), self.s(3, "srt", "dan", index=2, selected=True)]), "read")

    def test_pgs_only_is_ocr_when_ocr_is_on(self):
        with mock.patch.object(X, "OCR_ENABLED", True):
            self.assertEqual(W.cost([self.s(2, "aac", "eng"), self.s(3, "pgs", "eng", index=3)]), "ocr")
            forced = self.s(3, "pgs", "eng", index=3, title="English (Forced)")
            self.assertEqual(W.cost([self.s(2, "aac", "eng"), forced]), "no_text")
            commentary = self.s(3, "pgs", "eng", index=3, title="Commentary with the director")
            self.assertEqual(W.cost([self.s(2, "aac", "eng"), commentary]), "no_text")
            # A text track still wins over OCR.
            self.assertEqual(W.cost([self.s(2, "aac", "eng"), self.s(3, "pgs", "eng", index=3),
                                     self.s(3, "srt", "eng", index=4)]), "read")


class TimeLeftTest(unittest.TestCase):
    def st(self, **kw):
        st = {"state": "reading", "current": None, "pass_files": 1000, "pass_handled": 0,
              "pass_total": 1000 * 10**9, "pass_done_bytes": 0, "mbps": 1000, "startup": 0.0,
              "pass_reads": 1000, "pass_reads_done": 0, "pass_ocr": 1000, "pass_ocr_done": 0,
              "pass_ocr_bytes": 1000 * 10**9, "pass_ocr_done_bytes": 0, "ocr_file_seconds": None,
              "pass_active": 0.0}
        st.update(kw)
        return st

    def test_ocr_counts_toward_time_left(self):
        pv = W._pass_view(self.st())
        # 1 TB at 1000 MB/s = 1000 s, plus 1000 files x (OCR with no runtime known + per-file)
        self.assertEqual(pv["basis"], "model")
        self.assertAlmostEqual(pv["seconds_left"], 1000 + 1000 * (W.OCR_SECONDS + W.PER_ITEM_SECONDS), delta=1)

    def test_ocr_is_on_top_of_the_read(self):
        # An OCR file's bytes are read (the copy pass), its OCR comes on top
        pv = W._pass_view(self.st(ocr_file_seconds=7.0))
        self.assertAlmostEqual(pv["seconds_left"], 1000 + 1000 * (7.0 + W.PER_ITEM_SECONDS), delta=1)

    def test_pace_takes_over_after_enough_files(self):
        # 100 OCR files done that the model priced at ~6.3 s each really took 20 s each
        done = dict(pass_handled=100, pass_reads_done=100, pass_ocr_done=100,
                    pass_done_bytes=100 * 10**9, pass_ocr_done_bytes=100 * 10**9)
        model = W._pass_view(self.st(**done))["seconds_left"]
        paced = W._pass_view(self.st(pass_active=2000.0, pass_active_ocr=2000.0, **done))
        self.assertEqual(paced["basis"], "pace")
        done_model = 100 + 100 * (W.OCR_SECONDS + W.PER_ITEM_SECONDS)
        # Blended in: the factor counts in as the sample grows.
        self.assertAlmostEqual(paced["seconds_left"], model * W._pace(2000, done_model), delta=2)
        self.assertLess(paced["seconds_left"], model)        # the files went faster than the model said
        self.assertGreater(paced["seconds_left"], model * 2000 / done_model)   # but not the full factor yet

    def test_ocr_pace_stays_with_ocr_files(self):
        # Early Blu-ray OCR files 3x slower than priced must not slow the
        # estimate for the thousands of text episodes.
        st = dict(pass_files=10050, pass_reads=10050, pass_ocr=50, pass_ocr_bytes=50 * 30 * 10**9,
                  pass_total=50 * 30 * 10**9 + 10000 * 10**9, ocr_file_seconds=60.0)
        base = W._pass_view(self.st(**st))
        ocr_model = 30 + 60 + W.PER_ITEM_SECONDS               # one OCR file: 30 GB at 1000 MB/s, its OCR, per-file
        done = dict(pass_handled=50, pass_reads_done=50, pass_ocr_done=50,
                    pass_done_bytes=50 * 30 * 10**9, pass_ocr_done_bytes=50 * 30 * 10**9)
        slow = W._pass_view(self.st(pass_active=3 * 50 * ocr_model, pass_active_ocr=3 * 50 * ocr_model, **st, **done))
        text_left = 10000 * (1 + W.PER_ITEM_SECONDS)             # 1 GB each at 1000 MB/s, per-file
        # Nothing of the OCR kind is left, so the text episodes keep the model's price.
        self.assertAlmostEqual(slow["seconds_left"], text_left, delta=2)
        self.assertLess(slow["seconds_left"], base["seconds_left"])

    def test_copy_pass_priced_at_its_own_speed(self):
        # The running pass prices an OCR file's copy pass like estimate_seconds.
        pv = W._pass_view(self.st(copy_mbps=250))
        self.assertAlmostEqual(pv["seconds_left"], 4000 + 1000 * (W.OCR_SECONDS + W.PER_ITEM_SECONDS), delta=1)

    def test_rough_until_a_real_share_is_done(self):
        # 60 small files of 100,000 handled: past PACE_FILES, but under 2% of the model's time.
        pv = W._pass_view(self.st(pass_files=100000, pass_reads=100000, pass_ocr=0, pass_ocr_bytes=0,
                                  pass_total=100000 * 10**9, pass_handled=60, pass_reads_done=60,
                                  pass_done_bytes=60 * 10**9, pass_active=700.0))
        self.assertEqual(pv["basis"], "model")

    def test_ocr_file_with_nothing_to_read_leaves_the_ocr_kind(self):
        # Its bytes come off pass_ocr_bytes as well as pass_total.
        w = W.Worker.__new__(W.Worker)
        st = self.st(pass_files=10, pass_reads=10, pass_ocr=5, pass_ocr_bytes=5 * 20 * 10**9,
                     pass_total=5 * 20 * 10**9 + 5 * 10**9, pass_light_s=0.0, pass_light_n=0,
                     pass_planned_seen=0, pass_planned_real=0)
        w._status = st
        w._count_done({"cost": "ocr", "size": 20 * 10**9}, {"count": True, "started": __import__("time").time(), "read": False})
        self.assertEqual(st["pass_ocr_bytes"], 4 * 20 * 10**9)
        self.assertEqual(st["pass_total"], 4 * 20 * 10**9 + 5 * 10**9)

    def test_pace_blends_in(self):
        self.assertEqual(W._pace(0, 0), 1.0)
        self.assertAlmostEqual(W._pace(300, 100), 1 + 2 * 100 / (100 + W.PACE_BLEND_S))
        self.assertAlmostEqual(W._pace(3 * 10**6, 10**6), 3.0, delta=0.01)

    def test_files_that_read_nothing_move_the_bar(self):
        # A re-clean pass of files with nothing to read (0 bytes) beside a few
        # still to read would sit at 0% by bytes alone.
        st = self.st(pass_files=14000, pass_handled=10000, pass_reads=40, pass_ocr=0, pass_ocr_bytes=0,
                     pass_total=12 * 10**9, pass_done_bytes=0)
        pv = W._pass_view(st)
        self.assertGreater(pv["fraction"], 0.5)
        self.assertLess(pv["fraction"], 1.0)
        self.assertEqual(W._pass_view(self.st())["fraction"], 0.0)
        half = W._pass_view(self.st(pass_handled=500, pass_reads_done=500, pass_ocr_done=500,
                                    pass_done_bytes=500 * 10**9, pass_ocr_done_bytes=500 * 10**9))
        self.assertAlmostEqual(half["fraction"], 0.5, delta=0.01)

    def test_few_files_stay_on_the_model(self):
        pv = W._pass_view(self.st(pass_handled=5, pass_reads_done=5, pass_ocr_done=5, pass_active=100.0,
                                  pass_done_bytes=5 * 10**9, pass_ocr_done_bytes=5 * 10**9))
        self.assertEqual(pv["basis"], "model")

    def test_estimate_prices_ocr_by_pictures(self):
        s = {"read_bytes": 2 * 10**9, "ocr_bytes": 10**9, "read": 1, "ocr": 1, "queued": 2,
             "ocr_runtime": 1000.0, "ocr_no_runtime": 0}
        guess = W.estimate_seconds(s, (0.0, 1000), None)       # the defaults: 0.4 pictures/s x 0.05 s
        self.assertAlmostEqual(guess, 2 + 1000 * 0.4 * 0.05 + 2 * W.PER_ITEM_SECONDS, places=3)
        measured = W.estimate_seconds(s, (0.0, 1000), (0.01, 0.3, True))
        self.assertAlmostEqual(measured, 2 + 1000 * 0.3 * 0.01 + 2 * W.PER_ITEM_SECONDS, places=3)


class OcrRuntimeTest(unittest.TestCase):
    """With a measured rate, each file to OCR is priced by its runtime: by the
    mean OCR time (mostly episodes), one film was estimated at 36 s and took
    about 2 min."""

    def test_film_priced_by_its_runtime(self):
        s = {"read_bytes": 30 * 10**9, "ocr_bytes": 30 * 10**9, "read": 0, "ocr": 1, "queued": 1,
             "ocr_rate": 0.018, "ocr_runtime": 6700.0, "ocr_no_runtime": 0}
        self.assertAlmostEqual(W.estimate_seconds(s, (0.0, 1000), (0.01, 0.9, True)),
                               30 + 6700 * 0.9 * 0.01 + W.PER_ITEM_SECONDS, places=2)

    def test_remux_and_dvd_rip_differ(self):
        """Measured: a 25 GB remux took ~143 s (copy 82 s at ~305 MB/s, OCR
        61 s for 5,845 pictures); the same film as a 2 GB DVD rip ~22 s. Both
        are priced within 25%."""
        # Text reads fitted at 1,013 MB/s + 1.4 s (the spec's figure); the copy
        # pass learnt at 305 MB/s (priced at the text speed, the remux comes
        # out ~40% low).
        model, ocr = (1.4, 1013), (0.0104, 5845 / 6600, True, 305)
        remux = {"read_bytes": 25 * 10**9, "ocr_bytes": 25 * 10**9, "read": 0, "ocr": 1, "queued": 0,
                 "ocr_runtime": 6600.0}
        self.assertAlmostEqual(W.estimate_seconds(remux, model, ocr), 143, delta=143 * 0.25)
        dvd = {"read_bytes": 2 * 10**9, "ocr_bytes": 2 * 10**9, "read": 0, "ocr": 1, "queued": 0,
               "ocr_runtime": 6600.0}
        dvd_ocr = (0.0104, 1500 / 6600, True, 305)
        self.assertAlmostEqual(W.estimate_seconds(dvd, model, dvd_ocr), 22, delta=22 * 0.25)

    def test_plan_measures_the_rate_and_runtime(self):
        con = IX.open_index(":memory:")
        d = tempfile.mkdtemp()
        try:
            entries, rows = [], []
            for i in range(25):                                    # done: 22-min episodes, 24 s of OCR each
                p = os.path.join(d, f"e{i}.mkv")
                open(p, "wb").close()
                m = os.stat(p).st_mtime_ns
                rows.append((p, "eng", m, "indexed", I.INGEST_VERSION, 0, 24.0))
                entries.append({"rating_key": str(i), "path": p, "size": 1, "duration": 1320.0, "added_at": i})
            film = os.path.join(d, "film.mkv")
            open(film, "wb").close()
            entries.append({"rating_key": "99", "path": film, "size": 10**9, "duration": 6600.0, "added_at": 99})
            con.executemany("INSERT INTO files (path, language, mtime_ns, state, ingest_version, done_at, ocr_seconds,"
                            " sidecars) VALUES (?,?,?,?,?,?,?,'')", rows)   # as write_index stores "no sidecars"
            pgs = [{"streamType": 3, "codec": "pgs", "languageCode": "eng", "index": 2}]
            with mock.patch.object(X, "OCR_ENABLED", True):
                q, s = W.plan(entries, con, "eng", lambda keys: {k: pgs for k in keys})
            self.assertEqual(s["ocr"], 1)
            self.assertAlmostEqual(s["ocr_rate"], 24 / 1320)
            self.assertEqual(s["ocr_runtime"], 6600.0)
            self.assertAlmostEqual(W.estimate_seconds(s, (0.0, 1000), (0.05, 0.4, False)),
                                   1 + 6600 * 0.4 * 0.05 + W.PER_ITEM_SECONDS, places=1)
            W.store_ocr_rate(con, s["ocr_rate"])
            self.assertAlmostEqual(W.stored_ocr_rate(con), 24 / 1320)
        finally:
            shutil.rmtree(d)

    def test_too_few_measured_no_rate(self):
        q, s = W.plan([], IX.open_index(":memory:"), "eng")
        self.assertIsNone(s["ocr_rate"])


class OcrFiguresTest(unittest.TestCase):
    def test_defaults_until_twenty_files_and_both_figures(self):
        tmp = tempfile.mkdtemp(prefix="ocrm-")
        self.addCleanup(shutil.rmtree, tmp, True)
        con = IX.open_index(os.path.join(tmp, "i.db"))
        try:
            def add(n, sec):
                con.executemany("INSERT INTO files (path, language, mtime_ns, state, ingest_version, done_at,"
                                " ocr_seconds) VALUES (?, 'eng', 1, 'indexed', 1, ?, ?)",
                                [(f"/m/{sec}-{i}", i, sec) for i in range(n)])
            self.assertEqual(W.ocr_figures(con), (W.DEFAULT_PER_PICTURE, W.DEFAULT_PICTURES, False, None))
            W.store_ocr_rate(con, 0.012, W.PER_PICTURE_KEY)
            add(30, 10.0)                                   # OCR'd, but with no pictures figure learnt
            fake = SimpleNamespace()
            for _ in range(W.OCR_RATE_MIN - 1):
                W.Worker._learn_ocr(fake, con, 0.6, 300.0)
            pp, pr, measured, copy = W.ocr_figures(con)
            self.assertEqual((pp, round(pr, 6), measured, round(copy, 6)), (0.012, 0.6, False, 300.0))
            W.Worker._learn_ocr(fake, con, 0.6, None)       # the 20th OCR read
            self.assertTrue(W.ocr_figures(con)[2])
        finally:
            con.close()


class CostSidecarOcrTest(unittest.TestCase):
    """A file whose only English text is a sidecar, with an English
    image track inside, is read and OCR'd by the indexer (side_c): priced so."""
    SRT = {"streamType": 3, "codec": "srt", "languageCode": "eng", "key": "/library/streams/9"}
    PGS = {"streamType": 3, "codec": "pgs", "languageCode": "eng", "index": 3}

    def test_sidecar_with_image_track_inside_is_ocr(self):
        with mock.patch.object(X, "OCR_ENABLED", True):
            self.assertEqual(W.cost([self.SRT, self.PGS]), "ocr")
            self.assertEqual(W.cost([self.SRT]), "sidecar")
            self.assertEqual(W.cost([self.SRT, dict(self.PGS, languageCode="fre")]), "sidecar")
            self.assertEqual(W.cost([self.SRT, dict(self.PGS, title="Forced")]), "sidecar")
        with mock.patch.object(X, "OCR_ENABLED", False):
            self.assertEqual(W.cost([self.SRT, self.PGS]), "sidecar")

    def test_embedded_text_stays_a_read(self):
        txt = {"streamType": 3, "codec": "subrip", "languageCode": "eng", "index": 2}
        with mock.patch.object(X, "OCR_ENABLED", True):
            self.assertEqual(W.cost([txt, self.SRT, self.PGS]), "read")


class SidecarNames(unittest.TestCase):
    def test_which_files_belong(self):
        stem = "Show - S01E01"
        yes = ["Show - S01E01.srt", "Show - S01E01.en.srt", "Show - S01E01.en.hi.srt", "Show - S01E01.eng.forced.ass",
               "Show - S01E01.pt-BR.srt", "Show - S01E01.en.sdh.srt"]
        no = ["Show - S01E01.Proper.en.srt", "Show - S01E01.mkv", "Show - S01E010.en.srt",
              "Show - S01E01 (2).en.srt", "Show - S01E01.en.idx"]
        self.assertEqual([n for n in yes if not X.is_sidecar(n, stem)], [])
        self.assertEqual([n for n in no if X.is_sidecar(n, stem)], [])


class ReadModelTest(unittest.TestCase):
    def test_fit_recovers_startup_and_speed(self):
        con = IX.open_index(":memory:")
        rows = []
        for i in range(60):
            b = (i % 12 + 1) * 400_000_000                    # 0.4-4.8 GB
            rows.append((f"/f{i}.mkv", "eng", 1, "indexed", 5, b / 1.0e9 + 1.5, b, 0))
        con.executemany("INSERT INTO files (path, language, mtime_ns, state, ingest_version, read_seconds,"
                        " bytes, done_at) VALUES (?,?,?,?,?,?,?,?)", rows)
        startup, mbps = W.read_model(con)
        self.assertAlmostEqual(startup, 1.5, places=1)
        self.assertAlmostEqual(mbps, 1000, delta=5)
        # 100 episodes of 1 GB: startup matters (100 x 1.5 s on top of 100 s of reading).
        self.assertAlmostEqual(W.read_seconds((startup, mbps), 100e9, 100), 250, delta=2)

    def test_too_few_reads(self):
        self.assertIsNone(W.read_model(IX.open_index(":memory:")))


class FakeSource:
    """Plex and Tautulli for the worker: files on disk, rating keys 1.."""

    def __init__(self, items, folder):
        self.items = items              # rating key -> plex_item namespace
        self.folder = folder
        self.active = 0
        self.fail = set()               # rating keys whose metadata call fails
        self.calls = []

    def folders(self):
        return [{"path": self.folder, "label": "Shows · " + self.folder}]

    def sections(self):
        return [{"key": "1", "type": "show", "title": "Shows", "locations": [self.folder, "/nonexistent-drive"]}]

    def entries(self, scope, key=None):
        if scope == "item":                     # Index next on one title
            return [e for e in self.entries("folder") if e["rating_key"] == str(key)]
        return [{"rating_key": rk, "kind": "episode", "path": it.src, "size": os.path.getsize(it.src),
                 "added_at": int(rk), "title": f"Show S01E{int(rk):02d}",
                 "labels": X.labels_plex({"type": "episode", "grandparentRatingKey": "100", "grandparentTitle": "Show",
                                          "parentIndex": 1, "index": int(rk), "title": f"Ep {rk}"})}
                for rk, it in self.items.items()]

    def streams(self, keys):
        out = {}
        for k in keys:
            it = self.items[k]
            out[k] = [{"streamType": int(s["type"]), "codec": s.get("subtitle_codec") or "aac", "index": 1,
                       "languageCode": s.get("subtitle_language_code") or s.get("audio_language_code")}
                      for s in it.part["streams"] if str(s["type"]) in ("2", "3")]
        return out

    def item(self, rk):
        self.calls.append(rk)
        if rk in self.fail:
            raise c.ClipError("file not found (removed or upgraded?)", status=404)
        return self.items[rk]

    def sessions(self):
        if self.active is None:
            raise c.ClipError("Tautulli unreachable (get_activity)", status=502)
        return self.active


@unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
class WorkerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.media = tempfile.mkdtemp(prefix="wk-media-")
        cls.paths = []
        for n in (1, 2):
            p = os.path.join(cls.media, f"ep{n}.mkv")
            make_mkv(p, TRANSLATED, seconds=60)
            cls.paths.append(p)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.media, ignore_errors=True)

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wk-")
        self.db = os.path.join(self.tmp, "index.db")
        self.raw = mock.patch.object(X, "RAW_DIR", os.path.join(self.tmp, "raw"))
        self.raw.start()
        X._mem_raw.clear()
        items = {}
        for n, p in enumerate(self.paths, 1):
            it = plex_item(p, TRANSLATED, seconds=60)
            it.rating_key = str(n)
            items[str(n)] = it
        self.src = FakeSource(items, self.media)
        self.w = W.Worker(self.src, open_index=lambda: IX.open_index(self.db))
        for name, v in (("RESCAN_SECONDS", 0.01), ("STREAM_POLL", 0.01)):
            p = mock.patch.object(W, name, v)
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self.raw.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def con(self):
        return IX.open_index(self.db)

    def files(self):
        con = self.con()
        try:
            return {os.path.basename(p): (st, v) for p, st, v in
                    con.execute("SELECT path, state, ingest_version FROM files")}
        finally:
            con.close()

    def pass_(self, scope="folder", key=None):
        """One worker pass, run on this thread."""
        if scope == "all":
            self.w._est = {"scope": "all", "state": "done", "at": time.time()}
        self.w.set_scope(scope, key or self.media)
        self.w._tick()

    def test_a_pass_indexes_the_scope_and_resumes(self):
        self.pass_()
        self.assertEqual(self.files(), {"ep1.mkv": ("indexed", I.INGEST_VERSION),
                                        "ep2.mkv": ("indexed", I.INGEST_VERSION)})
        con = self.con()
        try:
            self.assertGreater(con.execute("SELECT COUNT(*) FROM lines").fetchone()[0], 300)
            q, s = W.plan(self.src.entries("folder"), con)
        finally:
            con.close()
        self.assertEqual((q, s["done"]), ([], 2))
        con = self.con()
        try:                                             # one file: its own row only, same answer
            for e in self.src.entries("folder"):
                q1, s1 = W.plan([e], con)
                self.assertEqual((q1, s1["done"]), ([], 1))
            with mock.patch.object(W, "PLAN_FEW", 0):    # the whole-table read gives the same
                self.assertEqual(W.plan(self.src.entries("folder")[:1], con)[1]["done"], 1)
        finally:
            con.close()
        self.src.calls.clear()
        self.w._tick()                                   # second pass: nothing to read, no metadata calls
        self.assertEqual(self.src.calls, [])
        self.assertEqual(self.w.view()["status"]["state"], "idle")

    def _rows(self):
        con = self.con()
        try:
            return (con.execute("SELECT * FROM files ORDER BY path").fetchall(),
                    con.execute("SELECT COUNT(*) FROM lines").fetchone()[0])
        finally:
            con.close()

    def _unmount(self, empty=False):
        """The library folder goes away (or is left as an empty mount point);
        the media server still lists its files. Put back on cleanup."""
        away = self.media + "-away"
        os.rename(self.media, away)
        if empty:
            os.mkdir(self.media)

        def back():
            if os.path.isdir(away):
                if os.path.isdir(self.media):
                    os.rmdir(self.media)
                os.rename(away, self.media)
        self.addCleanup(back)
        real = self.src.item

        def item(rk):
            it = real(rk)
            if not os.path.isfile(it.src):
                raise c.ClipError(f"Library folder not mounted: {self.media}", status=404)
            return it
        self.src.item = item
        return back

    def test_an_unmounted_library_folder_leaves_its_rows_alone(self):
        self.pass_("all")
        listed = self.src.entries("all")
        before = self._rows()
        for empty in (False, True):
            back = self._unmount(empty)
            self.src.calls.clear()
            with mock.patch.object(self.src, "entries", return_value=listed), \
                 self.assertLogs(W.log, "WARNING") as lg:
                self.w._tick()
            self.assertEqual(self._rows(), before)
            self.assertEqual(self.src.calls, [])         # not even looked up
            self.assertIn("2 file(s) left as they are: library folder not mounted", "\n".join(lg.output))
            back()
            self.w._tick()                               # back: nothing to read again
            self.assertEqual(self._rows(), before)

    def test_a_folder_unmounted_mid_pass_records_no_error(self):
        listed = self.src.entries("all")
        real = X.ingest_item

        def then_gone(item, *a, **kw):
            res = real(item, *a, **kw)
            self._unmount()
            return res
        with mock.patch.object(self.src, "entries", return_value=listed), \
             mock.patch.object(X, "ingest_item", then_gone):
            self.pass_("all")
        self.assertNotIn("error", [st for st, _ in self.files().values()])

    def test_a_missing_file_in_a_mounted_folder_is_still_an_error(self):
        listed = self.src.entries("all")
        os.rename(self.paths[0], self.paths[0] + ".gone")
        self.addCleanup(os.rename, self.paths[0] + ".gone", self.paths[0])
        self.src.fail = {"1"}
        with mock.patch.object(self.src, "entries", return_value=listed):
            self.pass_("all")
        self.assertEqual({k: v[0] for k, v in self.files().items()}, {"ep1.mkv": "error", "ep2.mkv": "indexed"})

    def test_pass_progress_covers_the_whole_scope(self):
        self.w.set_scope("folder", self.media)
        seen, real = [], X.ingest_item

        def spy(item, *a, **kw):
            seen.append(self.w.view()["status"]["pass"])
            return real(item, *a, **kw)

        with mock.patch.object(X, "ingest_item", spy):
            self.w._tick()
        size = os.path.getsize(self.paths[0])
        self.assertEqual((seen[0]["files"], seen[0]["handled"], seen[0]["done_bytes"]), (2, 0, 0))
        self.assertEqual(seen[0]["bytes"], size + os.path.getsize(self.paths[1]))
        self.assertEqual((seen[1]["handled"], seen[1]["done_bytes"]), (1, size))
        self.assertGreater(seen[0]["seconds_left"], seen[1]["seconds_left"] - 1)
        self.assertIsNone(self.w.view()["status"]["pass"])      # idle: no pass bar

    def test_index_next_reads_one_title_with_scope_off(self):
        # Lets indexing be tried on a title or two before a full run.
        self.w.queue_next("2", "movie", "Ep two")
        self.w.queue_next("2", "movie", "Ep two")              # queued once
        self.assertEqual([x["key"] for x in self.w.view()["next"]], ["2"])
        self.w._tick()                                         # scope Off: only the queued title
        self.assertEqual(self.files(), {"ep2.mkv": ("indexed", I.INGEST_VERSION)})
        self.assertEqual(self.w.view()["next"], [])
        # Kept across restarts.
        self.w.queue_next("1", "movie", "Ep one")
        w2 = W.Worker(self.src, open_index=lambda: IX.open_index(self.db))
        with mock.patch.object(threading.Thread, "start"):
            w2.start()
        self.assertEqual([x["key"] for x in w2.view()["next"]], ["1"])
        self.w.drop_next("1")
        self.w._tick()
        self.assertNotIn("ep1.mkv", self.files())

    def test_tautulli_outage_records_nothing_and_stops_the_pass(self):
        # A short outage must not turn every file touched into an error row
        # that stays until Retry errors.
        down = c.TautulliError("Can't reach Tautulli at http://t (refused).", "unreachable")
        with mock.patch.object(self.src, "item", side_effect=down):
            with self.assertRaises(W.Outage):
                self.pass_()
        self.assertEqual({k: v for k, v in self.files().items() if v[0] == "error"}, {})
        self.pass_()                                      # back: both read, no Retry needed
        self.assertEqual(self.files(), {"ep1.mkv": ("indexed", I.INGEST_VERSION),
                                        "ep2.mkv": ("indexed", I.INGEST_VERSION)})

    def test_one_items_tautulli_failure_is_its_own_error(self):
        # A "failed" answer for one item, Tautulli up, must not stall the pass.
        real = self.src.item

        def item(rk):
            if str(rk) == "1":
                raise c.TautulliError("Tautulli get_metadata failed: bad item", "failed")
            return real(rk)
        self.src.server_up = lambda: True
        with mock.patch.object(self.src, "item", side_effect=item):
            self.pass_()
        f = self.files()
        self.assertEqual((f["ep1.mkv"][0], f["ep2.mkv"][0]), ("error", "indexed"))

    def test_one_item_that_always_times_out_doesnt_stall_the_pass(self):
        real, tries = self.src.item, []

        def item(rk):
            if str(rk) == "1":
                tries.append(rk)
                raise c.ServerError("Plex unreachable: timed out", "timeout")
            return real(rk)
        self.src.server_up = lambda: True
        with mock.patch.object(self.src, "item", side_effect=item):
            self.pass_()
        f = self.files()
        self.assertEqual((f["ep1.mkv"][0], f["ep2.mkv"][0], len(tries)), ("error", "indexed", 2))
        IX.open_index(self.db).execute("DELETE FROM files").connection.commit()
        self.src.server_up = lambda: False                # everything slow: an outage
        with mock.patch.object(self.src, "item", side_effect=item):
            with self.assertRaises(W.Outage):
                self.pass_()
        self.assertEqual(self.files().get("ep1.mkv"), None)

    def test_not_found_while_the_media_server_is_down_is_an_outage(self):
        self.src.fail = {"1", "2"}
        self.src.server_up = lambda: False
        with self.assertRaises(W.Outage):
            self.pass_()
        self.assertEqual({k: v for k, v in self.files().items() if v[0] == "error"}, {})
        def refused():
            raise c.TautulliError("Tautulli server_status failed: unknown cmd", "failed")
        self.src.server_up = refused                     # an answer that says nothing: the file's own error
        self.pass_()
        self.assertEqual({v[0] for v in self.files().values()}, {"error"})
        IX.open_index(self.db).execute("DELETE FROM files").connection.commit()
        self.src.server_up = lambda: True                 # up, and still not found: the file's own error
        self.pass_()
        self.assertEqual({v[0] for v in self.files().values()}, {"error"})

    def test_index_next_kept_when_its_listing_fails(self):
        # The title isn't dropped as done: it waits on its own, the titles
        # behind it go first, and after NEXT_MAX_FAILS it leaves.
        self.w.queue_next("1", "movie", "Ep one")
        self.w.queue_next("2", "movie", "Ep two")
        real = self.src.entries

        def entries(scope, key=None):
            if str(key) == "1":
                raise c.TautulliError("down", "unreachable")
            return real(scope, key)
        with mock.patch.object(self.src, "entries", side_effect=entries):
            self.w._wake.set()                                # (scope Off then sleeps until a title is due)
            self.w._tick()
            self.assertEqual([x["key"] for x in self.w.view()["next"]], ["1"])     # 2 read past it
            self.assertEqual(self.files(), {"ep2.mkv": ("indexed", I.INGEST_VERSION)})
            # Waiting: not owed (owed, matching would return at once and the
            # worker would tick ~1,300 times a second).
            self.assertFalse(self.w._owed())
            self.w._next_waits["1"] = (1, 0)                 # its wait over
            with mock.patch.object(W, "NEXT_RETRY", 0):
                for _ in range(W.NEXT_MAX_FAILS):
                    self.w._wake.set()
                    self.w._tick()
        self.assertEqual(self.w.view()["next"], [])            # taken off after NEXT_MAX_FAILS
        self.assertNotIn("ep1.mkv", self.files())

    def test_full_disk_stops_the_pass(self):
        # Every write would fail: no point in reading on through the library.
        with mock.patch.object(W, "MIN_FREE", 2 ** 62), mock.patch.object(IX, "DB_PATH", self.db):
            with self.assertRaises(W.Outage) as e:
                self.pass_()
        self.assertIn("MB free", str(e.exception))
        self.assertEqual(self.files(), {})

    def test_a_full_database_reports_its_own_error(self):
        # A ROLLBACK after a full disk can raise "cannot rollback", which must not hide it.
        con = self.con()
        con.execute("PRAGMA max_page_count = %d" % (con.execute("PRAGMA page_count").fetchone()[0] + 2))
        it = self.src.items["1"]
        res = X.ingest_item(it, "eng")
        with self.assertRaises(Exception) as e:
            X.write_index(con, it, res)
        self.assertIn("full", str(e.exception))
        self.assertFalse(con.in_transaction)
        con.close()

    def test_index_next_goes_before_the_scope(self):
        order, real = [], X.ingest_item

        def spy(item, *a, **kw):
            order.append(item.rating_key)
            return real(item, *a, **kw)

        self.w.set_scope("folder", self.media)
        self.w.queue_next("2", "movie", "Ep two")
        with mock.patch.object(X, "ingest_item", spy):
            self.w._tick()
        self.assertEqual(order, ["2", "1"])

    def test_index_next_drop_ends_a_stream_wait(self):
        self.src.active = 1                                   # someone streaming: Index next waits
        self.w.queue_next("2", "movie", "Ep two")
        t = threading.Thread(target=self.w._tick, daemon=True)   # Scope Off: the tick ends idle, waiting
        t.start()
        time.sleep(0.2)
        self.assertEqual(self.w.view()["status"]["state"], "paused")
        self.w.drop_next("2")
        for _ in range(100):                                   # the wait ends at once: back to Off
            if self.w.view()["status"]["state"] == "off":
                break
            time.sleep(0.05)
        self.assertEqual(self.w.view()["status"]["state"], "off")
        self.assertEqual(self.files(), {})
        self.w._wake.set()

    def test_index_next_mid_pass_reads_once_and_keeps_pass_numbers(self):
        reads, real = [], X.ingest_item

        def spy(item, *a, **kw):
            reads.append(item.rating_key)
            if len(reads) == 1:
                self.w.queue_next("2", "movie", "Ep two")     # queued while the pass reads ep1
            return real(item, *a, **kw)

        self.w.set_scope("folder", self.media)
        with mock.patch.object(X, "ingest_item", spy):
            self.w._tick()
        self.assertEqual(reads, ["1", "2"])                    # ep2 once, by Index next; the pass skipped it
        self.assertEqual(self.w._status["pass_handled"], 1)    # Index next's file not counted in the pass

    def test_read_again_mid_pass_reads_between_files_and_keeps_the_pass(self):
        # Read again is read between files like Index next: it doesn't end the
        # pass, re-plan the library and count from 0.
        reads, real, plans, real_plan = [], X.ingest_item, [], W.plan

        def spy(item, *a, **kw):
            reads.append(item.rating_key)
            if len(reads) == 1:
                self.w.queue_reread(self.paths[0], "1")      # Read again while the pass reads ep1
            return real(item, *a, **kw)

        def plan_spy(entries, *a, **kw):
            if len(entries) > 1:
                plans.append(len(entries))
            return real_plan(entries, *a, **kw)

        self.w.set_scope("folder", self.media)
        with mock.patch.object(X, "ingest_item", spy), mock.patch.object(W, "plan", plan_spy):
            self.w._tick()
        self.assertEqual(reads, ["1", "1", "2"])               # ep1 again, then the pass carries on
        self.assertEqual(plans, [2])                           # planned once: no new pass
        self.assertEqual(self.w._status["pass_handled"], 2)    # the reread isn't the pass's
        self.assertEqual(self.w._status["pass_files"], 2)
        self.assertEqual(self.w._reread, [])
        self.assertEqual(self.files()["ep1.mkv"], ("indexed", I.INGEST_VERSION))

    def test_read_again_of_the_file_being_read_again_is_kept(self):
        # A second Read again while the first is read (the file replaced
        # meanwhile) isn't dropped with the first.
        reads, real = [], X.ingest_item

        def spy(item, *a, **kw):
            reads.append(item.rating_key)
            if len(reads) == 1:
                self.w.queue_reread(self.paths[0], "1")
            elif len(reads) == 2:
                self.w.queue_reread(self.paths[0], "1")      # again, during the reread
            return real(item, *a, **kw)

        self.w.set_scope("folder", self.media)
        with mock.patch.object(X, "ingest_item", spy):
            self.w._tick()
        self.assertEqual(reads, ["1", "1", "1", "2"])

    def test_read_again_mid_pass_waits_for_playback(self):
        reads, real = [], X.ingest_item

        def spy(item, *a, **kw):
            reads.append(item.rating_key)
            if len(reads) == 1:
                self.w.queue_reread(self.paths[0], "1")
                self.src.active = 1                            # something starts playing
            return real(item, *a, **kw)

        self.w.set_scope("folder", self.media)
        with mock.patch.object(X, "ingest_item", spy):
            t = threading.Thread(target=self.w._tick, daemon=True)
            t.start()
            for _ in range(200):
                if self.w.view()["status"]["state"] == "paused":
                    break
                time.sleep(0.02)
            self.assertEqual(self.w.view()["status"]["state"], "paused")
            self.assertEqual(reads, ["1"])                     # the reread waits
            self.src.active = 0
            self.w._wake.set()
            t.join(10)
        self.assertEqual(reads, ["1", "1", "2"])

    # ----- read on open -----

    def test_opened_file_reads_with_scope_off(self):
        st = self.w.open_read("2", self.paths[1], "Ep two")
        self.assertEqual(st, {"state": "queued", "ahead": 0})
        self.w._tick()
        self.assertEqual(self.files(), {"ep2.mkv": ("indexed", I.INGEST_VERSION)})
        self.assertIsNone(self.w.read_state(self.paths[1]))
        self.assertIsNone(self.w.open_read("2", self.paths[1], "Ep two"))    # done: nothing to queue

    def test_opened_files_queue_newest_first_and_keep_their_place(self):
        self.w.open_read("1", self.paths[0], "Ep one")
        self.w.open_read("2", self.paths[1], "Ep two")
        self.assertEqual(self.w.read_state(self.paths[1]), {"state": "queued", "ahead": 0})
        self.assertEqual(self.w.read_state(self.paths[0]), {"state": "queued", "ahead": 1})
        self.w.open_read("1", self.paths[0], "Ep one")                     # reopened: same place
        self.assertEqual(self.w.read_state(self.paths[0]), {"state": "queued", "ahead": 1})

    def test_opened_file_goes_before_the_scope_and_index_next(self):
        order, real = [], X.ingest_item

        def spy(item, *a, **kw):
            order.append(item.rating_key)
            return real(item, *a, **kw)

        self.w.set_scope("folder", self.media)
        self.w.queue_next("1", "movie", "Ep one")
        self.w.open_read("2", self.paths[1], "Ep two")
        with mock.patch.object(X, "ingest_item", spy):
            self.w._tick()
        self.assertEqual(order, ["2", "1"])                   # each read once

    def test_opened_file_reads_during_playback(self):
        # Run during playback covers background work: someone is waiting for this one.
        self.src.active = 1
        self.w.set_scope("folder", self.media)
        t = threading.Thread(target=self.w._tick, daemon=True)
        t.start()
        for _ in range(100):
            if self.w.view()["status"]["state"] == "paused":
                break
            time.sleep(0.02)
        self.assertEqual(self.w.view()["status"]["state"], "paused")
        self.w.open_read("2", self.paths[1], "Ep two")
        for _ in range(200):
            if "ep2.mkv" in self.files() and not self.w._opened and self.w.view()["status"]["state"] == "paused":
                break
            time.sleep(0.05)
        self.assertEqual(self.files(), {"ep2.mkv": ("indexed", I.INGEST_VERSION)})   # ep1 still waits
        self.assertEqual(self.w.view()["status"]["state"], "paused")
        self.w.set_scope("off")
        t.join(5)

    def test_opened_meanwhile_is_not_dropped(self):
        # B opened while A is read: A leaves the queue when done, not B.
        seen, real = [], X.ingest_item

        def spy(item, *a, **kw):
            if not seen:
                seen.append(1)
                self.w.open_read("1", self.paths[0], "Ep one")
            return real(item, *a, **kw)

        self.w.open_read("2", self.paths[1], "Ep two")
        with mock.patch.object(X, "ingest_item", spy):
            self.w._tick()
        self.assertEqual(self.files(), {"ep1.mkv": ("indexed", I.INGEST_VERSION),
                                        "ep2.mkv": ("indexed", I.INGEST_VERSION)})
        self.assertEqual(self.w._opened, [])

    def test_match_on_downloads_a_missing_model(self):
        # Model removed, switch on, library already matched: it's still downloaded.
        self.w._match_on = True
        with mock.patch.object(W.L, "model_on_disk", return_value=False), \
                mock.patch.object(W.L, "fetch_model") as fetch, mock.patch.object(self.w, "_do_match"):
            self.w._ensure_model()
        fetch.assert_called_once()
        self.assertEqual(self.w._match["state"], "idle")
        with mock.patch.object(W.L, "model_on_disk", return_value=False), \
                mock.patch.object(W.L, "fetch_model", side_effect=OSError("no network")):
            self.w._ensure_model()
        self.assertEqual(self.w._match["state"], "error")
        with mock.patch.object(W.L, "model_on_disk", return_value=False), mock.patch.object(W.L, "fetch_model") as fetch:
            self.w._ensure_model()                     # waits for retry_at
        fetch.assert_not_called()

    def test_ocr_off_clears_opened(self):
        self.w.open_read("2", self.paths[1], "Ep two")
        with mock.patch.object(X, "OCR_ENABLED", True):
            self.w.set_ocr(False)
        self.assertEqual(self.w._opened, [])

    def test_reading_state_has_progress(self):
        seen, real = [], X.ingest_item

        def spy(item, *a, **kw):
            seen.append(self.w.read_state(self.paths[1]))
            return real(item, *a, **kw)

        self.w.open_read("2", self.paths[1], "Ep two")
        with mock.patch.object(X, "ingest_item", spy):
            self.w._tick()
        self.assertEqual(seen[0]["state"], "reading")
        self.assertIn("eta", seen[0])

    def test_changed_file_is_read_again(self):
        self.pass_()
        os.utime(self.paths[0], ns=(time.time_ns(), time.time_ns() + 10**9))
        con = self.con()
        try:
            q, _ = W.plan(self.src.entries("folder"), con)
        finally:
            con.close()
        self.assertEqual([e["rating_key"] for e in q], ["1"])

    def test_new_sidecar_reads_the_item_again_from_stored_tracks(self):
        self.pass_()
        con = self.con()
        try:
            self.assertEqual(con.execute("SELECT sidecars FROM files WHERE path = ?",
                                         (self.paths[0],)).fetchone()[0], "")
            side = self.paths[0][:-4] + ".en.srt"
            with open(side, "w") as f:
                f.write("1\n00:00:01,000 --> 00:00:02,000\nHello.\n")
            self.addCleanup(os.remove, side)
            q, s = W.plan(self.src.entries("folder"), con)
        finally:
            con.close()
        self.assertEqual([(e["rating_key"], e["sidecar_changed"], e["cheap"]) for e in q], [("1", True, True)])
        self.assertEqual(s["sidecar_changed"], 1)
        with mock.patch.object(X, "extract", side_effect=AssertionError("whole-file read")):
            self.w._tick()
        con = self.con()
        try:
            # Plex doesn't list the new file yet: pending, so the next pass looks again.
            fp = con.execute("SELECT sidecars FROM files WHERE path = ?", (self.paths[0],)).fetchone()[0]
            self.assertTrue(fp.startswith("pending1:"), fp)
            q, _ = W.plan(self.src.entries("folder"), con)
            self.assertEqual([e["rating_key"] for e in q], ["1"])
            # Once Plex lists it as an external track, the fingerprint settles.
            self.src.items["1"].part["streams"].append(
                {"type": "3", "id": 300, "subtitle_language_code": "eng", "subtitle_codec": "srt",
                 "subtitle_location": "external", "title": ""})
            with mock.patch.object(X, "extract", return_value=({"300": ""}, None, None)):
                self.w._tick()
            q, _ = W.plan(self.src.entries("folder"), con)
        finally:
            con.close()
        self.assertEqual(q, [])

    def test_sidecar_plex_never_lists_settles_after_a_few_passes(self):
        self.pass_()
        side = self.paths[0][:-4] + ".en.srt"
        with open(side, "w") as f:
            f.write("1\n00:00:01,000 --> 00:00:02,000\nHello.\n")
        self.addCleanup(os.remove, side)
        seen = []
        with mock.patch.object(X, "extract", side_effect=AssertionError("whole-file read")):
            for _ in range(X.PENDING_TRIES + 3):
                con = self.con()
                try:
                    q, _ = W.plan(self.src.entries("folder"), con)
                finally:
                    con.close()
                seen.append(len(q))
                self.w._tick()
        # The change itself, then PENDING_TRIES more looks while pending, then settled.
        self.assertEqual(seen, [1] * (X.PENDING_TRIES + 1) + [0, 0])

    def test_skipped_track_leaves_the_index(self):
        self.pass_()
        con = self.con()
        try:
            ids = {r[0] for r in con.execute("SELECT stream_id FROM media WHERE path = ?", (self.paths[0],))}
            self.assertEqual(ids, {"101"})                 # the jpn-tagged translation
            con.execute("INSERT INTO track_skips (path, stream_id, created_at) VALUES (?, '101', 0)",
                        (self.paths[0],))
        finally:
            con.close()
        self.w.queue_reread(self.paths[0], "1")
        self.w._do_reread()
        con = self.con()
        try:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM media WHERE path = ?", (self.paths[0],)).fetchone()[0], 0)
            self.assertEqual(con.execute("SELECT state FROM files WHERE path = ?", (self.paths[0],)).fetchone()[0],
                             "no_text")
        finally:
            con.close()

    def test_show_bump_reads_that_show_first(self):
        self.w.bump("1")
        self.assertEqual(self.w._bumps, [])            # Off: no background reads
        self.w.set_scope("folder", self.media)
        self.assertTrue(self.w.bump("77"))
        self.assertFalse(self.w.bump("77"))            # already waiting
        con = self.con()
        try:
            self.w._do_bump(con)
        finally:
            con.close()
        self.assertFalse(self.w.bump("77"))            # bumped minutes ago
        self.assertEqual(sorted(self.files()), ["ep1.mkv", "ep2.mkv"])   # FakeSource lists both for any show
        self.assertFalse(self.w.bump("x"))

    def test_stop_finishes_the_current_file(self):
        self.w.set_scope("folder", self.media)
        real = X.ingest_item

        def slow(item, *a, **kw):
            if item.rating_key == "1":
                self.w.stop()                            # Stop pressed mid-read
                self.assertEqual(self.w.view()["status"]["state"], "stopping")
            return real(item, *a, **kw)

        with mock.patch.object(X, "ingest_item", slow):
            self.w._tick()
        self.assertEqual(self.files(), {"ep1.mkv": ("indexed", I.INGEST_VERSION)})
        self.assertEqual(self.w.view()["scope"]["scope"], "off")

    def test_scope_survives_a_restart(self):
        self.w.set_scope("show", "500", "Feather Town")
        w2 = W.Worker(self.src, open_index=lambda: IX.open_index(self.db))
        with mock.patch.object(threading.Thread, "start"):
            w2.start()
        self.assertEqual(w2.view()["scope"], {"scope": "show", "key": "500", "label": "Feather Town"})

    def test_ocr_switch_is_saved_and_survives_a_restart(self):
        """The /admin OCR switch: saved beside the scope; it sets the
        flag the indexer reads, and wakes the worker when it changes."""
        with mock.patch.object(X, "OCR_ENABLED", False):
            self.w.set_ocr(True)
            self.assertTrue(X.OCR_ENABLED)
            self.assertTrue(self.w.view()["ocr"])
            self.assertTrue(self.w._wake.is_set())
            X.OCR_ENABLED = False             # as a fresh process would start
            w2 = W.Worker(self.src, open_index=lambda: IX.open_index(self.db))
            with mock.patch.object(threading.Thread, "start"):
                w2.start()
            self.assertTrue(X.OCR_ENABLED)
            w2.set_ocr(False)
            self.assertFalse(w2.view()["ocr"])

    def test_waits_while_anyone_streams(self):
        self.src.active = 1
        self.w.set_scope("folder", self.media)
        t = threading.Thread(target=self.w._tick, daemon=True)
        t.start()
        time.sleep(0.3)
        v = self.w.view()["status"]
        self.assertEqual((v["state"], v["paused"]), ("paused", "1 stream playing"))
        self.assertEqual(self.files(), {})
        self.src.active = None                           # Tautulli down: still paused
        time.sleep(0.1)
        self.assertIn("activity unknown", self.w.view()["status"]["paused"])
        self.src.active = 0
        t.join(30)
        self.assertEqual(len(self.files()), 2)

    def test_run_anyway_ignores_streams_until_the_scope_changes(self):
        self.src.active = 2
        self.w.set_scope("folder", self.media)
        t = threading.Thread(target=self.w._tick, daemon=True)
        t.start()
        time.sleep(0.3)
        self.assertEqual(self.w.view()["status"]["state"], "paused")
        self.w.run_anyway()
        t.join(30)
        self.assertEqual(len(self.files()), 2)
        self.assertTrue(self.w.view()["status"]["run_anyway"])
        self.w.stop()                                    # a new run pauses again
        self.assertFalse(self.w.view()["status"]["run_anyway"])

    def test_up_next_lists_opened_and_read_again(self):
        # /admin lists a film opened (read on open), whose Clip screen says
        # "Dialogue queued · 1 ahead".
        self.w._opened = [{"title": "Redrock (2011)", "real": "/m/Redrock.mkv"}]
        self.w._reread = [("/m/ep1.mkv", "1")]
        self.assertEqual(self.w.view()["first"], [{"title": "Redrock (2011)", "why": "opened"},
                                                  {"title": "ep1.mkv", "why": "reread"}])
        self.w._opened, self.w._reread = [], []
        self.assertEqual(self.w.view()["first"], [])

    def test_card_says_it_pauses_after_this_title(self):
        # After Wait again (or a stream starting mid-read) the title
        # under way finishes first; the card says so.
        seen, real = [], X.ingest_item

        def spy(item, *a, **kw):
            if not seen:
                seen.append(self.w.view()["status"]["pauses_after"])        # nothing playing
                self.src.active = 1
                self.w.__dict__.pop("_playing", None)
                self.w._run_anyway = True
                seen.append(self.w.view()["status"]["pauses_after"])        # Run anyway: reads through
                self.w._run_anyway = False                                  # Wait again
                seen.append(self.w.view()["status"]["pauses_after"])
                self.src.active = 0                                         # asked again only after PLAYING_TTL
                seen.append(self.w.view()["status"]["pauses_after"])
                self.w.__dict__.pop("_playing", None)
                seen.append(self.w.view()["status"]["pauses_after"])
            return real(item, *a, **kw)

        self.w.set_scope("folder", self.media)
        with mock.patch.object(X, "ingest_item", spy):
            self.w._tick()
        self.assertEqual(seen, [False, False, True, True, False])
        self.assertFalse(self.w.view()["status"]["pauses_after"])           # idle

    def test_pass_planning_counts_its_files(self):
        # The pass's own plan reports its progress, so the card reads
        # "Checking the library · 4,200 of 21,000 files".
        seen, real = [], W.plan

        def plan_spy(entries, con, want=W.WANT, streams=None, progress=None):
            if len(entries) > 1:
                self.assertIsNotNone(progress)
                progress(50, 120)
                st = self.w.view()["status"]
                seen.append((st["state"], st["planned"], st["plan_total"]))
            return real(entries, con, want, streams, progress)

        self.w.set_scope("folder", self.media)
        with mock.patch.object(W, "plan", plan_spy):
            self.w._tick()
        self.assertEqual(seen[0], ("scanning", 50, 120))
        st = self.w.view()["status"]
        self.assertEqual((st["planned"], st["plan_total"]), (None, None))   # gone once reading

    def test_keep_reading_during_playback_is_saved(self):
        self.assertFalse(self.w.view()["run_during_playback"])     # default: Off (pause)
        self.w.set_run_during_playback(True)
        self.src.active = 2
        self.w.set_scope("folder", self.media)
        t = threading.Thread(target=self.w._tick, daemon=True)
        t.start()
        t.join(30)
        self.assertEqual(len(self.files()), 2)                    # never paused
        self.assertIsNone(self.w.view()["status"]["paused"])
        w2 = W.Worker(self.src, open_index=lambda: IX.open_index(self.db))
        with mock.patch.object(w2, "_thread", None), mock.patch("threading.Thread"):
            w2.start()                                            # a restart keeps it
        self.assertTrue(w2.view()["run_during_playback"])
        self.w.set_run_during_playback(False)
        self.assertFalse(self.w.view()["run_during_playback"])

    def test_errors_are_recorded_skipped_and_retried(self):
        self.src.fail = {"2"}
        self.pass_()
        self.assertEqual(self.files()["ep2.mkv"][0], "error")
        con = self.con()
        try:
            rows = W.gap_rows(con)
            self.assertEqual((len(rows), rows[0]["state"], rows[0]["rating_key"]), (1, "error", "2"))
            self.assertIn("not found", rows[0]["note"])
            # Named from the listing even though the item's own lookup failed.
            self.assertEqual((rows[0]["show_key"], rows[0]["show_title"], rows[0]["title"], rows[0]["reason"]),
                             ("100", "Show", "S01E02 · Ep 2", "error"))
            q, s = W.plan(self.src.entries("folder"), con)
            self.assertEqual((q, s["errors"]), ([], 1))
            self.src.fail = set()
            self.assertEqual(W.retry_errors(con), 1)
        finally:
            con.close()
        self.w._tick()
        self.assertEqual(self.files()["ep2.mkv"][0], "indexed")

    def died(self, path, tries, mtime=None):
        """As if the process was killed mid-read `tries` times (the attempts row is all that's left)."""
        con = self.con()
        try:
            con.execute("INSERT OR REPLACE INTO attempts VALUES (?,?,?,?,?)",
                        (path, W.WANT, os.stat(path).st_mtime_ns if mtime is None else mtime, tries, time.time()))
        finally:
            con.close()

    def attempts(self):
        con = self.con()
        try:
            return con.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]
        finally:
            con.close()

    def test_shutdown_mid_read_is_not_a_crash(self):
        """A deploy during a long read doesn't count as a death (two would
        make the film an error row)."""
        seen, real = [], X.ingest_item

        def mid_read(item, *a, **kw):
            seen.append(self.attempts())          # counted before the read
            self.w.shutdown()                     # docker compose up -d, mid-read
            seen.append(self.attempts())          # taken back
            return real(item, *a, **kw)
        with mock.patch.object(X, "ingest_item", mid_read):
            self.pass_()
        self.assertEqual(seen[:2], [1, 0])
        self.assertIsNone(self.w._reading)
        self.w.shutdown()                         # nothing being read: a no-op

    def test_file_that_keeps_killing_the_worker_becomes_an_error(self):
        self.died(os.path.realpath(self.paths[1]), W.MAX_TRIES)
        with mock.patch.object(X, "ingest_item", wraps=X.ingest_item) as ing:
            self.pass_()
        self.assertEqual(ing.call_count, 1)                  # ep1 only: ep2 isn't read again
        self.assertEqual(self.files()["ep1.mkv"][0], "indexed")
        self.assertEqual(self.files()["ep2.mkv"][0], "error")
        con = self.con()
        try:
            rows = W.gap_rows(con)
            self.assertIn("mid-read", rows[0]["note"])
            q, s = W.plan(self.src.entries("folder"), con)
            self.assertEqual((q, s["errors"]), ([], 1))     # later passes skip it
        finally:
            con.close()
        self.assertEqual(self.attempts(), 0)

    def test_one_death_gets_another_try(self):
        self.died(os.path.realpath(self.paths[1]), 1)
        self.pass_()
        self.assertEqual(self.files()["ep2.mkv"][0], "indexed")
        self.assertEqual(self.attempts(), 0)                 # a finished read clears its count

    def test_a_changed_file_starts_its_count_again(self):
        self.died(os.path.realpath(self.paths[1]), W.MAX_TRIES, mtime=1)
        self.pass_()
        self.assertEqual(self.files()["ep2.mkv"][0], "indexed")

    def test_retry_errors_clears_crash_counts(self):
        self.died(os.path.realpath(self.paths[1]), W.MAX_TRIES)
        self.pass_()
        con = self.con()
        try:
            self.assertEqual(W.retry_errors(con), 1)
        finally:
            con.close()
        self.w._tick()
        self.assertEqual(self.files()["ep2.mkv"][0], "indexed")

    def test_attempt_is_counted_before_the_read(self):
        path = os.path.realpath(self.paths[0])
        seen = []

        def spy(*a, **k):
            con = self.con()
            try:
                seen.append(con.execute("SELECT tries FROM attempts WHERE path = ?", (path,)).fetchone())
            finally:
                con.close()
            return real(*a, **k)
        real = X.ingest_item
        with mock.patch.object(X, "ingest_item", side_effect=spy):
            self.pass_()
        self.assertEqual(seen[0], (1,))                      # on disk while the read runs

    def test_everything_starts_without_an_estimate(self):
        # Switching Background index on is the opt-in.
        self.w.set_scope("all")
        self.assertEqual(self.w.view()["scope"]["label"], "Everything")
        self.w.set_scope("off")
        with self.assertRaises(W.ScopeError):
            self.w.set_scope("folder", "/somewhere/else")

    def test_estimate_counts_bytes_to_read(self):
        self.pass_()
        os.utime(self.paths[1], ns=(time.time_ns(), time.time_ns() + 10**9))
        self.w.estimate("folder", self.media)
        for _ in range(100):
            if self.w.view()["estimate"]["state"] != "running":
                break
            time.sleep(0.05)
        e = self.w.view()["estimate"]
        self.assertEqual((e["state"], e["items"], e["done"], e["read"], e["read_bytes"]),
                         ("done", 2, 1, 1, os.path.getsize(self.paths[1])))
        self.assertEqual(e["mbps"], W.DEFAULT_MBPS)
        self.assertFalse(e["measured"])

    def test_reclean_uses_stored_raw_tracks(self):
        self.pass_()
        self.w.stop()
        con = self.con()
        try:
            con.execute("UPDATE files SET ingest_version = 1")
            self.assertEqual(W.counts(con)["stale"], 2)
            q, s = W.plan(self.src.entries("folder"), con)
            self.assertEqual(s["reclean"], 2)
        finally:
            con.close()
        with mock.patch.object(X, "extract", side_effect=AssertionError("re-clean must not read")):
            self.w.request_reclean()
            self.w._do_reclean()
        rc = self.w.view()["reclean"]
        self.assertEqual((rc["state"], rc["done"], rc["need_read"]), ("done", 2, 0))
        self.assertEqual(self.files()["ep1.mkv"][1], I.INGEST_VERSION)

    def test_reclean_leaves_rows_without_raw_tracks(self):
        self.pass_()
        shutil.rmtree(X.RAW_DIR)
        X._mem_raw.clear()
        con = self.con()
        try:
            con.execute("UPDATE files SET ingest_version = 1")
        finally:
            con.close()
        self.w.request_reclean()
        self.w._do_reclean()
        rc = self.w.view()["reclean"]
        self.assertEqual((rc["need_read"], rc["files"][0]["why"]), (2, "no stored tracks"))
        # Read again: whatever the scope, both files are read and current.
        self.w.stop()
        self.assertEqual(self.w.request_reread(), 2)
        self.w._do_reread()
        self.assertEqual(set(self.files().values()), {("indexed", I.INGEST_VERSION)})
        self.assertTrue(all(X.has_raw(p, os.stat(p).st_mtime_ns) for p in self.paths))

    def test_read_again_survives_a_restart(self):
        """The reread list is in memory; the row is marked stale
        when queued, so a new worker's pass still reads the file."""
        self.pass_()
        self.w.stop()
        X.forget_raw(self.paths[0])
        self.w.queue_reread(self.paths[0], "1")
        self.assertEqual(self.files()["ep1.mkv"][1], 0)
        self.w = W.Worker(self.src, open_index=lambda: IX.open_index(self.db))    # restart: list gone
        self.assertEqual(self.w._reread, [])
        read = []
        real = X.ingest_item
        def spy(item, *a, **k):
            if k.get("read", True):
                read.append(item.src)
            return real(item, *a, **k)
        with mock.patch.object(X, "ingest_item", side_effect=spy):
            self.pass_()
        self.assertEqual(read, [self.paths[0]])
        self.assertEqual(self.files()["ep1.mkv"], ("indexed", I.INGEST_VERSION))

    def test_estimate_and_reclean_end_when_the_index_cant_open(self):
        """An open that fails ends both, instead of "running" until a restart."""
        import sqlite3
        boom = mock.Mock(side_effect=sqlite3.OperationalError("database is locked"))
        self.w.open_index = boom
        self.w.estimate("folder", self.media)
        for _ in range(100):
            if self.w.view()["estimate"]["state"] != "running":
                break
            time.sleep(0.02)
        self.assertEqual(self.w.view()["estimate"]["state"], "error")
        self.w.request_reclean()
        with self.assertRaises(sqlite3.OperationalError):
            self.w._do_reclean()
        self.assertEqual(self.w._reclean["state"], "done")
        self.w.request_reclean()
        self.assertTrue(self.w._reclean_req)            # a new request is taken


    def _upgrade_ep1(self):
        """Radarr/Sonarr swapped ep1 for a new file: same rating key, new path."""
        new = os.path.join(self.tmp, "ep1-upgraded.mkv")
        shutil.copy(self.paths[0], new)
        it = plex_item(new, TRANSLATED, seconds=60)
        it.rating_key = "1"
        self.src.items["1"] = it
        return new

    def paths_indexed(self):
        con = self.con()
        try:
            return ({os.path.basename(r[0]) for r in con.execute("SELECT path FROM files")},
                    {os.path.basename(r[0]) for r in con.execute("SELECT DISTINCT path FROM media")})
        finally:
            con.close()

    def test_upgraded_file_replaces_the_old_rows(self):
        """An upgraded file's old path doesn't keep its rows."""
        self.pass_()
        self._upgrade_ep1()
        self.w._tick()
        files, media = self.paths_indexed()
        self.assertEqual(files, {"ep1-upgraded.mkv", "ep2.mkv"})
        self.assertEqual(media, {"ep1-upgraded.mkv", "ep2.mkv"})

    def test_reclean_read_again_settles_an_upgraded_file(self):
        """Re-clean → Read again doesn't loop on an upgraded file: the read
        indexes the new path, and the old row (from older rules) goes."""
        self.pass_()
        self.w.stop()
        self._upgrade_ep1()
        con = self.con()
        try:
            con.execute("UPDATE files SET ingest_version = 1")
        finally:
            con.close()
        self.w.request_reclean()
        self.w._do_reclean()
        rc = self.w.view()["reclean"]
        self.assertEqual((rc["need_read"], rc["files"][0]["why"]), (1, "file changed"))
        self.assertEqual(self.w.request_reread(), 1)
        self.w._do_reread()
        con = self.con()
        try:
            self.assertEqual(W.counts(con)["stale"], 0)
        finally:
            con.close()
        self.assertNotIn("ep1.mkv", self.paths_indexed()[0])
        self.w.request_reclean()                       # nothing left: no loop
        self.w._do_reclean()
        self.assertEqual(self.w.view()["reclean"]["total"], 0)

    def test_reclean_drops_the_old_row_when_the_new_file_is_indexed(self):
        """A leftover row for the old path, the new file already current:
        Re-clean drops the old path without a read."""
        self.pass_()
        self.w.stop()
        self._upgrade_ep1()
        self.pass_()
        con = self.con()
        try:                                           # the leftover row
            con.execute("INSERT INTO files (path, language, mtime_ns, rating_key, state, ingest_version,"
                        " done_at) VALUES (?, 'eng', 1, '1', 'indexed', 1, 0)", (self.paths[0],))
        finally:
            con.close()
        self.w.stop()
        with mock.patch.object(X, "extract", side_effect=AssertionError("no read")):
            self.w.request_reclean()
            self.w._do_reclean()
        rc = self.w.view()["reclean"]
        self.assertEqual((rc["done"], rc["need_read"]), (1, 0))
        self.assertNotIn("ep1.mkv", self.paths_indexed()[0])

    def _ghost_rows(self):
        """Rows for two files Plex doesn't list: one deleted from the mounted
        library folder, one on a drive that isn't mounted."""
        gone, unmounted = os.path.join(self.media, "deleted.mkv"), "/nonexistent-drive/show/ep.mkv"
        con = self.con()
        try:
            for p, rk in ((gone, "98"), (unmounted, "99")):
                con.execute("INSERT INTO files (path, language, mtime_ns, rating_key, state, ingest_version,"
                            " done_at) VALUES (?, 'eng', 1, ?, 'no_text', 1, 0)", (p, rk))
        finally:
            con.close()
        self.src.fail |= {"98", "99"}
        return gone, unmounted

    def test_everything_pass_drops_rows_for_deleted_files(self):
        """Rows for items deleted in Plex are dropped (left in place they
        count as read for good); an unmounted drive must not count as deleted."""
        gone, unmounted = self._ghost_rows()
        self.pass_("all")
        con = self.con()
        try:
            paths = {p for (p,) in con.execute("SELECT path FROM files")}
            k = W.counts(con)
        finally:
            con.close()
        self.assertNotIn(gone, paths)
        self.assertIn(unmounted, paths)
        self.assertEqual(k["library_files"], 2)          # the two listed files

    def test_folder_pass_drops_nothing(self):
        gone, _ = self._ghost_rows()
        self.pass_()
        con = self.con()
        try:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM files WHERE path = ?", (gone,)).fetchone()[0], 1)
            self.assertIsNone(W.counts(con)["library_files"])
        finally:
            con.close()

    def test_reclean_drops_a_deleted_file_instead_of_failing(self):
        gone, unmounted = self._ghost_rows()
        self.w.request_reclean()
        self.w._do_reclean()
        rc = self.w.view()["reclean"]
        self.assertEqual((rc["dropped"], rc["failed"]), (1, 1))     # the unmounted one still fails, kept
        self.assertNotIn("deleted.mkv", self.files())

    def test_no_text_file_recleans_without_a_read(self):
        """PGS-only files store no raw tracks; a rules bump must
        re-clean them without asking for a read."""
        it = self.src.items["1"]
        it.part = {"streams": [s for s in it.part["streams"] if str(s["type"]) != "3"]}
        self.pass_()
        con = self.con()
        try:
            con.execute("UPDATE files SET ingest_version = 1")
        finally:
            con.close()
        self.w.stop()
        with mock.patch.object(X, "extract", side_effect=AssertionError("no read")):
            self.w.request_reclean()
            shutil.rmtree(X.RAW_DIR, ignore_errors=True)   # ep2's stored tracks gone too
            X._mem_raw.clear()
            self.w._do_reclean()
        rc = self.w.view()["reclean"]
        self.assertEqual((rc["done"], rc["need_read"]), (1, 1))
        self.assertEqual(self.files()["ep1.mkv"], ("no_text", I.INGEST_VERSION))


class PlexSourceTest(unittest.TestCase):
    def test_folder_scope_lists_only_that_location_oldest_first(self):
        def plex(path):
            if path == "/library/sections":
                return {"MediaContainer": {"Directory": [
                    {"key": "1", "type": "show", "title": "Shows",
                     "Location": [{"path": "/data/media/shows"}, {"path": "/data/tv/series"}]},
                    {"key": "2", "type": "artist", "title": "Music", "Location": [{"path": "/data/music"}]}]}}
            assert path.startswith("/library/sections/1/all?type=4&X-Plex-Container-Start=0"), path
            ep = lambda rk, f, added: {"ratingKey": rk, "type": "episode", "grandparentTitle": "Feather Town",
                                       "parentIndex": 1, "index": int(rk), "addedAt": added,
                                       "Media": [{"Part": [{"file": f, "size": 100}]}]}
            return {"MediaContainer": {"totalSize": 3, "Metadata": [
                ep("3", "/data/tv/series/b.mkv", 30), ep("1", "/data/media/shows/a.mkv", 10),
                ep("2", "/data/tv/series/a.mkv", 20)]}}

        src = W.PlexSource(plex)
        self.assertEqual([f["path"] for f in src.folders()], ["/data/media/shows", "/data/tv/series"])
        got = src.entries("folder", "/data/tv/series")
        self.assertEqual([(e["rating_key"], e["title"]) for e in got],
                         [("2", "Feather Town S01E02"), ("3", "Feather Town S01E03")])
        with mock.patch.object(MS.plex, "_sessions", lambda: [{}, {}]):
            self.assertEqual(src.sessions(), 2)



class NoTextReasonTest(unittest.TestCase):
    def item(self, *subs):
        return SimpleNamespace(part={"streams": [{"type": "3", "id": i, "subtitle_codec": codec,
                                                  "subtitle_language_code": lang}
                                                 for i, (codec, lang) in enumerate(subs)]})

    def test_reasons(self):
        self.assertEqual(X.no_text_reason(self.item()), "no subtitles")
        self.assertEqual(X.no_text_reason(self.item(("pgs", "eng"), ("pgs", "fre"))), "image subtitles only (pgs)")
        self.assertEqual(X.no_text_reason(self.item(("pgs", "eng"), ("srt", "fre"), ("srt", "spa"))),
                         "text subtitles only in fre, spa")



class ReadClockTest(unittest.TestCase):
    """Time left for a read on open."""

    def test_guess_from_bytes_and_runtime_before_any_progress(self):
        c = W.ReadClock(duration=6000, nbytes=20e9, mbps=500, ocr_rate=0.01, now=0)
        self.assertAlmostEqual(c.eta(now=0), 40 + 60)          # 20 GB at 500 MB/s, 100 min at 0.01

    def test_copy_rate_then_ocr_rate(self):
        c = W.ReadClock(duration=6000, nbytes=20e9, mbps=500, ocr_rate=0.01, now=0)
        c.step("copy", 0.5, now=10)                            # copying twice as fast as the guess
        c.BLEND = 1.0                                          # no settling: the raw figure
        self.assertAlmostEqual(c.eta(now=10), 10 + 60)
        c.step("ocr", 0.0, now=20)
        c.step("ocr", 0.25, now=50)                            # OCR at 30 s per quarter
        self.assertAlmostEqual(c.eta(now=50), 90)

    def test_settles_instead_of_swinging(self):
        c = W.ReadClock(duration=6000, nbytes=None, mbps=None, ocr_rate=0.01, now=0)
        c.step("ocr", 0.0, now=0)
        self.assertAlmostEqual(c.eta(now=0), 60)
        c.step("ocr", 0.06, now=4)                             # a slow start: raw 62.7 s
        first = c.eta(now=4)
        self.assertLess(abs(first - 56), abs(first - 62.7) + 3)
        c.step("ocr", 0.5, now=60)                             # raw 60 s; counted down ~0
        later = c.eta(now=60)
        self.assertGreater(later, 0)
        self.assertLess(later, 60)

    def test_picture_count_guides_the_ocr_guess(self):
        c = W.ReadClock(duration=6000, nbytes=None, mbps=None, ocr_rate=0.01, per_picture=0.1, now=0)
        self.assertAlmostEqual(c.ocr_guess(), 60)                     # runtime x rate until the count is in
        c.step("copy", 1.0, now=30)
        c.step("count", 1500, now=30)
        self.assertAlmostEqual(c.ocr_guess(), 150)                    # 1,500 pictures x 0.1 s
        c.step("ocr", 0.0, now=30)
        c.step("ocr", 1.0, now=180)
        self.assertAlmostEqual(c.seconds_per_picture(now=180), 0.1)

    def test_no_basis_no_figure(self):
        c = W.ReadClock(duration=0, nbytes=None, mbps=None, ocr_rate=None, now=0)
        self.assertIsNone(c.eta(now=1))
        self.assertEqual(c.progress(now=1), 0.0)

    def test_bar_never_goes_back(self):
        c = W.ReadClock(duration=6000, nbytes=20e9, mbps=500, ocr_rate=0.01, now=0)
        ps = []
        for t, ph, f in [(5, "copy", .2), (10, "copy", .3), (20, "copy", 1.0), (21, "ocr", .0), (30, "ocr", .05),
                         (40, "ocr", .1), (60, "ocr", .5), (90, "ocr", .9)]:
            c.step(ph, f, now=t)
            ps.append(c.progress(now=t))
        self.assertEqual(ps, sorted(ps))
        self.assertLess(ps[-1], 1.0)
        self.assertGreater(ps[-1], 0.6)


class RecleanPassEstimate(unittest.TestCase):
    """Titles priced as reads that read nothing, and a fixed per-title cost,
    are corrected from how the pass really goes (uncorrected, a re-clean
    done in about 20 min was shown as 3 h)."""

    def test_time_left_follows_a_pass_that_reads_nothing(self):
        w = W.Worker(mock.Mock(), open_index=lambda: None)
        st = w._status
        st.update(state="reading", pass_files=15173, pass_handled=0, pass_total=40e9, pass_done_bytes=0,
                  pass_active=0.0, pass_light_s=0.0, pass_light_n=0, pass_planned_seen=0, pass_planned_real=0,
                  pass_reads=1000, pass_reads_done=0, pass_ocr=0, pass_ocr_done=0, mbps=120, startup=2.0,
                  ocr_file_seconds=None, current=None)
        self.assertGreater(W._pass_view(st)["seconds_left"], 3600)      # the plan's guess
        for i in range(2000):
            cost = "read" if i % 15 == 0 else None
            w._count_done({"size": 40e6 if cost else 1e9, "cost": cost},
                          {"read": None if cost else False, "started": time.time() - 0.05, "count": True})
        v = W._pass_view(st)
        self.assertAlmostEqual(W.per_item_seconds(st), 0.05, places=2)
        self.assertLess(abs(v["seconds_left"] - 13173 * 0.05), 120, v)   # about 11 min, not hours

    def test_a_pass_that_does_read_keeps_its_reads(self):
        w = W.Worker(mock.Mock(), open_index=lambda: None)
        st = w._status
        st.update(state="reading", pass_files=100, pass_handled=0, pass_total=100 * 1e9, pass_done_bytes=0,
                  pass_active=0.0, pass_light_s=0.0, pass_light_n=0, pass_planned_seen=0, pass_planned_real=0,
                  pass_reads=100, pass_reads_done=0, pass_ocr=0, pass_ocr_done=0, mbps=1000, startup=0.0,
                  ocr_file_seconds=None, current=None)
        for _ in range(30):
            w._count_done({"size": 1e9, "cost": "read"}, {"read": True, "started": time.time() - 1.3, "count": True})
        left = W._pass_view(st)["seconds_left"]
        self.assertTrue(70 * 1.0 < left < 70 * 2.0, left)                # 70 reads of about 1.3 s each


class NoTracksCarried(unittest.TestCase):
    def test_only_files_with_no_tracks_skip_a_rules_change(self):
        con = IX.open_index(":memory:")
        for path, note, side in (("/m/a.mkv", X.NO_TRACKS, "[]"), ("/m/b.mkv", "text subtitles only in fre", "[]"),
                                 ("/m/c.mkv", X.NO_TRACKS, None)):          # no sidecar fingerprint yet: re-checked
            con.execute("INSERT INTO files (path, language, mtime_ns, ingest_version, state, note, done_at, sidecars)"
                        " VALUES (?, 'eng', 1, ?, 'no_text', ?, 0, ?)", (path, I.INGEST_VERSION - 1, note, side))
        self.assertEqual(X.carry_no_tracks(con, "eng"), 1)
        got = dict(con.execute("SELECT path, ingest_version FROM files"))
        self.assertEqual(got, {"/m/a.mkv": I.INGEST_VERSION, "/m/b.mkv": I.INGEST_VERSION - 1,
                               "/m/c.mkv": I.INGEST_VERSION - 1})

    def test_an_ocr_title_that_read_nothing_counts_once(self):
        w = W.Worker(mock.Mock(), open_index=lambda: None)
        st = w._status
        st.update(pass_ocr=10, pass_ocr_done=0, pass_ocr_done_bytes=0, pass_reads=10, pass_total=10e9,
                  pass_handled=0, pass_active=0.0, pass_done_bytes=0, pass_reads_done=0)
        w._count_done({"size": 1e9, "cost": "ocr"}, {"read": None, "started": time.time(), "count": True})
        self.assertEqual(st["pass_ocr"] - st["pass_ocr_done"], 9)

if __name__ == "__main__":
    unittest.main()
