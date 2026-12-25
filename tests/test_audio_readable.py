"""An audio track ffmpeg can't decode fails a clip at once (otherwise a
film's broken TrueHD track hangs exports at 0%)."""
import os
import shutil
import subprocess
import tempfile
import types
import unittest

import clipper as C


def _make(dirname):
    """A 30 s file: video, a DTS track labelled AC3 (every frame rejected),
    a real AC3 track."""
    path = os.path.join(dirname, "bad.mkv")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=f=440:d=30",
                    "-f", "lavfi", "-i", "color=c=black:s=64x36:d=30",
                    "-map", "1", "-map", "0", "-map", "0", "-c:v", "libx264",
                    "-c:a:0", "dca", "-strict", "-2", "-c:a:1", "ac3", "-ac", "2", path], check=True)
    d = open(path, "rb").read()
    i = d.find(b"A_DTS")
    assert i > 0
    open(path, "wb").write(d[:i] + b"A_AC3" + d[i + 5:])
    return path


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class AudioReadable(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        cls.path = _make(cls.dir)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def setUp(self):
        C._audio_ok.clear()

    def test_bad_track(self):
        self.assertFalse(C.audio_readable(self.path, 0, 5))

    def test_good_track(self):
        self.assertTrue(C.audio_readable(self.path, 1, 5))

    def test_remembered(self):
        C.audio_readable(self.path, 0, 5)
        self.assertEqual([k[1] for k in C._audio_ok], [0])
        C._audio_ok[next(iter(C._audio_ok))] = "cached"
        self.assertEqual(C.audio_readable(self.path, 0, 5), "cached")

    def test_missing_file_doesnt_block(self):
        self.assertTrue(C.audio_readable(os.path.join(self.dir, "gone.mkv"), 0, 5))

    def test_timeout_doesnt_block(self):
        fifo = os.path.join(self.dir, "hang.fifo")
        os.mkfifo(fifo)
        self.assertTrue(C.audio_readable(fifo, 0, 0, timeout=1))

    def fake_ffmpeg(self, script):
        d = tempfile.mkdtemp(dir=self.dir)
        f = os.path.join(d, "ffmpeg")
        with open(f, "w") as fh:
            fh.write("#!/bin/sh\n" + script + "\n")
        os.chmod(f, 0o755)
        old = os.environ["PATH"]
        os.environ["PATH"] = d + os.pathsep + old
        self.addCleanup(os.environ.__setitem__, "PATH", old)

    def test_hang_after_errors_is_unreadable(self):
        # As a film's TrueHD track does: errors, then ffmpeg never exits.
        self.fake_ffmpeg('echo "[dec:truehd] Decode error rate 1 exceeds maximum 0.666667" >&2; sleep 30')
        self.assertFalse(C.audio_readable(self.path, 0, 5, timeout=1))

    def test_silent_hang_doesnt_block(self):
        self.fake_ffmpeg("sleep 30")
        self.assertTrue(C.audio_readable(self.path, 0, 5, timeout=1))

    def plan(self, a_idx, fmt="mp4"):
        return types.SimpleNamespace(item=types.SimpleNamespace(src=self.path), a_idx=a_idx, start=5.0, fmt=fmt)

    def test_check_raises_plain_message(self):
        with self.assertRaises(C.ClipError) as cm:
            C.check_audio(self.plan(0))
        self.assertEqual(str(cm.exception), C.AUDIO_UNREADABLE)
        self.assertEqual(cm.exception.status, 422)

    def test_check_passes_good_track_and_gif(self):
        C.check_audio(self.plan(1))
        C.check_audio(self.plan(0, fmt="gif"))      # a GIF has no sound


if __name__ == "__main__":
    unittest.main()
