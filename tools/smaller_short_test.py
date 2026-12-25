"""Does Make smaller land under its size limit on short clips, with this
server's encoder? (On the CPU a 3 s clip aimed under the text-message
limit can come out 16% over in one encode; the hardware encoders keep to a
bitrate differently.)

Makes a grainy 1080p test file in a temp folder (nothing in the library is
read or changed), then for each clip length and limit encodes the clip the
way Make smaller does (its bitrate and height from smaller.py, and the
size check that encodes once more when over) and prints the size against
the limit. Run in the container:

    docker exec media-clips python3 /app/tools/smaller_short_test.py
    docker exec media-clips python3 /app/tools/smaller_short_test.py --encoder all

--encoder: auto (what the app uses, the default), qsv, vaapi, nvenc, cpu,
or all. Takes a minute or two per encoder. Prints one line per clip, then
the worst size / limit per encoder.
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from unittest import mock

sys.path.insert(0, "/app")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import clipper as c          # noqa: E402
import encoders as E         # noqa: E402
import settings as S         # noqa: E402
import smaller as SM         # noqa: E402
from hwtest import CHOICES, item_for   # noqa: E402

LENGTHS = (3, 5, 8, 15, 30)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--encoder", default="auto", choices=[*CHOICES, "all"])
    a = ap.parse_args()
    d = tempfile.mkdtemp(prefix="smaller-")
    db = None
    if not os.path.isdir("/config"):
        db = mock.patch.object(S, "DB_PATH", os.path.join(d, "s.db"))
        db.start()
    print(subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True).stdout.splitlines()[0])
    src = os.path.join(d, "grain.mkv")
    # Moving test pattern with heavy grain: hard to compress, like 4K film grain.
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=s=1920x1080:r=24000/1001:d=34,noise=alls=35:allf=t+u",
                    "-f", "lavfi", "-i", "sine=f=440:d=34", "-c:v", "libx264", "-crf", "16", "-preset", "veryfast",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", src], check=True)
    runs = list(CHOICES) if a.encoder == "all" else [a.encoder]
    runs = [r for r in runs if r != "auto"] if a.encoder == "all" else runs
    worst = {}
    try:
        for run in runs:
            vals = {"hardware_acceleration": 0 if run == "cpu" else 1, "encoder": CHOICES[run]}
            real = S.get
            with mock.patch.object(S, "get", side_effect=lambda k: vals[k] if k in vals else real(k)):
                enc = E.encoder_for("h264")
                if run not in ("auto", "cpu") and enc == E.CPU_ENCODER:
                    print(f"{run:6}: skipped, this server can't use it ({E.resolve(('h264',))[1]})")
                    continue
                print(f"{run:6}: encoder {enc}")
                it = item_for(src)
                for secs in LENGTHS:
                    for target, name in SM.LIMITS[:2]:            # MMS and Discord
                        v, au = SM.budget(target, secs)
                        h = SM.pick_height(v, 1080)
                        if not h:
                            print(f"  {secs:>2} s  {name:7}: too long to fit at a watchable size (offered greyed)")
                            continue
                        p = c.plan(it, 1.0, 1.0 + secs, dest="share", height=h, saved=datetime.now(timezone.utc),
                                   subs=False, kbps=v, akbps=au)
                        p.size_cap = target                    # as the app's Make smaller does
                        p.target, p.staging = os.path.join(d, "out.mp4"), os.path.join(d, "staging")
                        out = c.encode(p)[0]
                        size = os.path.getsize(out)
                        r = size / target
                        worst[run] = max(worst.get(run, 0), r)
                        print(f"  {secs:>2} s  {name:7}: {h}p {v}+{au} kbps -> {size / 1e6:6.2f} MB of {target / 1e6:g} MB"
                              f" = {r:.3f}{'  OVER' if r > 1 else ''}")
                        os.remove(out)
    finally:
        if db:
            db.stop()
        shutil.rmtree(d, ignore_errors=True)
    print("worst size / limit: " + ", ".join(f"{k} {v:.3f}{' OVER' if v > 1 else ''}" for k, v in worst.items()))


if __name__ == "__main__":
    main()
