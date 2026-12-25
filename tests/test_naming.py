#!/usr/bin/env python3
"""naming.py against sanitize-tests.tsv: a unit test, and a command.

    python3 tools/run_tests.py test_naming
    python3 tests/test_naming.py [path/to/sanitize-tests.tsv]

The test reads tests/testdata/sanitize-tests.tsv. The command takes any TSV
in the same shape (by default that one).

Columns: title <TAB> year <TAB> expected folder [<TAB> expected slug]
The slug column is optional; blank or missing means not checked.
"""
import os
import sys
import unittest

from naming import title_folder, title_slug

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_TSV = os.path.join(HERE, "testdata", "sanitize-tests.tsv")


def check_file(path):
    """(passed, [failure lines]) for one TSV."""
    passed, fails = 0, []
    with open(path, encoding="utf-8", newline="") as f:
        for n, line in enumerate(f, 1):
            line = line.rstrip("\r\n")          # tolerate CRLF, keep inner tabs
            if not line or line.startswith("#"):
                continue
            cols = line.split("\t")
            title, year, want_folder = cols[0], cols[1], cols[2]
            want_slug = cols[3] if len(cols) > 3 else ""
            checks = [("folder", title_folder(title, year), want_folder)]
            if want_slug:
                checks.append(("slug", title_slug(title), want_slug))
            for kind, got, want in checks:
                if got == want:
                    passed += 1
                else:
                    fails.append(f"line {n} {kind}: {title!r} year={year!r}\n     got  {got!r}\n     want {want!r}")
    return passed, fails


class NamingRules(unittest.TestCase):
    def test_repo_cases(self):
        passed, fails = check_file(REPO_TSV)
        self.assertGreater(passed, 20)
        self.assertEqual(fails, [], "\n" + "\n".join(fails))


if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else REPO_TSV
    passed, fails = check_file(path)
    for f in fails:
        print("FAIL " + f)
    print(f"{passed} passed, {len(fails)} failed")
    sys.exit(1 if fails else 0)
