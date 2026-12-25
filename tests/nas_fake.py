"""A fake media server and Whisper for the NAS test's own end-to-end test
(tests/test_nas_test.py), loaded into tools/nas_test.py's processes by
NAS_TEST_PATCH. Items come straight from the files on disk (NAS_FAKE_MAP:
a JSON file of {rating key: {path, kind, title}}).

NAS_TEST_HOG=JOB: that job holds NAS_TEST_HOG_MB of memory first (default
900), so a small memory limit kills it: the out-of-memory path.
NAS_TEST_STOP_AFTER=JOB: STOP is touched as that job ends (a stop and carry-on).
"""
import json
import os
import subprocess
import sys
import time
from types import SimpleNamespace

import clipper as c
import listen as L

MAP = json.load(open(os.environ["NAS_FAKE_MAP"]))
PLEX_CODEC = {"subrip": "srt", "hdmv_pgs_subtitle": "pgs", "dvd_subtitle": "vobsub"}


def _streams(path):
    info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path],
                                     capture_output=True, text=True, check=True).stdout)
    out, sd = [], {"subtitles": "1"}
    first_audio = True
    for s in info["streams"]:
        t = {k.lower(): v for k, v in (s.get("tags") or {}).items()}
        sid = str(s["index"])
        if s["codec_type"] == "video":
            out.append({"type": "1", "id": sid})
        elif s["codec_type"] == "audio":
            out.append({"type": "2", "id": sid, "audio_language_code": t.get("language"),
                        "audio_codec": s.get("codec_name"), "audio_channels": s.get("channels"),
                        "selected": "1" if first_audio else "0"})
            if first_audio:
                sd["audio_language_code"] = t.get("language")
            first_audio = False
        elif s["codec_type"] == "subtitle":
            out.append({"type": "3", "id": sid, "subtitle_language_code": t.get("language"),
                        "subtitle_codec": PLEX_CODEC.get(s.get("codec_name"), s.get("codec_name")),
                        "title": t.get("title") or "", "subtitle_forced": "0", "selected": "0"})
    return out, sd, int(float(info["format"]["duration"]))


def index_item(rating_key):
    e = MAP[str(rating_key)]
    streams, sd, dur = _streams(e["path"])
    md = {"title": e["title"], "section_id": None, "media_type": e["kind"]}
    if e["kind"] == "episode":
        md.update(parent_media_index=1, media_index=int(e.get("episode", 1)), grandparent_title=e.get("show"))
    return SimpleNamespace(rating_key=str(rating_key), md=md, kind=e["kind"], sd=sd, version={},
                           part={"id": int(rating_key), "file": e["path"], "streams": streams},
                           src=e["path"], duration=dur)


def inspect_library(rating_key):
    it = index_item(rating_key)
    fps, transfer, dovi, size, vcodec, matrix, sar = c.video_info(it.src)
    return c.Item(row_id=None, rating_key=it.rating_key, sd=it.sd, md={**it.md, "duration": str(it.duration * 1000),
                  "media_info": []}, kind="movie", show=it.md["title"], year="2020", top="Movies", ep="",
                  tag_title=it.md["title"], duration=it.duration, version={"video_full_resolution": "1080p"},
                  part=it.part, src=it.src, dyn="SDR", fps=fps, transfer=transfer, dovi=dovi, size=size,
                  hdr=False, tm_desc="fake", vcodec=vcodec, matrix=matrix, sar=sar)


class FakeEar:
    def __init__(self, *a, **k):
        self.model, self.audio_s, self.cpu_s = "fake", 0.0, 0.0

    def hear(self, samples):
        self.audio_s += len(samples) / 16000
        time.sleep(0.05)
        return "meet me at the lighthouse nobody has been out there since the storm"

    def close(self):
        pass


c.index_item = index_item
c.inspect_library = inspect_library
L.Ear = FakeEar
L.verify_model = lambda path, sums=None: path

hog, stop_after = os.environ.get("NAS_TEST_HOG"), os.environ.get("NAS_TEST_STOP_AFTER")
main = sys.modules["__main__"]
if (hog or stop_after) and hasattr(main, "run_job"):
    real = main.run_job

    def run_job(name, paths):
        if name == hog:
            held = [b"x" * (int(os.environ.get("NAS_TEST_HOG_MB", "900")) << 20)]   # touched, so it counts
            time.sleep(2)
            held.clear()
        out = real(name, paths)
        if name == stop_after:
            open(paths.stop, "w").close()
        return out
    main.run_job = run_job
