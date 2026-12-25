#!/usr/bin/env python3
"""Facts about a library sweep's failures, for working out their cause.

    docker exec media-clips python3 /app/tools/sweep_explain.py /config/sweep

Takes one or more sweep output folders (library_sweep.py's --out); with none
named it reads /config/sweep. For each failed case in each folder's
results.jsonl it prints, without exporting anything:
  - the source's video and audio streams: codec, field order, frame rates,
    start times and lengths, and where the file ends;
  - ffmpeg's idet on the source at the clip's own spot (are its frames
    interlaced, whatever the container says);
  - the export command's -ss / -t / filters, and whether it deinterlaced;
  - the kept failed output's streams (failed/), when there is one.
Reads only. Each idet decodes ~10 s of the source.
"""
import glob
import json
import os
import re
import shlex
import subprocess
import sys


def run(cmd, timeout=120):
    return subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout)


def probe(path):
    r = run(["ffprobe", "-v", "error", "-show_entries",
             "stream=index,codec_type,codec_name,field_order,r_frame_rate,avg_frame_rate,start_time,duration,"
             "nb_frames,time_base,width,height:stream_tags=DURATION:format=start_time,duration,format_name",
             "-of", "json", path])
    try:
        return json.loads(r.stdout or "{}")
    except ValueError:
        return {}


def streams(info, label):
    f = info.get("format", {})
    print(f"   {label}: {f.get('format_name')}, start {f.get('start_time')}, length {f.get('duration')}")
    for s in info.get("streams", []):
        if s.get("codec_type") not in ("video", "audio"):
            continue
        tag = (s.get("tags") or {}).get("DURATION")
        print(f"     #{s.get('index')} {s.get('codec_type')} {s.get('codec_name')}"
              + (f" {s.get('width')}x{s.get('height')} field_order={s.get('field_order')}"
                 f" r={s.get('r_frame_rate')} avg={s.get('avg_frame_rate')}" if s.get("codec_type") == "video" else "")
              + f" start={s.get('start_time')} dur={s.get('duration') or tag} frames={s.get('nb_frames')}"
              + f" tb={s.get('time_base')}")


def idet(path, at, frames=300):
    r = run(["ffmpeg", "-nostdin", "-hide_banner", "-ss", str(max(0.0, at)), "-i", path, "-map", "0:v:0",
             "-vf", "idet", "-frames:v", str(frames), "-an", "-f", "null", "-"])
    single = multi = None
    for ln in r.stderr.splitlines():
        if "Single frame detection" in ln:
            single = ln.split("detection:")[1].strip()
        if "Multi frame detection" in ln:
            multi = ln.split("detection:")[1].strip()
    rep = re.search(r"Repeated Fields: (.*)", r.stderr)
    return single, multi, rep.group(1).strip() if rep else None


def arg(cmd, flag):
    for i, x in enumerate(cmd[:-1]):
        if x == flag:
            return cmd[i + 1]
    return None


def main(dirs):
    for d in dirs:
        path = os.path.join(d, "results.jsonl")
        if not os.path.exists(path):
            print(f"== {d}: no results.jsonl")
            continue
        rows = [json.loads(ln) for ln in open(path) if ln.strip()]
        bad = [r for r in rows if not r.get("ok")]
        print(f"== {d}: {len(bad)} failed of {len(rows)}")
        seen = set()
        for r in bad:
            print(f"\n-- {r.get('title')} · {r.get('case')}: {r.get('error')}")
            print(f"   source: {r.get('path')}")
            if r.get("path") not in seen and r.get("path") and os.path.exists(r["path"]):
                seen.add(r["path"])
                streams(probe(r["path"]), "source")
            try:
                cmd = shlex.split(r.get("cmd") or "")
            except ValueError:
                cmd = (r.get("cmd") or "").split()
            ss, t = arg(cmd, "-ss"), arg(cmd, "-t")
            filt = arg(cmd, "-filter_complex") or arg(cmd, "-vf")
            print(f"   export: -ss {ss} -t {t}; deinterlaced: {'yes' if filt and 'bwdif' in filt else 'no'}")
            if filt:
                print(f"   filters: {filt[:400]}")
            if ss and r.get("path") and os.path.exists(r["path"]):
                try:
                    s, m, rep = idet(r["path"], float(ss))
                    print(f"   source idet at {ss}: single [{s}] · multi [{m}] · repeated fields [{rep}]")
                except Exception as e:
                    print(f"   source idet: {e}")
            for out in glob.glob(os.path.join(d, "failed", f"{r.get('rk')}-*")):
                info = probe(out)
                if any(s.get("codec_type") == "video" for s in info.get("streams", [])):
                    streams(info, f"output {os.path.basename(out)}")
                    s, m, rep = idet(out, 0, 120)
                    print(f"   output idet: multi [{m}]")
            if r.get("log"):
                tail = [ln for ln in r["log"].splitlines() if ln.strip()][-4:]
                print("   log tail: " + " | ".join(tail)[:500])


if __name__ == "__main__":
    main(sys.argv[1:] or ["/config/sweep"])
