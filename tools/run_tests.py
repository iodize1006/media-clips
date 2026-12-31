#!/usr/bin/env python3
"""The whole unit suite, saying plainly what it couldn't run.

    pip install -r requirements-dev.txt     # once (httpx: nearly every API test)
    python3 tools/run_tests.py              # all of tests/test_*.py
    python3 tools/run_tests.py test_worker test_gif     # some files (in tests/)
    python3 tools/run_tests.py --strict     # also fail when anything was skipped

The tests are in tests/ (fixtures in tests/testdata/); this runs from any folder.

With plain unittest a missing tool makes tests skip quietly: without httpx
over 100 API tests skip and the run looks clean ("OK (skipped=128)"). This
prints what's missing (httpx, ffmpeg, Tesseract's English model) and every skip reason
with its count, in a banner at the end. Exit 1 on a failure or error, and
with --strict (or STRICT=1) on any skip too: for a pre-release run.

Run it from a checkout, not inside the container: test files aren't in the
image (.dockerignore), so they can never touch a live /config.
"""
import argparse
import collections
import importlib.util
import os
import shutil
import subprocess
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Most tests are of a server with Tautulli; its answers are the tests' own.
# (test_plex_history has one without.)
os.environ.setdefault("TAUTULLI_API_KEY", "test")


def missing_tools():
    out = []
    if importlib.util.find_spec("httpx") is None:
        out.append("httpx (pip install -r requirements-dev.txt): the API tests")
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        out.append("ffmpeg / ffprobe on PATH: encode, preview, GIF and OCR tests")
    tess = shutil.which("tesseract")
    langs = ""
    if tess:
        try:
            langs = subprocess.run([tess, "--list-langs"], capture_output=True, text=True, timeout=20).stdout
        except Exception:
            pass
    if "eng" not in langs.split():
        out.append("Tesseract with its English model (tesseract-ocr-eng): the PGS and VobSub OCR tests")
    return out


class Result(unittest.TextTestResult):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.reasons = collections.Counter()

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self.reasons[reason] += 1


def main():
    p = argparse.ArgumentParser()
    p.add_argument("files", nargs="*", help="test modules in tests/ (test_worker, test_worker.py or tests/test_worker.py); default: all")
    p.add_argument("--strict", action="store_true", default=os.environ.get("STRICT") == "1")
    p.add_argument("-q", "--quiet", action="store_true", help="dots, not test names")
    a = p.parse_args()

    os.chdir(ROOT)
    tests = os.path.join(ROOT, "tests")
    sys.path[:0] = [tests, ROOT]     # the tests import each other by name, and the app's modules
    loader = unittest.TestLoader()
    if a.files:
        names = [os.path.basename(f) for f in a.files]
        suite = loader.loadTestsFromNames([f[:-3] if f.endswith(".py") else f for f in names])
    else:
        suite = loader.discover(tests, pattern="test_*.py", top_level_dir=tests)
    gone = missing_tools()
    t = time.time()
    runner = unittest.TextTestRunner(resultclass=Result, verbosity=1 if a.quiet else 2)
    r = runner.run(suite)
    took = time.time() - t

    bar = "=" * 72
    print(f"\n{bar}")
    print(f"{r.testsRun} tests in {took:.0f} s: {len(r.failures)} failed, {len(r.errors)} errors, "
          f"{len(r.skipped)} skipped")
    if gone:
        print("\nNot installed here, so their tests were skipped:")
        for g in gone:
            print(f"  - {g}")
    if r.reasons:
        print("\nSkipped, by reason:")
        for why, n in r.reasons.most_common():
            print(f"  {n:4d}  {why}")
    bad = r.failures or r.errors
    if bad:
        print("\nNOT OK: failures or errors above.")
    elif r.skipped:
        print(f"\nOK, but {len(r.skipped)} tests didn't run" + (" (--strict: counted as a failure)." if a.strict else "."))
    else:
        print("\nOK: every test ran and passed.")
    print(bar)
    sys.exit(1 if bad or (a.strict and r.skipped) else 0)


if __name__ == "__main__":
    main()
