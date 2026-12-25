"""Dev-only: what Match subtitles to audio (Whisper) found, from the index,
read-only. Run on the server through the app's own container:

    docker exec media-clips python3 tools/match_report.py              # counts, then unclear and can't-read
    docker exec media-clips python3 tools/match_report.py --verdict paired
    docker exec media-clips python3 tools/match_report.py --grep "harbor lights"
    docker exec media-clips python3 tools/match_report.py --all > ~/matches.txt

Each row: title, the file listened to, and the note: each English audio
track's score against each English script, in the index's order (0.65+
and 0.20 clear pairs, all under 0.45 is translations, between is
unclear). Then hand labels that disagree with a match.
"""
import argparse
import os
import sqlite3
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import index_db as IX   # noqa: E402
import listen as L      # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--verdict", action="append", help="paired, translation, unclear, unreadable, skipped (repeatable)")
    ap.add_argument("--grep", default="", help="only titles or files containing this (any case)")
    ap.add_argument("--all", action="store_true", help="every verdict")
    a = ap.parse_args()
    con = sqlite3.connect(f"file:{IX.DB_PATH}?mode=ro", uri=True)
    # Runs for the current layouts only: runs for earlier layout versions stay
    # in the table, unused, and would show a title twice.
    cur = L.current_runs(con)
    rows = [r[1:] for r in con.execute("SELECT layout, scope, verdict, path, note, model, run_at FROM match_runs")
            if (r[1], r[0]) in cur]
    print("== Counts ==")
    for v, n in Counter(r[1] for r in rows).most_common():
        print(f"  {v:12} {n}")
    want = set(L.VERDICTS) if a.all else set(a.verdict or ("unclear", "unreadable"))
    titles = {}
    out = []
    for scope, v, path, note, model, at in rows:
        if v not in want:
            continue
        t = titles.get(scope) or titles.setdefault(scope, L.scope_title(con, scope))
        if a.grep and a.grep.lower() not in f"{t} {path or ''}".lower():
            continue
        out.append((v, t.lower(), t, path, note))
    for v in [x for x in L.VERDICTS if x in want]:
        part = sorted(x for x in out if x[0] == v)
        if not part:
            continue
        print(f"\n== {v} ({len(part)}) ==")
        for _, _, t, path, note in part:
            print(f"{t}\n    {os.path.basename(path) if path else '(no file gave a verdict)'}\n    {note or ''}")
    dis = L.disagreements(con, limit=500)
    if dis:
        print(f"\n== Hand labels that disagree ({len(dis)}) ==")
        for d in dis:
            print(f"{d['title']} · {d['track']}\n    label: {d['label']} · heard: {d['match']}")


if __name__ == "__main__":
    main()
