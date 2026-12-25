"""Which library items the dialogue index has no row for, and why.

/admin's "N of M items read" compares the index's files rows with Plex's
movie and episode count. They can differ for reasons that need no read:
two Plex items on one file (one row), an item with no file, a row for a
file Plex no longer lists. This sorts every Plex item into one of those or
"not read yet" (still in a pass's queue), and lists the files.

Read-only: Plex listings and the index opened with mode=ro. Run in the
running container:

    docker exec media-clips python3 /app/tools/index_missing.py
"""
import json
import os
import sqlite3
import sys
import urllib.request
from collections import defaultdict
from datetime import datetime

sys.path.insert(0, "/app")
sys.path.insert(0, os.getcwd())

import clipper as c          # noqa: E402  PLEX_URL, PLEX_TOKEN from the app's env
import index_db as IX        # noqa: E402
import worker as W           # noqa: E402


def plex_json(path, timeout=30):
    req = urllib.request.Request(f"{c.PLEX_URL}{path}", headers={
        "X-Plex-Token": c.PLEX_TOKEN, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def main():
    src = W.PlexSource(plex_json)
    raw = []                                       # every movie and episode, file or not
    for s in src.sections():
        kind = 1 if s["type"] == "movie" else 4
        raw += src._list(f"/library/sections/{s['key']}/all?type={kind}")
    no_file = [m for m in raw if W.entry(m) is None]
    entries = [e for m in raw for e in [W.entry(m)] if e]

    con = sqlite3.connect(f"file:{IX.DB_PATH}?mode=ro", uri=True, timeout=10)
    rows = {p: (st, note) for p, st, note in
            con.execute("SELECT path, state, note FROM files WHERE language = ?", (W.WANT,))}

    by_path = defaultdict(list)
    for e in entries:
        by_path[os.path.realpath(e["path"])].append(e)
    shared = {p: es for p, es in by_path.items() if len(es) > 1}
    unread, gone = [], []
    for p, es in by_path.items():
        if p in rows:
            continue
        (gone if not os.path.exists(p) else unread).append((p, es[0]))
    stale = [p for p in rows if p not in by_path]

    print(f"Plex movies + episodes: {len(raw)}")
    print(f"Index rows (files table, {W.WANT}): {len(rows)}")
    print(f"  of which for files Plex no longer lists: {len(stale)}")
    print()
    print(f"Items with no file in Plex: {len(no_file)}")
    for m in no_file[:50]:
        print(f"  rk {m.get('ratingKey')}  {m.get('grandparentTitle') or ''} {m.get('title') or ''}")
    extra = sum(len(es) - 1 for es in shared.values())
    print(f"\nFiles shared by more than one Plex item: {len(shared)} files, {extra} extra items (one row each)")
    for p, es in list(shared.items())[:50]:
        print(f"  {p}\n    rks {', '.join(e['rating_key'] for e in es)}")
    print(f"\nFiles Plex lists that aren't on disk: {len(gone)}")
    for p, e in gone[:50]:
        print(f"  rk {e['rating_key']}  {p}")
    print(f"\nNot read yet (no row; a pass in scope reads them): {len(unread)}")
    for p, e in sorted(unread, key=lambda x: x[1]["added_at"])[:200]:
        added = datetime.fromtimestamp(e["added_at"]).strftime("%Y-%m-%d") if e["added_at"] else "?"
        print(f"  rk {e['rating_key']}  added {added}  {e['title']}  ({os.path.basename(p)})")
    if stale:
        print(f"\nRows for files Plex no longer lists (first 20 of {len(stale)}):")
        for p in stale[:20]:
            print(f"  {rows[p][0]:8} {p}")
    con.close()


if __name__ == "__main__":
    main()
