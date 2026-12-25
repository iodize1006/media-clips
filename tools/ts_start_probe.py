"""Does a TS export start on the right frame when the file's streams start
at different times? (ffmpeg 6.1 prints "Correcting start time" on such
files and shifts a picture read; the image's 7.1 may differ.)

Makes small test files in a temp folder (nothing in the library is read or
changed), runs each through the app's own export and GIF, and reports
whether the first frame is the one asked for. Run in the container:

    docker exec media-clips python3 /app/tools/ts_start_probe.py

Takes about a minute. Prints one line per file and check, then PASS or FAIL.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from unittest import mock

sys.path.insert(0, "/app")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.getcwd())

import clipper as c          # noqa: E402
import gif as G              # noqa: E402
import settings as S         # noqa: E402

MARK = "geq=lum='mod(N*3\\,250)':cb=128:cr=128"     # frame n's luma: 3n mod 250


def ff(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


def lumas(path):
    out = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-vf",
                          "signalstats,metadata=print:key=lavfi.signalstats.YAVG:file=-", "-an", "-f", "null", "-"],
                         capture_output=True, text=True).stdout
    return [round(float(ln.split("=")[1])) for ln in out.splitlines() if "YAVG" in ln]


def item_for(src):
    fps, transfer, dovi, size, vcodec, matrix, sar = c.video_info(src)
    info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", src],
                                     capture_output=True, text=True).stdout)
    streams = [{"type": "1"}] + [{"type": "2", "index": s["index"], "id": 100 + s["index"], "selected": int(i == 0),
                                  "audio_language_code": "eng"}
                                 for i, s in enumerate(x for x in info["streams"] if x["codec_type"] == "audio")]
    return c.Item(row_id=None, rating_key="1", sd={}, md={"title": "T"}, kind="movie", show="T", year="2020",
                  top="Movies", ep="", tag_title="T (2020)", duration=int(float(info["format"]["duration"])),
                  version={}, part={"streams": streams}, src=src, dyn="SDR", fps=fps, transfer=transfer, dovi=dovi,
                  size=size, hdr=False, tm_desc="none", vcodec=vcodec, matrix=matrix, sar=sar, **c.source_info(src))


def main():
    d = tempfile.mkdtemp(prefix="tsprobe-")
    db = None
    if not os.path.isdir("/config"):
        db = mock.patch.object(S, "DB_PATH", os.path.join(d, "s.db"))
        db.start()
    print(subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True).stdout.splitlines()[0])
    v = ["-f", "lavfi", "-i", f"color=c=gray:s=640x360:r=24:d=40,{MARK}"]
    enc = ["-c:v", "libx264", "-g", "48", "-keyint_min", "48", "-sc_threshold", "0", "-crf", "10",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-f", "mpegts"]
    files = {
        "one audio": v + ["-f", "lavfi", "-i", "sine=d=40", "-map", "0", "-map", "1"],
        "second audio 0.7 s late": v + ["-f", "lavfi", "-i", "sine=d=40", "-itsoffset", "0.7", "-f", "lavfi", "-i",
                                        "sine=f=600:d=40", "-map", "0", "-map", "1", "-map", "2"],
        "audio 0.7 s before the picture": ["-itsoffset", "0.7"] + v + ["-f", "lavfi", "-i", "sine=d=40",
                                                                       "-map", "0", "-map", "1"],
    }
    bad = 0
    try:
        for name, args in files.items():
            path = os.path.join(d, name.replace(" ", "_") + ".ts")
            ff(*args, *enc, path)
            it = item_for(path)
            # Times count from the file's start (its first stream); the
            # picture may start later. One frame either way is the frame on
            # screen at that time (the frame grid and the clock don't line up).
            vstart = float(json.loads(subprocess.run(
                ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=start_time", "-of",
                 "json", path], capture_output=True, text=True).stdout)["streams"][0]["start_time"])

            def want(t):
                n = round((t + it.start0 - vstart) * 24)
                return [(k * 3) % 250 for k in (n - 1, n, n + 1)]
            for a, b in ((10.0, 14.0), (12.5, 15.5)):
                p = c.plan(it, a, b, dest="share", height=480, saved=datetime.now(timezone.utc), subs=False)
                p.target, p.staging = os.path.join(d, "out.mp4"), os.path.join(d, "staging")
                out = c.encode(p)[0]
                got = lumas(out)[:1]
                ok = got and min(abs(got[0] - w) for w in want(a)) <= 1
                bad += not ok
                print(f"{'ok  ' if ok else 'FAIL'} {name}: export from {a:g} s starts on luma {got} (want one of {want(a)})")
                os.remove(out)
            p = c.plan(it, 10.0, 13.0, fmt="gif", dest="share", saved=datetime.now(timezone.utc))
            p.target, p.staging = os.path.join(d, "out.gif"), os.path.join(d, "staging")
            out = G.encode(p, c)[0]
            first = lumas(out)[:1]
            ok = first and min(abs(first[0] - w) for w in want(10.0)) <= 4      # the palette moves it a little
            bad += not ok
            print(f"{'ok  ' if ok else 'FAIL'} {name}: GIF from 10 s starts on luma {first} (want ~one of {want(10.0)})")
            os.remove(out)
    finally:
        if db:
            db.stop()
        shutil.rmtree(d, ignore_errors=True)
    print("PASS" if not bad else f"FAIL ({bad})")


if __name__ == "__main__":
    main()
