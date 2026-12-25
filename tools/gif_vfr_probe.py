"""GIFs from mixed-frame-rate files on this server's ffmpeg (the app picks
their frames by time, and ffmpeg versions such as 6.1 and 7.1 may differ).
Without that pick, a file whose frame rate changes partway (a TV recording
switching between 24 and 30 fps material, a phone video) gives uneven
frames (40/40/80 ms) and about 1.5x as many.

Makes small test files in a temp folder (nothing in the library is read or
changed): two parts at different rates joined into one file, the way a
recording or an edit does. A GIF across the join should have even frames
(about 80-100 ms each, none at 40 ms) and no extra ones. Run in the container:

    docker exec media-clips python3 /app/tools/gif_vfr_probe.py

Takes under a minute. Prints one line per file, then PASS or FAIL.
"""
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from unittest import mock

from PIL import Image

sys.path.insert(0, "/app")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import clipper as c          # noqa: E402
import gif as G              # noqa: E402
import settings as S         # noqa: E402
from hwtest import item_for  # noqa: E402

# (name, first rate, second rate, frames a 4 s GIF across the join should have, roughly)
CASES = [("23.976 + 29.97 (film and video material)", "24000/1001", "30000/1001", (40, 47)),
         ("25 + 50 (PAL, interlaced as 50p)", "25", "50", (46, 52)),
         ("23.976 + 59.94 (film and a 60p part)", "24000/1001", "60000/1001", (44, 52))]


def ff(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


def delays(path):
    im = Image.open(path)
    out = []
    for i in range(im.n_frames):
        im.seek(i)
        out.append(im.info.get("duration"))
    return out


def main():
    d = tempfile.mkdtemp(prefix="gifvfr-")
    db = None
    if not os.path.isdir("/config"):
        db = mock.patch.object(S, "DB_PATH", os.path.join(d, "s.db"))
        db.start()
    print(subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True).stdout.splitlines()[0])
    bad = 0
    try:
        for k, (name, r1, r2, (lo, hi)) in enumerate(CASES):
            parts = []
            for j, r in enumerate((r1, r2)):
                p = os.path.join(d, f"{k}{j}.mkv")
                ff("-f", "lavfi", "-i", f"testsrc2=s=320x180:r={r}:d=4", "-c:v", "libx264", "-pix_fmt", "yuv420p", p)
                parts.append(p)
            lst = os.path.join(d, f"{k}.txt")
            with open(lst, "w") as f:
                f.write("".join(f"file {p}\n" for p in parts))
            src = os.path.join(d, f"{k}.mkv")
            ff("-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", src)
            it = item_for(src)
            mixed = G.mixed_slop(it, 2, 6) is not None
            p = c.plan(it, 2, 6, fmt="gif", dest="share", saved=datetime.now(timezone.utc))
            p.target, p.staging = os.path.join(d, f"{k}.gif"), os.path.join(d, "staging")
            ds = delays(G.encode(p, c)[0])
            body = ds[:-1]                      # the last frame holds to the end
            ok = mixed and lo <= len(ds) <= hi and min(body) >= 80 and max(body) <= 130
            bad += not ok
            print(f"{'ok  ' if ok else 'FAIL'} {name}: mixed rate seen {mixed}, {len(ds)} frames (want {lo}-{hi}), "
                  f"delays {min(body)}-{max(body)} ms (want 80-130)")
    finally:
        if db:
            db.stop()
        shutil.rmtree(d, ignore_errors=True)
    print("PASS" if not bad else f"FAIL ({bad})")


if __name__ == "__main__":
    main()
