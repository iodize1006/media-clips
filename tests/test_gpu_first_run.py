"""Hardware acceleration on a first start with no GPU."""
import os
import tempfile
import unittest
from unittest import mock

import settings as S


class Stored(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.p = mock.patch.multiple(S, DB_PATH=os.path.join(self.d, "s.db"), _vals=None, _set_keys=set())
        self.p.start()
        self.addCleanup(self.p.stop)
        os.environ.pop("HARDWARE_ACCELERATION", None); os.environ.pop("GPU_DECODE", None)

    def test_default_isnt_stored_until_saved(self):
        self.assertEqual(S.get("hardware_acceleration"), 1)
        self.assertFalse(S.stored("hardware_acceleration"))
        S.update({"hardware_acceleration": 0})
        self.assertTrue(S.stored("hardware_acceleration"))
        self.assertEqual(S.get("hardware_acceleration"), 0)

    def test_first_time_once_per_database(self):
        self.assertTrue(S.first_time("x"))
        self.assertFalse(S.first_time("x"))


@unittest.skipUnless(__import__("importlib").util.find_spec("httpx"), "app needs httpx")
class FirstRun(unittest.TestCase):
    def setUp(self):
        import app
        self.app = app

    def run_with(self, stored, render, nvidia, first=True):
        with mock.patch.object(S, "first_time", return_value=first), \
                mock.patch.object(S, "stored", return_value=stored), \
                mock.patch.object(self.app.CM.os.path, "exists", return_value=render), \
                mock.patch.object(self.app.E, "nvidia_present", return_value=nvidia), \
                mock.patch.object(S, "update") as up:
            self.app.ASY._gpu_first_run()
        return up

    def test_no_gpu_never_set_turns_it_off(self):
        self.run_with(False, False, False).assert_called_once_with({"hardware_acceleration": 0})

    def test_left_alone_when_set_or_a_gpu_is_there(self):
        self.run_with(True, False, False).assert_not_called()     # set before: the red line stays
        self.run_with(False, True, False).assert_not_called()     # a render node
        self.run_with(False, False, True).assert_not_called()     # NVIDIA
        self.run_with(False, False, False, first=False).assert_not_called()   # a later start: never again


if __name__ == "__main__":
    unittest.main()
