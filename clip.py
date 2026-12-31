#!/usr/bin/env python3
"""clip.py - Media Clips command line, for testing outside the web UI.

    python3 clip.py ROW_ID START END [--dry-run] [--share] [--quality N]
                    [--subs | --no-subs] [--sub-index N] [--sub-id ID] [--list-subs]

ROW_ID is a Tautulli history row. START/END accept 14:10, 1:02:03 or plain
seconds. All the work is in clipper.py, shared with the API (app.py).

Run it inside the running container (same env, mounts and GPU as the app):
    docker exec -it media-clips python3 clip.py ...
"""
import argparse
import os
import shutil
import sys
import tempfile
from datetime import datetime

import clipper as c
import servers as MS


def find_history_row(row_id):
    """get_stream_data has no rating_key, so find the row in history.
    The app gets rating_key from the History screen instead."""
    for start in range(0, 5000, 500):
        page = MS.plays(user_id=c.OWNER_PLEX_ID, grouping=0,
                          start=start, length=500)["data"]
        for r in page:
            if str(r["row_id"]) == str(row_id):
                return r
        if len(page) < 500:
            break
    raise c.ClipError(f"row_id {row_id} not found in your last 5000 plays")


def run(a):
    start, end = c.parse_time(a.start), c.parse_time(a.end)
    row = find_history_row(a.row_id)
    item = c.inspect(a.row_id, row["rating_key"])
    for n in item.notes:
        print(f"note: {n}", file=sys.stderr)

    if a.list_subs:
        for t in c.subtitle_tracks(item):
            idx = "ext" if t["external"] else str(t["pos"])
            print(f"{idx:>4}  id={t['id']!s:<8} {t['lang'] or '?':4} {t['codec'] or '?':6} "
                  f"forced={int(t['forced'])} selected={int(t['selected'])}  {t['title']}")
        return

    subs = True if a.subs else False if a.no_subs else None
    p = c.plan(item, start, end, subs=subs, sub_index=a.sub_index, sub_id=a.sub_id,
               quality=a.quality, dest="share" if a.share else "vault")
    for n in p.notes:
        print(f"note: {n}", file=sys.stderr)

    sd = item.sd
    print(f"source : {item.src}")
    print(f"item   : {item.tag_title}  [{item.dyn}, {item.version.get('video_full_resolution', '?')}]")
    print(f"audio  : track {p.a_idx} ({p.a_desc})  recorded {sd.get('audio_language_code')} "
          f"{sd.get('audio_codec')} {sd.get('audio_channels')}ch")
    print(f"tonemap: {item.tm_desc}")
    print(f"subs   : {p.sub_desc}  (play recorded subtitles={sd.get('subtitles')!r})")
    print(f"range  : {c.short_time(p.start)} to {c.short_time(p.end)} ({p.end - p.start}s) "
          f"at {item.fps} fps, quality {p.quality}")
    print(f"dest   : {p.dest} ({p.encoder})")
    print(f"output : {p.target}")

    if a.dry_run:
        work = tempfile.mkdtemp(prefix="clip-")
        try:
            # The same choices encode() makes: stored subtitle copy, audio chain.
            af, note = c.audio_chain(item.src, p.a_idx, p.start, p.end, c.S.LOUDNESS_TARGET)
            print(f"audio  : {note}")
            cmd, _ = c.build_cmd(p, work, os.path.join(p.staging, os.path.basename(p.target)),
                                 sub_text=c.stored_sub_track(p, work), audio_af=af)
            print("ffmpeg : " + " ".join(cmd))
        finally:
            shutil.rmtree(work, ignore_errors=True)
        return

    def progress(frac):
        print(f"\rencode : {frac * 100:5.1f}%", end="", file=sys.stderr, flush=True)

    t0 = datetime.now()
    final, warnings = c.encode(p, on_progress=progress)
    print(file=sys.stderr)
    if warnings:
        print(warnings, file=sys.stderr)
    print(f"done in {(datetime.now() - t0).total_seconds():.1f}s -> {final}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("row_id")
    ap.add_argument("start")
    ap.add_argument("end")
    ap.add_argument("--dry-run", action="store_true", help="show the plan, don't encode")
    ap.add_argument("--share", action="store_true", help="share-only clip into /share")
    ap.add_argument("--quality", type=int, help="encode quality (Quick Sync ICQ, or CRF on the CPU), lower = better (default: the Encode quality setting, 20)")
    subs_arg = ap.add_mutually_exclusive_group()
    subs_arg.add_argument("--no-subs", action="store_true", help="subtitles off, whatever the play had")
    subs_arg.add_argument("--subs", action="store_true", help="subtitles on, whatever the play had")
    ap.add_argument("--sub-index", type=int, help="burn internal subtitle track N (0-based)")
    ap.add_argument("--sub-id", help="burn the subtitle with this Plex stream id (internal or external)")
    ap.add_argument("--list-subs", action="store_true", help="list the item's subtitle tracks and exit")
    a = ap.parse_args()
    try:
        run(a)
    except c.ClipError as e:
        print(f"\nerror: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
