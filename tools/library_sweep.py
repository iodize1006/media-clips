"""Library sweep.

Exports from real files across the library's codec mix, unattended, and
flags anything that fails, hangs, runs away with memory or comes out wrong.
Some failures come only from unusual file combinations (PGS subtitles over
a TrueHD track), which reading code and tapping through screens don't reach.

What it does:
  1. Survey: every movie and episode from the media server's listings (no
     file is read), with its container, codecs, range, shape and tracks.
  2. Sample: a small set of files that covers every kind found, a few each.
  3. Run each sampled file through the app's own code (clipper.plan /
     encode, gif.encode, render_preview), one export at a time.
  4. Measure each run (time, peak memory) and check each output (length,
     picture and sound starting together, shape, colour tags, subtitles
     and labels actually drawn).
  5. Report: /config/sweep/report.md, failures first. A stopped sweep
     carries on where it left off (results.jsonl).

Not covered: Save frame stills (that code lives in the web
route) and GPU-specific failures beyond what a normal export hits.

It writes only under --out (default /config/sweep): never share/ or the
vault, no History or usage rows. The app's own caches may gain rows (saved
cut scans, a film's black-bar box), as any export adds.

Run in the running container:

    docker exec -d media-clips python3 /app/tools/library_sweep.py --hours 6
    docker exec media-clips tail -n 5 /config/sweep/run.log      # progress
    docker exec media-clips cat /config/sweep/report.md          # results

An edited copy runs without a rebuild from /config. Not `docker cp` into
/tmp: the container's /tmp is a RAM mount, and a copied file lands
underneath it, out of sight.

    docker exec -i media-clips sh -c 'cat > /config/library_sweep.py' < tools/library_sweep.py

Stop it: docker exec media-clips touch /config/sweep/STOP (it ends after
the current export). Options: --max-files N (default 50), --per-kind N
(files per kind, default 2), --hours H (stop starting new files after H),
--rest R (pause R times each export's run time, default 0.5, so the CPU is
never pinned for long), --survey-only, --only TEXT (titles or paths with
TEXT), --fresh (forget earlier results).
"""
import argparse
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime

sys.path.insert(0, "/app")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.getcwd())

import clipper as c          # noqa: E402
from servers import config as CFG          # noqa: E402
import gif as G              # noqa: E402

CLIP = 6.0                   # seconds per video export
MEM_NOTE = 2 * 1024 ** 3     # a run past this is noted in the report
MEM_CAP = 3 * 1024 ** 3      # a run past this is stopped and flagged, so the sweep can't take the container down
KEEP_FAILED = 300 * 1024 ** 2   # bytes of failed outputs kept for a look
TEXT = {"srt", "subrip", "ass", "ssa", "vtt", "webvtt", "mov_text", "text"}
PGS = {"pgs", "hdmv_pgs_subtitle"}
VOB = {"vobsub", "dvd_subtitle", "dvdsub"}
CC = {"eia_608", "eia_708", "cea_608", "cea_708"}
# A failure that matches a known finding is tagged with it, so it doesn't
# read as new.
KNOWN = {"interlaced": "interlaced sources export combed",
         "ts": "TS sources start at the next keyframe",
         "start-not-0": "first timestamp isn't 0",
         "vfr": "variable frame rate",
         "portrait": "vertical video GIF budget",
         "gif-budget": "the GIF size budget (a long GIF at its smallest size can still pass it)"}


def explain(kinds, error):
    """Which known findings could explain this failure: only the ones whose
    symptom it shows, so a new problem on an odd file still reads as new."""
    e, out = error or "", []
    if "interlaced" in kinds and "combed" in e:
        out.append("interlaced")
    if "ts" in kinds and ("length" in e or "sound starts" in e):
        out.append("ts")
    if "start-not-0" in kinds and ("no subtitle drawn" in e or "sound starts" in e) and "ts" not in out:
        out.append("start-not-0")
    if "vfr" in kinds and "length" in e and not out:
        out.append("vfr")
    if "portrait" in kinds and "over the" in e:
        out.append("portrait")
    if not out and "over the" in e and "budget" in e:
        out.append("gif-budget")
    return out


def combed(path):
    """True when ffmpeg's idet reads most of an output's frames as interlaced."""
    r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-i", path, "-vf", "idet", "-frames:v", "120",
                        "-an", "-f", "null", "-"], capture_output=True, text=True, timeout=120)
    for ln in reversed(r.stderr.splitlines()):        # idet prints its totals twice: the last is the real one
        if "Multi frame detection" in ln:
            n = {k: int(v) for k, v in re.findall(r"(TFF|BFF|Progressive):\s*(\d+)", ln)}
            return n.get("TFF", 0) + n.get("BFF", 0) > max(10, n.get("Progressive", 0))
    return False


# Combing only shows where the picture moves. On a still picture, fine sharp
# detail (kanji in held credits at an anime episode's ending, whose fields
# are clean: `separatefields,idet` finds them all progressive) reads as
# interlaced to idet: a false alarm. Below this mean frame-to-frame
# difference (0-255) the combing check is skipped: a still text card 0.00,
# moving interlaced video ~2.5.
STILL_MOTION = 0.5
# GIF_BUDGET is an aim, not a cap: an over-budget GIF is made again
# denoised, then smaller, and the smallest kept (the worst files measured
# stay at up to 4.71 MB, which is accepted). Flagged only past this.
GIF_FLAG = 5_000_000


def motion(path):
    """Mean frame-to-frame difference of a video (0 for a still picture)."""
    r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-i", path, "-frames:v", "120", "-vf",
                        "tblend=all_mode=difference,signalstats,metadata=print:key=lavfi.signalstats.YAVG:file=-",
                        "-an", "-f", "null", "-"], capture_output=True, text=True, timeout=120)
    vals = [float(x) for x in re.findall(r"YAVG=([\d.]+)", r.stdout)]
    return sum(vals) / len(vals) if vals else None


def log(msg):
    line = f"{datetime.now().strftime('%H:%M:%S')} {msg}"
    print(line, flush=True)
    try:
        with open(os.path.join(OUT, "run.log"), "a") as f:
            f.write(line + "\n")
    except OSError:
        pass


# ---------- survey ----------

def plex_json(path, timeout=60):
    req = urllib.request.Request(f"{CFG.PLEX_URL}{path}", headers={
        "X-Plex-Token": CFG.PLEX_TOKEN, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def _list(path, page=200):
    out, start = [], 0
    sep = "&" if "?" in path else "?"
    while True:
        mc = plex_json(f"{path}{sep}X-Plex-Container-Start={start}&X-Plex-Container-Size={page}").get(
            "MediaContainer", {})
        rows = mc.get("Metadata") or []
        out += rows
        start += len(rows)
        total = int(mc.get("totalSize") or 0)
        if not rows or len(rows) < page or (total and start >= total):
            return out


def features(media, streams):
    """The kinds one file belongs to, from the server's own metadata."""
    f = set()
    part = (media.get("Part") or [{}])[0]
    cont = (part.get("container") or media.get("container") or "?").lower()
    f.add(f"container:{cont}")
    if cont in ("mpegts", "ts", "m2ts"):
        f.add("known:ts")
    v = next((s for s in streams if s.get("streamType") == 1), {})
    f.add(f"video:{(v.get('codec') or media.get('videoCodec') or '?').lower()}")
    w, h = int(v.get("width") or media.get("width") or 0), int(v.get("height") or media.get("height") or 0)
    f.add("size:4k" if w >= 3000 else "size:1080p" if w >= 1700 or h >= 1000 else
          "size:720p" if w >= 1200 or h >= 700 else "size:sd")
    if w and h and h > w:
        f.update({"shape:portrait", "known:portrait"})
    elif w and h and w / h < 1.5:
        f.add("shape:4x3")
    elif w and h and w / h > 2.1:
        f.add("shape:scope")
    trc = (v.get("colorTrc") or "").lower()
    if v.get("DOVIPresent") or v.get("DOVIProfile"):
        f.add(f"range:dolby-vision-{v.get('DOVIProfile') or '?'}")
    elif trc == "smpte2084":
        f.add("range:hdr10")
    elif trc == "arib-std-b67":
        f.add("range:hlg")
    else:
        f.add("range:sdr")
    if int(v.get("bitDepth") or 8) > 8 and "range:sdr" in f:
        f.add("range:sdr-10bit")
    if (v.get("scanType") or "").lower() == "interlaced":
        f.update({"scan:interlaced", "known:interlaced"})
    try:
        fps = float(v.get("frameRate") or 0)
    except (TypeError, ValueError):
        fps = 0
    if fps:
        f.add("fps:" + ("24" if fps < 24.5 else "25" if fps < 25.5 else "30" if fps < 31 else
                        "50" if fps < 51 else "60"))
    if str(v.get("anamorphic") or "") in ("1", "true", "True") or (cont != "?" and h in (480, 576) and w == 720):
        f.add("pixels:non-square")
    auds = [s for s in streams if s.get("streamType") == 2]
    for a in auds[:1]:
        codec = (a.get("codec") or "?").lower()
        prof = (a.get("profile") or "").lower()
        f.add("audio:" + ("dts-hd-ma" if codec == "dca" and prof == "ma" else "dts" if codec == "dca" else codec))
        ch = int(a.get("channels") or 0)
        f.add("channels:" + ("mono" if ch == 1 else "stereo" if ch == 2 else "5.1" if ch == 6 else
                             "7.1" if ch >= 8 else str(ch)))
    if len(auds) >= 4:
        f.add("audio:many-tracks")
    if not auds:
        f.add("audio:none")
    subs = [s for s in streams if s.get("streamType") == 3]
    for s in subs:
        codec = (s.get("codec") or "").lower()
        ext = bool(s.get("key"))
        kind = ("text" if codec in TEXT else "pgs" if codec in PGS else "vobsub" if codec in VOB else
                "captions-in-video" if codec in CC else codec or "?")
        f.add(f"subs:{kind}" + ("-sidecar" if ext else ""))
        if s.get("forced"):
            f.add("subs:forced")
    if not subs:
        f.add("subs:none")
    return f


def survey():
    path = os.path.join(OUT, "survey.json")
    if os.path.exists(path) and time.time() - os.path.getmtime(path) < 86400 and not ARGS.fresh:
        with open(path) as fh:
            return json.load(fh)
    log("survey: listing the library (no files are read)")
    rows = []
    for d in plex_json("/library/sections").get("MediaContainer", {}).get("Directory") or []:
        if d.get("type") not in ("movie", "show"):
            continue
        kind = 1 if d["type"] == "movie" else 4
        got = _list(f"/library/sections/{d['key']}/all?type={kind}")
        log(f"survey: {d.get('title')}: {len(got)} items")
        rows += got
    items = []
    keys = [str(m["ratingKey"]) for m in rows if (m.get("Media") or [{}])[0].get("Part")]
    by = {str(m["ratingKey"]): m for m in rows}
    for i in range(0, len(keys), 50):
        if os.path.exists(os.path.join(OUT, "STOP")):
            break
        try:
            got = plex_json("/library/metadata/" + ",".join(keys[i:i + 50]))
        except Exception as e:                      # one bad page shouldn't end the survey
            log(f"survey: metadata page {i} failed: {e}")
            continue
        for m in got.get("MediaContainer", {}).get("Metadata") or []:
            try:
                media = m["Media"][0]
                part = media["Part"][0]
            except (KeyError, IndexError, TypeError):
                continue
            base = by.get(str(m["ratingKey"]), m)
            title = (f"{base.get('grandparentTitle') or ''} S{int(base.get('parentIndex') or 0):02d}"
                     f"E{int(base.get('index') or 0):02d}" if m.get("type") == "episode"
                     else f"{m.get('title') or ''} ({m.get('year') or '?'})")
            items.append({"rk": str(m["ratingKey"]), "title": title, "path": part.get("file") or "",
                          "size": int(part.get("size") or 0), "dur": int(m.get("duration") or 0) / 1000,
                          "show": base.get("grandparentTitle") or m.get("title") or "",
                          "f": sorted(features(media, part.get("Stream") or []))})
        if i % 2000 == 0 and i:
            log(f"survey: {i} of {len(keys)}")
    with open(path, "w") as fh:
        json.dump(items, fh)
    log(f"survey: {len(items)} files")
    return items


def pick(items):
    """A sample covering every kind found, --per-kind files each, rarest
    kinds first, one file per show where there's a choice, at most --max-files."""
    path = os.path.join(OUT, "sample.json")
    if os.path.exists(path) and not ARGS.fresh and not ARGS.only:
        with open(path) as fh:
            return json.load(fh)
    pool = [it for it in items if it["dur"] >= 120 and it["path"]]
    if ARGS.only:
        t = ARGS.only.lower()
        pool = [it for it in pool if t in it["title"].lower() or t in it["path"].lower()]
    count = Counter(f for it in pool for f in it["f"])
    need = {f: min(ARGS.per_kind, n) for f, n in count.items()}
    chosen, shows = [], Counter()
    pool.sort(key=lambda it: (it["size"], it["rk"]))          # smaller files first: quicker reads
    while len(chosen) < ARGS.max_files and any(n > 0 for n in need.values()):
        # The file that covers the most still-needed kinds, weighted to rare ones.
        best, score = None, 0
        for it in pool:
            s = sum(1.0 / count[f] ** 0.5 for f in it["f"] if need.get(f, 0) > 0)
            s /= 1 + shows[it["show"]]
            if s > score:
                best, score = it, s
        if best is None:
            break
        chosen.append(best)
        pool.remove(best)
        shows[best["show"]] += 1
        for f in best["f"]:
            if need.get(f, 0) > 0:
                need[f] -= 1
    if not ARGS.only:
        with open(path, "w") as fh:
            json.dump(chosen, fh)
    return chosen


# ---------- one measured run ----------

def group_rss(pgid):
    """Bytes of memory held by every process in a process group."""
    total = 0
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/stat") as fh:
                rest = fh.read().rsplit(")", 1)[1].split()
            if int(rest[2]) != pgid:                 # field 5: pgrp
                continue
            with open(f"/proc/{pid}/statm") as fh:
                total += int(fh.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
        except (OSError, IndexError, ValueError):
            continue
    return total


def measured(fn, limit):
    """Run fn(on_proc) with a watch on its ffmpeg: peak memory, a memory cap
    and a time limit. Returns {ok, secs, peak_mb, error, stopped}."""
    procs, state = [], {"peak": 0, "stopped": None, "done": False}

    def on_proc(p):
        procs.append(p)

    def watch():
        t0 = time.monotonic()
        while not state["done"]:
            for p in list(procs):
                if p.poll() is None:
                    rss = group_rss(p.pid)
                    state["peak"] = max(state["peak"], rss)
                    over = "memory" if rss > MEM_CAP else "time" if time.monotonic() - t0 > limit else None
                    if over and not state["stopped"]:
                        state["stopped"] = over
                        try:
                            os.killpg(p.pid, signal.SIGKILL)
                        except OSError:
                            pass
            time.sleep(0.25)

    th = threading.Thread(target=watch, daemon=True)
    th.start()
    t0 = time.monotonic()
    out = {"ok": False, "error": "", "diag": None}
    try:
        out["result"] = fn(on_proc)
        out["ok"] = True
    except c.ClipError as e:
        out["error"] = str(e)[:600]
        out["diag"] = getattr(e, "diag", None)
    except Exception as e:                           # the sweep must outlive any one file
        import traceback
        where = " | ".join(f"{os.path.basename(f.filename)}:{f.lineno} {f.name}"
                           for f in traceback.extract_tb(e.__traceback__)[-3:])
        out["error"] = f"{type(e).__name__}: {e}"[:400] + f" (at {where})"
    finally:
        state["done"] = True
        th.join(timeout=2)
    out["secs"] = round(time.monotonic() - t0, 1)
    out["peak_mb"] = round(state["peak"] / 1024 ** 2)
    out["stopped"] = state["stopped"]
    if state["stopped"]:
        out["ok"] = False
    return out


# ---------- checks on an output ----------

def probe(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "stream=codec_type,codec_name,width,height,pix_fmt,color_transfer,color_primaries,"
                        "color_space,start_time,duration,nb_frames,avg_frame_rate,r_frame_rate,channels,"
                        "field_order,sample_aspect_ratio:format=start_time,duration,format_name",
                        "-of", "json", path], capture_output=True, text=True, timeout=120)
    try:
        return json.loads(r.stdout or "{}")
    except ValueError:
        return {}


def rate(s):
    try:
        a, _, b = (s or "0/1").partition("/")
        return float(a) / float(b or 1)
    except (ValueError, ZeroDivisionError):
        return 0.0


def frame(path, t):
    """One frame of an output as a small greyscale image (Pillow), or None."""
    try:
        from PIL import Image
        import io
        r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{max(0, t):.3f}", "-i", path,
                            "-frames:v", "1", "-vf", "scale=480:-2,format=gray", "-f", "image2pipe",
                            "-c:v", "png", "-"], capture_output=True, timeout=60)
        return Image.open(io.BytesIO(r.stdout)) if r.stdout else None
    except Exception:
        return None


def differ(a, b, t, region=None):
    """How many pixels differ clearly between two outputs at time t (480 wide).
    region: (top, bottom) as shares of the height. None when it can't be read."""
    fa, fb = frame(a, t), frame(b, t)
    if fa is None or fb is None or fa.size != fb.size:
        return None
    from PIL import ImageChops
    d = ImageChops.difference(fa, fb)
    if region:
        d = d.crop((0, int(d.height * region[0]), d.width, int(d.height * region[1])))
    return sum(d.histogram()[70:])


def differ_aligned(a, b, t, step, box=None, thr=70):
    """differ(), but against b's frame at t and the frames either side of it,
    taking the closest: two exports of one range can sit a frame apart.
    box: (width, height) as shares, from the top left, to look only there;
    thr: how much a pixel must change to count (0-255)."""
    fa = frame(a, t)
    if fa is None:
        return None
    from PIL import ImageChops
    best = None
    for dt in (0, -step, step):
        fb = frame(b, t + dt)
        if fb is None or fb.size != fa.size:
            continue
        d = ImageChops.difference(fa, fb)
        if box:
            d = d.crop((0, 0, int(d.width * box[0]), int(d.height * box[1])))
        n = sum(d.histogram()[thr:])
        best = n if best is None else min(best, n)
    return best


def check_video(path, want_len, item, height, hdr):
    """Problems with an MP4 output, as a list of short strings."""
    bad = []
    info = probe(path)
    v = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    a = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), None)
    if not v:
        return ["no video stream in the output"]
    fps = rate(v.get("avg_frame_rate")) or 24.0
    n = int(v.get("nb_frames") or 0)
    got = n / fps if n else float(v.get("duration") or 0)
    if abs(got - want_len) > 1.5 / fps + 0.05:
        bad.append(f"length {got:.2f} s, asked {want_len:.2f} s")
    if not a:
        bad.append("no sound in the output")
    else:
        gap = float(a.get("start_time") or 0) - float(v.get("start_time") or 0)
        if abs(gap) > 0.06:
            bad.append(f"sound starts {gap:+.2f} s against the picture")
        if int(a.get("channels") or 0) != 2:
            bad.append(f"{a.get('channels')} sound channels (stereo expected)")
    want = c.out_size(item.size, height, getattr(item, "sar", 1.0))
    if (int(v.get("width") or 0), int(v.get("height") or 0)) != tuple(want):
        bad.append(f"shape {v.get('width')}x{v.get('height')}, expected {want[0]}x{want[1]}")
    if v.get("sample_aspect_ratio") not in (None, "1:1", "N/A", "0:1"):
        bad.append(f"non-square pixels in the output ({v.get('sample_aspect_ratio')})")
    if hdr:
        if (v.get("color_transfer") or "") in c.HDR_TRANSFERS or "10" in (v.get("pix_fmt") or ""):
            bad.append(f"still HDR: {v.get('color_transfer')} {v.get('pix_fmt')}")
        if (v.get("color_primaries") or "bt709") not in ("bt709", "unknown"):
            bad.append(f"colour primaries {v.get('color_primaries')} (BT.709 expected)")
    return bad


def check_gif(path, want_len):
    bad, extra = [], {}
    info = probe(path)
    v = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
    if not v:
        return ["not a readable GIF"], extra
    size = os.path.getsize(path)
    n = int(v.get("nb_frames") or 0)
    w, h = int(v.get("width") or 0), int(v.get("height") or 0)
    dur = float(info.get("format", {}).get("duration") or v.get("duration") or 0)
    extra = {"gif": f"{w}x{h}, {n} frames, {size / 1e6:.1f} MB"
                    + (f", {size / (w * h * n):.2f} bytes a pixel a frame" if w and h and n else "")}
    if dur and abs(dur - want_len) > 0.35:
        bad.append(f"length {dur:.2f} s, asked {want_len:.2f} s")
    if size > GIF_FLAG:
        bad.append(f"{size / 1e6:.1f} MB, over {GIF_FLAG / 1e6:.0f} MB (the {G.GIF_BUDGET / 1e6:.0f} MB budget is an aim)")
    return bad, extra


# ---------- the cases for one file ----------

def index_con():
    try:
        import index_db as IX
        con = sqlite3.connect(f"file:{IX.DB_PATH}?mode=ro", uri=True, timeout=10)
        con.execute("SELECT 1 FROM media LIMIT 1")
        return con
    except Exception:
        return None


def line_spot(con, item):
    """(clip start, seconds into the clip where a known line is on screen,
    seconds into the clip where none is, the indexed track's stream id), or None. The line is one with at
    least 2.5 s of silence before it, so the clip opens on a stretch with
    no subtitle to compare against."""
    if con is None:
        return None
    try:
        row = con.execute("SELECT id, stream_id FROM media WHERE path = ? AND (script IS NULL OR script != 'commentary')"
                          " ORDER BY (source = 'text') DESC, id LIMIT 1", (item.src,)).fetchone()
        if not row:
            return None
        lo, hi = int(item.duration * 0.25 * 1000), int(item.duration * 0.75 * 1000)
        rows = con.execute("SELECT start_ms, end_ms FROM lines WHERE media_id = ? AND end_ms > ? AND start_ms < ?"
                           " ORDER BY start_ms", (row[0], lo, hi)).fetchall()
        prev_end = lo
        for a, b in rows:
            if a - prev_end >= 2500 and 1200 <= b - a <= 8000 and a / 1000 + CLIP < item.duration:
                start = round(a / 1000 - 1.5, 1)
                return start, min((a + b) / 2000 - start, CLIP - 0.4), 0.5, str(row[1])
            prev_end = max(prev_end, b)
        return None
    except sqlite3.Error:
        return None


def sub_tracks(item):
    """One subtitle track per kind present: {kind: Tautulli stream}."""
    out = {}
    for s in item.part["streams"]:
        if str(s.get("type")) != "3":
            continue
        codec = (s.get("subtitle_codec") or "").lower()
        ext = s.get("subtitle_location") == "external"
        kind = ("text-sidecar" if ext and codec in c.SUB_EXT else "text" if codec in c.TEXT_SUBS and not ext else
                "pgs" if codec in PGS and not ext else "vobsub" if codec in VOB and not ext else None)
        if kind and (kind not in out or s.get("subtitle_language_code") == "eng"
                     and out[kind].get("subtitle_language_code") != "eng"):
            out[kind] = s
    return out


def run_file(it, done, con):
    """Every case for one sampled file. Yields result rows."""
    base = {"rk": it["rk"], "title": it["title"], "path": it["path"], "kinds": it["f"]}
    try:
        item = c.inspect_library(it["rk"])
    except Exception as e:
        yield {**base, "case": "open", "ok": False, "error": f"{type(e).__name__}: {e}"[:400]}
        return
    src = probe(item.src)
    sv = next((s for s in src.get("streams", []) if s.get("codec_type") == "video"), {})
    known = [k.split(":", 1)[1] for k in it["f"] if k.startswith("known:")]
    if (sv.get("field_order") or "progressive") not in ("progressive", "unknown") and "interlaced" not in known:
        known.append("interlaced")
    if abs(float(src.get("format", {}).get("start_time") or 0)) > 0.05:
        known.append("start-not-0")
    r, avg = rate(sv.get("r_frame_rate")), rate(sv.get("avg_frame_rate"))
    if r and avg and abs(r - avg) / avg > 0.02:
        known.append("vfr")
    base["known"] = known
    base["source"] = (f"{sv.get('codec_name')} {sv.get('width')}x{sv.get('height')} {sv.get('pix_fmt')} "
                      f"{item.transfer or 'sdr'} {item.fps} fps, start {src.get('format', {}).get('start_time')}")
    if item.unclippable:
        yield {**base, "case": "open", "ok": True, "note": f"not clippable by design: {item.unclippable}"}
        return
    dur = item.duration
    spot = line_spot(con, item)
    mid, line_at, quiet_at, line_track = spot if spot else (round(dur * 0.5, 1), None, None, None)
    work = os.path.join(OUT, "work", it["rk"])
    os.makedirs(work, exist_ok=True)
    subs = sub_tracks(item)
    four_k = item.size and item.size[0] >= 3000

    def video(name, start, length=CLIP, height=720, limit=None, **kw):
        def go(on_proc):
            p = c.plan(item, start, start + length, dest="share", height=height, check_limit=False, **kw)
            p.target, p.staging = os.path.join(work, f"{name}.mp4"), os.path.join(work, "staging")
            return c.encode(p, on_proc=on_proc)[0]
        return name, go, limit or max(240, 60 * length), ("video", length, height)

    def gif(name, start, length, caption):
        def go(on_proc):
            p = c.plan(item, start, start + length, dest="share", fmt="gif", caption=caption, check_limit=False)
            p.target, p.staging = os.path.join(work, f"{name}.gif"), os.path.join(work, "staging")
            return c.encode(p, on_proc=on_proc)[0]
        return name, go, 300, ("gif", length, None)

    def preview(name, start, sub=None):
        def go(on_proc):
            p = c.plan(item, start, start + CLIP, subs=sub is not None, sub_id=sub and sub.get("id"),
                       dest="share", height=480, check_limit=False)
            p.height, p.gif_preview = c.PREVIEW_HEIGHT, False
            out = os.path.join(work, f"{name}.mp4")
            c.render_preview(p, out, on_proc=on_proc)
            return out
        return name, go, 180, ("preview", CLIP, c.PREVIEW_HEIGHT)

    cap = G.default_caption(item.src, mid, mid + 2.0, con=con) if con is not None else []
    cap_at = 1.0
    if cap:
        a, b = max(cap[0]["start"], mid), min(cap[0]["end"], mid + 2.0)
        cap_at = min(1.9, max(0.1, (a + b) / 2 - mid))
    cases = [video("video-plain", mid, subs=False),
             video("video-label", mid, subs=False, attrib={"on": True}),
             video("video-start", 2.0 if dur > 30 else 0.0, subs=False),
             video("video-end", max(0.0, dur - CLIP), subs=False)]
    for kind, s in subs.items():
        cases.append(video(f"video-subs-{kind}", mid, sub_id=s.get("id")))
    if four_k:
        cases.append(video("video-source-size", round(dur * 0.2, 1), height=2160, limit=900, subs=False))
    cases += [gif("gif-2s", mid, 2.0, cap or [{"start": mid, "end": mid + 2.0, "text": "Library sweep"}]),
              gif("gif-2s-bare", mid, 2.0, None),
              gif("gif-10s", mid, min(10.0, max(2.0, dur - mid - 1)), None),
              preview("preview", mid)]
    for kind in ("pgs", "vobsub"):
        if kind in subs:
            cases.append(preview(f"preview-subs-{kind}", mid, subs[kind]))

    made = {}
    for name, go, limit, (what, length, height) in cases:
        if (it["rk"], name) in done:
            continue
        if os.path.exists(os.path.join(OUT, "STOP")):
            return
        m = measured(go, limit)
        row = {**base, "case": name, "ok": m["ok"], "secs": m["secs"], "peak_mb": m["peak_mb"],
               "x_realtime": round(m["secs"] / length, 1), "error": m["error"]}
        if m["stopped"] == "memory":
            row["error"] = f"stopped: memory passed {MEM_CAP // 1024 ** 2} MB"
        elif m["stopped"] == "time":
            row["error"] = f"stopped: still running after {int(limit)} s (hung or very slow)"
        if m.get("diag"):
            row["cmd"] = (m["diag"].get("ffmpeg_cmd") or "")[:3000]
            row["log"] = (m["diag"].get("ffmpeg_log") or "")[-1500:]
        out = m.get("result") if m["ok"] else None
        if out and os.path.exists(out):
            made[name] = out
            row["bytes"] = os.path.getsize(out)
            try:
                if what == "video":
                    bad = check_video(out, length, item, height, item.hdr)
                elif what == "preview":
                    info = probe(out)
                    pv = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), None)
                    bad = [] if pv and float(info.get("format", {}).get("duration") or 0) > length - 1 else [
                        "the preview is unreadable or short"]
                else:
                    bad, extra = check_gif(out, length)
                    row.update(extra)
                # Things that must be visibly drawn, against the plain twin.
                plain = made.get("video-plain")
                if name == "video-label" and plain:
                    # Only the label's corner, and smaller changes: its see-through
                    # backing barely darkens a bright wall, so on one film's
                    # office scene a whole-frame check (> 70, 120 pixels) counts 118
                    # though the label is there. Measured on that frame: 1,079 in
                    # the corner at > 24, 0 outside it.
                    n = differ_aligned(out, plain, CLIP / 2, 1 / (rate(item.fps) or 24.0), box=(.45, .2), thr=24)
                    if n is not None and n < 300:
                        # The count and the time with it, so a false alarm can be told
                        # from a missing label.
                        bad.append(f"the attribution label isn't in the picture ({n} pixels differ at {CLIP / 2:g} s)")
                burned = subs.get(name[len("video-subs-"):]) if name.startswith("video-subs-") else None
                if burned is not None and str(burned.get("id")) != line_track:
                    # Only the indexed track is known to have a line at that moment.
                    # Another track (forced, signs, another language, a sidecar timed
                    # a little differently) may rightly show nothing, and checking
                    # it gives false alarms.
                    row["subs_checked"] = "not checked: not the indexed track"
                elif name.startswith("video-subs-") and plain and line_at is not None:
                    # More of the picture must differ from the plain twin while the
                    # line is up than just before it (two encodes never match exactly).
                    step = 1 / (rate(item.fps) or 24.0)
                    n, quiet = differ_aligned(out, plain, line_at, step), differ_aligned(out, plain, quiet_at, step)
                    if n is not None and quiet is not None:
                        if n < 1.4 * quiet + 40:
                            bad.append("no subtitle drawn where the index has a line")
                        row["subs_checked"] = f"{n} against {quiet}"
                if name == "gif-2s-bare" and made.get("gif-2s"):
                    # At a moment the caption is up: a line from the index may
                    # only start late in the 2 s, so always looking at 1.0 s
                    # gives false alarms.
                    n = differ(made["gif-2s"], out, cap_at, region=(0.5, 1.0))
                    if n is not None and n < 80:
                        bad.append("the GIF's caption isn't in the picture")
                if what == "video" and "interlaced" in known and combed(out):
                    mv = motion(out)
                    if mv is not None and mv < STILL_MOTION:
                        row["comb_checked"] = f"not checked: still picture (motion {mv:.2f})"
                    else:
                        bad.append("the output looks combed (interlaced lines left in)")
                if bad:
                    row["ok"], row["error"] = False, "; ".join(bad)
            except Exception as e:
                row["check_error"] = f"{type(e).__name__}: {e}"[:300]
        elif m["ok"]:
            row["ok"], row["error"] = False, "no output file"
        row.pop("known", None)
        row["file_kinds"] = known
        if not row["ok"]:
            row["known"] = explain(known, row["error"])
        if m["peak_mb"] * 1024 ** 2 > MEM_NOTE:
            row["note"] = f"memory passed {MEM_NOTE // 1024 ** 2} MB"
        yield row
        # Never pin the CPU for long: rest in step with the work just done.
        time.sleep(min(120, max(1.0, m["secs"] * ARGS.rest)))

    kept = sum(os.path.getsize(os.path.join(dp, f)) for dp, _, fs in os.walk(os.path.join(OUT, "failed"))
               for f in fs) if os.path.isdir(os.path.join(OUT, "failed")) else 0
    for name, out in made.items():
        failed = any(True for r in RESULTS if r["rk"] == it["rk"] and r["case"] == name and not r["ok"])
        # A failed comparison keeps its twin too (the label against the plain export).
        failed = failed or (name == "video-plain" and any(True for r in RESULTS if r["rk"] == it["rk"]
                                                          and r["case"] == "video-label" and not r["ok"]))
        # Kept for a look: failed outputs, and one plain export of each file of
        # a kind with a known finding (combing can't be measured reliably).
        look = known and name == "video-plain"
        if (failed or look) and kept < KEEP_FAILED and os.path.exists(out):
            kept += os.path.getsize(out)
            os.makedirs(os.path.join(OUT, "failed" if failed else "look"), exist_ok=True)
            shutil.move(out, os.path.join(OUT, "failed" if failed else "look", f"{it['rk']}-{os.path.basename(out)}"))
    shutil.rmtree(work, ignore_errors=True)


# ---------- report ----------

def report(items, sample):
    rows = RESULTS
    lines = ["# Library sweep", f"({datetime.now().strftime('%Y-%m-%d %a')}) tools/library_sweep.py", ""]
    files = {r["rk"] for r in rows}
    rows = [r for r in rows if r["case"] != "end"]
    bad = [r for r in rows if not r["ok"]]
    new = [r for r in bad if not r.get("known")]
    lines += [f"- Library: {len(items)} files surveyed. Sample: {len(sample)} files; {len(files)} run so far.",
              f"- Runs: {len(rows)}. Failed or wrong: {len(bad)} ({len(new)} not explained by a known finding).",
              ""]
    if bad:
        lines += ["## Failed or wrong", "", "|File|Case|What|Known as|Time|Memory|", "|---|---|---|---|---|---|"]
        for r in sorted(bad, key=lambda r: (bool(r.get("known")), r["title"], r["case"])):
            k = "; ".join(KNOWN.get(x, x) for x in r.get("known") or [])
            err = (r.get("error") or "").replace("|", "/").replace("\n", " ")[:300]
            if not k and r.get("file_kinds"):
                k = "new (file is: " + ", ".join(r["file_kinds"]) + ")"
            lines.append(f"|{r['title']}|{r['case']}|{err}|{k or 'new'}|{r.get('secs', '')} s|{r.get('peak_mb', '')} MB|")
        lines += ["", "Each failure's source, command and log tail are in `results.jsonl` (one JSON row per run)."
                  " Failed outputs are kept in `failed/` (300 MB at most, with `look/`).", ""]
    ok = [r for r in rows if r["ok"] and r.get("secs")]
    slow = sorted(ok, key=lambda r: -r.get("x_realtime", 0))[:10]
    heavy = sorted(ok, key=lambda r: -r.get("peak_mb", 0))[:10]
    if slow:
        lines += ["## Slowest runs that passed", "", "|File|Case|Time|Times real time|Memory|", "|---|---|---|---|---|"]
        lines += [f"|{r['title']}|{r['case']}|{r['secs']} s|{r.get('x_realtime')}|{r['peak_mb']} MB|" for r in slow]
        lines += ["", "## Most memory", "", "|File|Case|Memory|Source|", "|---|---|---|---|"]
        lines += [f"|{r['title']}|{r['case']}|{r['peak_mb']} MB|{r.get('source', '')}|" for r in heavy]
        lines.append("")
    odd = defaultdict(set)
    for r in rows:
        for k in r.get("file_kinds") or []:
            odd[k].add(r["title"])
    if odd:
        lines += ["## Sampled files of a kind with a known finding", "",
                  "One plain export of each is kept in `look/` to judge by eye.", "", "|Kind|Files|", "|---|---|"]
        lines += [f"|{KNOWN.get(k, k)}|{', '.join(sorted(v))}|" for k, v in sorted(odd.items())]
        lines.append("")
    gifs = [r for r in rows if r.get("gif")]
    if gifs:
        lines += ["## GIF sizes (for the size budget)", "", "|File|Case|Result|", "|---|---|---|"]
        lines += [f"|{r['title']}|{r['case']}|{r['gif']}|" for r in gifs]
        lines.append("")
    count = Counter(f for it in items for f in it["f"])
    covered = Counter(f for it in sample if it["rk"] in files for f in it["f"])
    lines += ["## What the library holds", "",
              "Counted from the media server's own metadata. \"Run\" is how many sampled files of that kind have been run.",
              "", "|Kind|Files|Run|", "|---|---|---|"]
    for f, n in sorted(count.items()):
        lines.append(f"|{f}|{n}|{covered.get(f, 0)}|")
    passed = defaultdict(list)
    for r in rows:
        passed[r["title"]].append(("✓ " if r["ok"] else "✗ ") + r["case"])
    lines += ["", "## Every file run", "", "|File|Cases|", "|---|---|"]
    lines += [f"|{t}|{', '.join(cs)}|" for t, cs in sorted(passed.items())]
    with open(os.path.join(OUT, "report.md"), "w") as fh:
        fh.write("\n".join(lines) + "\n")


def main():
    global ARGS, OUT, RESULTS
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="/config/sweep")
    ap.add_argument("--max-files", type=int, default=50)
    ap.add_argument("--per-kind", type=int, default=2)
    ap.add_argument("--hours", type=float, default=8.0)
    ap.add_argument("--rest", type=float, default=0.5)
    ap.add_argument("--only", default="")
    ap.add_argument("--survey-only", action="store_true")
    ap.add_argument("--fresh", action="store_true")
    ARGS = ap.parse_args()
    OUT = ARGS.out
    os.makedirs(OUT, exist_ok=True)
    stop = os.path.join(OUT, "STOP")
    if os.path.exists(stop):
        os.remove(stop)
    try:
        os.nice(10)                  # the sweep's own work; each ffmpeg adds the app's nice 19 and idle I/O
    except OSError:
        pass
    res_path = os.path.join(OUT, "results.jsonl")
    if ARGS.fresh and os.path.exists(res_path):
        os.rename(res_path, res_path + f".{int(time.time())}")
    RESULTS = []
    if os.path.exists(res_path):
        with open(res_path) as fh:
            for ln in fh:
                try:
                    RESULTS.append(json.loads(ln))
                except ValueError:
                    pass
    done = {(r["rk"], r["case"]) for r in RESULTS}
    items = survey()
    sample = pick(items)
    report(items, sample)
    log(f"sample: {len(sample)} files; {len({r['rk'] for r in RESULTS})} already run")
    if ARGS.survey_only:
        return
    con = index_con()
    if con is None:
        log("the dialogue index isn't readable: subtitle-drawn checks and GIF captions from dialogue are skipped")
    t_end = time.time() + ARGS.hours * 3600
    for i, it in enumerate(sample, 1):
        if os.path.exists(stop):
            log("STOP file found: ending")
            break
        if time.time() > t_end:
            log(f"--hours {ARGS.hours} reached: ending (run again to carry on)")
            break
        if (it["rk"], "end") in done:
            continue
        log(f"file {i}/{len(sample)}: {it['title']} ({it['size'] / 1e9:.1f} GB)")
        complete = True
        for row in run_file(it, done, con):
            RESULTS.append(row)
            with open(res_path, "a") as fh:
                fh.write(json.dumps(row) + "\n")
            if not row["ok"]:
                log(f"  ✗ {row['case']}: {(row.get('error') or '')[:160]}")
        if os.path.exists(stop):
            complete = False
        if complete:
            mark = {"rk": it["rk"], "title": it["title"], "case": "end", "ok": True}
            RESULTS.append(mark)
            with open(res_path, "a") as fh:
                fh.write(json.dumps(mark) + "\n")
        report(items, sample)
    report(items, sample)
    log("done: " + os.path.join(OUT, "report.md"))


if __name__ == "__main__":
    main()
