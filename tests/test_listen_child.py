"""Listening in a child process at low priority, threads from the CPU
(listen.Ear, listen_child.py). Whisper is faked by a stand-in
faster_whisper package put first on the child's path, so the same text
must come back through the child as from the same call made in-process.
Run: python3 tools/run_tests.py test_listen_child"""
import importlib
import os
import shutil
import tempfile
import textwrap
import unittest
from unittest import mock

import numpy as np

import listen as L
import listen_child as LC

FAKE = textwrap.dedent('''
    import os
    from types import SimpleNamespace as N

    class WhisperModel:
        def __init__(self, path, device=None, compute_type=None, cpu_threads=None):
            if os.path.exists(os.path.join(path, "broken")):
                raise OSError("bad model file")
            self.args = (path, device, compute_type, cpu_threads)

        def transcribe(self, samples, **kw):
            if len(samples) == 7:
                raise ValueError("seven samples")
            if len(samples) == 9:
                os._exit(3)
            # Text that depends on every sample and every argument: any
            # change in what reaches Whisper changes it.
            words = ["n%d" % len(samples), "s%.9f" % float(samples.astype("float64").sum()),
                     "f%r" % float(samples[0]) if len(samples) else "f-",
                     "k" + ",".join("%s=%r" % kv for kv in sorted(kw.items())),
                     "a%r" % (self.args[1:],), "pid%d" % os.getpid()]
            return iter([N(text=w) for w in words]), None
''')

# The arguments the child must pass to Whisper; the in-process call uses the same.
WHISPER_KW = dict(language="en", beam_size=1, vad_filter=True,
                  condition_on_previous_text=False, temperature=0.0)


class Threads(unittest.TestCase):
    def test_half_the_cpu_1_to_6(self):
        for cpus, want in ((1, 1), (2, 1), (3, 1), (4, 2), (8, 4), (12, 6), (16, 6), (64, 6)):
            self.assertEqual(L.default_threads(cpus), want, cpus)

    def test_cgroup_quota_caps_the_count(self):
        real = open

        def fake_open(path, *a, **k):
            if path == "/sys/fs/cgroup/cpu.max":
                from io import StringIO
                return StringIO("200000 100000\n")
            return real(path, *a, **k)
        with mock.patch("os.sched_getaffinity", return_value=set(range(12))), \
                mock.patch("builtins.open", fake_open):
            self.assertEqual(L.cpu_count(), 2)
            self.assertEqual(L.default_threads(), 1)

    def test_no_quota_uses_the_mask(self):
        real = open

        def fake_open(path, *a, **k):
            if path == "/sys/fs/cgroup/cpu.max":
                from io import StringIO
                return StringIO("max 100000\n")
            return real(path, *a, **k)
        with mock.patch("os.sched_getaffinity", return_value=set(range(12))), \
                mock.patch("builtins.open", fake_open):
            self.assertEqual(L.cpu_count(), 12)

    def test_env_overrides(self):
        try:
            with mock.patch.dict(os.environ, {"WHISPER_THREADS": "3"}):
                self.assertEqual(importlib.reload(L).THREADS, 3)
            with mock.patch.dict(os.environ, {"WHISPER_THREADS": ""}):
                self.assertEqual(importlib.reload(L).THREADS, L.default_threads())
        finally:
            importlib.reload(L)

    def test_transcribe_arguments(self):
        self.assertEqual(LC.TRANSCRIBE, WHISPER_KW)


class Child(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        pkg = os.path.join(self.dir, "lib", "faster_whisper")
        os.makedirs(pkg)
        with open(os.path.join(pkg, "__init__.py"), "w") as f:
            f.write(FAKE)
        self.model = os.path.join(self.dir, "model")
        os.makedirs(self.model)
        env = mock.patch.dict(os.environ, {"PYTHONPATH": os.path.join(self.dir, "lib") + os.pathsep
                                           + os.environ.get("PYTHONPATH", "")})
        env.start()
        self.addCleanup(env.stop)
        fm = mock.patch.object(L, "fetch_model", return_value=self.model)
        fm.start()
        self.addCleanup(fm.stop)
        import sys
        sys.path.insert(0, os.path.join(self.dir, "lib"))
        self.addCleanup(sys.path.remove, os.path.join(self.dir, "lib"))
        sys.modules.pop("faster_whisper", None)
        self.addCleanup(sys.modules.pop, "faster_whisper", None)

    def tearDown(self):
        shutil.rmtree(self.dir)

    def ear(self, threads=3):
        e = L.Ear(threads=threads, root=self.dir)
        self.addCleanup(e.close)
        return e

    def in_app(self, samples, threads=3):
        """The same call made in this process, without the child."""
        from faster_whisper import WhisperModel
        m = WhisperModel(self.model, device="cpu", compute_type="int8", cpu_threads=threads)
        segs, _ = m.transcribe(samples, **WHISPER_KW)
        return " ".join(s.text for s in segs)

    def test_same_text_as_in_app(self):
        e = self.ear()
        rng = np.random.default_rng(5)
        for n in (16000 * 40, 1234, 1, 0):
            x = rng.standard_normal(n).astype(np.float32)
            got, want = e.hear(x), self.in_app(x)
            # Same apart from which process ran it.
            strip = lambda t: " ".join(w for w in t.split() if not w.startswith("pid"))
            self.assertEqual(strip(got), strip(want))
            self.assertNotIn(f"pid{os.getpid()}", got)        # it really ran elsewhere
        self.assertAlmostEqual(e.audio_s, (16000 * 40 + 1234 + 1) / 16000)

    def test_float64_samples_are_sent_as_float32(self):
        e = self.ear()
        x = np.linspace(-1, 1, 500)
        self.assertEqual(e.hear(x).split()[:3], self.in_app(x.astype(np.float32)).split()[:3])

    def test_low_priority_and_threads(self):
        e = self.ear(threads=2)
        with open(f"/proc/{e.p.pid}/stat") as f:
            nice = int(f.read().rsplit(")", 1)[1].split()[16])
        self.assertEqual(nice, os.nice(0) + L.NICE if os.nice(0) + L.NICE <= 19 else 19)
        self.assertIn("'int8', 2)", e.hear(np.zeros(10, np.float32)))

    def test_close_ends_the_child(self):
        e = self.ear()
        e.hear(np.zeros(10, np.float32))
        e.close()
        self.assertIsNotNone(e.p.poll())
        e.close()                                             # twice is fine

    def test_an_error_is_raised_and_the_child_carries_on(self):
        e = self.ear()
        with self.assertRaisesRegex(RuntimeError, "seven samples") as cm:
            e.hear(np.zeros(7, np.float32))
        self.assertNotIsInstance(cm.exception, L.EarGone)     # one stretch's error, still recorded
        self.assertTrue(e.hear(np.zeros(3, np.float32)).startswith("n3"))

    def test_child_dying_is_an_error_not_a_hang(self):
        e = self.ear()
        with self.assertRaisesRegex(L.EarGone, "ended"):
            e.hear(np.zeros(9, np.float32))
        with self.assertRaises(L.EarGone):                    # and stays one: no BrokenPipeError
            e.hear(np.zeros(3, np.float32))
        e.close()
        self.assertTrue(e.p.stdout.closed and e.p.stdin.closed)

    def test_killed_child_is_gone(self):
        import signal
        e = self.ear()
        e.p.send_signal(signal.SIGKILL)                       # what an out-of-memory kill does
        e.p.wait()
        with self.assertRaises(L.EarGone):
            e.hear(np.zeros(3, np.float32))

    def test_a_model_that_wont_load_fails_the_ear(self):
        open(os.path.join(self.model, "broken"), "w").close()
        with self.assertRaisesRegex(RuntimeError, "bad model file"):
            L.Ear(threads=1, root=self.dir)

    def test_worker_release_closes_it(self):
        import worker as W
        w = W.Worker.__new__(W.Worker)
        e = self.ear()
        w._ear = e
        w._release_ear()
        self.assertIsNone(w._ear)
        self.assertIsNotNone(e.p.poll())


if __name__ == "__main__":
    unittest.main()
