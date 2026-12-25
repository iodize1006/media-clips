#!/usr/bin/env python3
"""cut_gaps.py - how far apart the shot cuts in a file are, raw and after
the boundary rule (cuts.boundaries), to tune it on real files.

Read-only: nothing is saved, the scan database isn't touched. Runs at the
lowest CPU and disk priority, decoding on the CPU (the app's own scans may
use the GPU; the cuts found are the same filter either way).

Run inside the container, one or more files:

    docker exec media-clips python3 tools/cut_gaps.py "/path/to/media/Show/Season 01/ep.mkv"
    docker exec media-clips python3 tools/cut_gaps.py --start 20:00 --len 5:00 "/path/film.mkv" "/path/ep.mkv"

--start / --len pick a stretch (default: the whole file; a 2-hour 4K film
can take 20-40 min on the CPU, so a 5-10 minute stretch is plenty).
Paths are as the container sees them (the same as in the app's logs).

What to look for:
  - "Gaps in frames": real editing is spread out; limited animation shows
    as a pile at exactly 3 or 4 frames (drawings on 3s / 4s), and flash
    or impact frames as a pile at 1-2 frames.
  - "Steady runs" and "Bursts": what the rule merges, with times to check
    in the app (open the file, go to that time, look at the picture).
"""
import argparse
import os
import subprocess
import sys
import time
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import cuts as CU  # noqa: E402

LOW = ["nice", "-n", "19"] + (["ionice", "-c", "3"] if subprocess.run(["which", "ionice"], capture_output=True).returncode == 0 else [])


def secs(text):
    """'1:02:03', '20:00', '95' or '95.5' -> seconds."""
    if text is None:
        return None
    t = 0.0
    for part in str(text).split(":"):
        t = t * 60 + float(part)
    return t


def clock(t):
    t = max(0.0, t)
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:04.1f}" if h else f"{int(m)}:{s:04.1f}"


def probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "V:0", "-show_entries",
                        "stream=r_frame_rate,width,height:format=duration", "-of", "default=nw=1", path],
                       capture_output=True, text=True)
    info = dict(line.split("=", 1) for line in r.stdout.splitlines() if "=" in line)
    num, _, den = info.get("r_frame_rate", "24/1").partition("/")
    fps = float(num) / float(den or 1) if float(num or 0) else 24.0
    return fps, float(info.get("duration") or 0), f"{info.get('width')}x{info.get('height')}"


class Item:
    def __init__(self, src, duration):
        self.src, self.duration, self.dovi = src, duration, None
        self.size, self.vcodec, self.hw_failed = None, ("", ""), False


def bucket(frames):
    f = round(frames)
    if f <= 6:
        return f"{f} frame{'s' if f != 1 else ''}"
    for lo, hi in ((7, 12), (13, 24), (25, 48), (49, 120)):
        if lo <= f <= hi:
            return f"{lo}-{hi} frames"
    return "over 120 frames (5 s)"


ORDER = [f"{f} frame{'s' if f != 1 else ''}" for f in range(0, 7)] + \
        ["7-12 frames", "13-24 frames", "25-48 frames", "49-120 frames", "over 120 frames (5 s)"]


def report(path, start, length):
    if not os.path.isfile(path):
        print(f"\n{path}\n  not found (paths are as the container sees them)")
        return
    fps, dur, size = probe(path)
    a = start or 0.0
    b = min(dur, a + length) if length else dur
    print(f"\n{os.path.basename(path)}\n  {size}, {fps:.3f} fps, scanning {clock(a)}-{clock(b)} ({clock(b - a)})")
    t0 = time.time()
    raw = CU.find_cuts(Item(path, dur), a, b, timeout=4 * 3600, prefix=LOW)
    if raw is None:
        print("  scan failed (see the warning above)")
        return
    took = time.time() - t0
    bounds = CU.boundaries(raw)
    mins = max(1e-9, (b - a) / 60)
    print(f"  scan took {took:.0f} s ({(b - a) / max(took, 1e-9):.1f}x real time)")
    print(f"  raw detections: {len(raw)} ({len(raw) / mins:.1f} a minute)")
    print(f"  after the rule: {len(bounds)} boundaries ({len(bounds) / mins:.1f} a minute)")

    gaps = [(y - x) * fps for x, y in zip(raw, raw[1:])]
    if gaps:
        hist = Counter(bucket(g) for g in gaps)
        width = max(hist.values())
        print("  Gaps in frames between raw detections:")
        for k in ORDER:
            if hist.get(k):
                bar = "#" * max(1, round(40 * hist[k] / width))
                print(f"    {k:>22}  {hist[k]:5d}  {bar}")

    # What the rule did, with times to check.
    ts = sorted(raw)
    runs = [(ts[i], ts[j], j - i + 1, (ts[j] - ts[i]) / (j - i) * fps) for i, j in CU.steady_runs(ts)]
    bursts = [(x, y) for x, y in bounds if y > x]
    print(f"  Steady runs (animation timing, middle detections dropped): {len(runs)}")
    for x, y, n, every in runs[:15]:
        print(f"    {clock(x)}-{clock(y)}  {n} detections, every {every:.1f} frames")
    if len(runs) > 15:
        print(f"    ... and {len(runs) - 15} more")
    print(f"  Bursts (flash / impact frames, one boundary each): {len(bursts)}")
    for x, y in bursts[:15]:
        print(f"    {clock(x)}  {round((y - x) * fps)} frame(s) long")
    if len(bursts) > 15:
        print(f"    ... and {len(bursts) - 15} more")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="+")
    ap.add_argument("--start", help="where to start, e.g. 20:00 (default: the beginning)")
    ap.add_argument("--len", dest="length", help="how much to scan, e.g. 5:00 (default: to the end)")
    o = ap.parse_args()
    print(f"Rule: bursts under {CU.BURST}s; runs of {CU.RUN_MIN}+ spaced {CU.RUN_GAP[0]}-{CU.RUN_GAP[1]}s, "
          f"even within {CU.RUN_EVEN}x; scdet threshold {CU.SCENE_THRESHOLD}")
    for f in o.files:
        report(f, secs(o.start), secs(o.length))


if __name__ == "__main__":
    main()
