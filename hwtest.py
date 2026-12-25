#!/usr/bin/env python3
"""hwtest.py - try the hardware encoders on one video file, no Plex or
Tautulli needed (for testing a GPU on another machine).

    docker run --rm --device /dev/dri \\
        -v /path/to/videos:/media:ro -v /tmp/mc-out:/out \\
        media-clips python3 hwtest.py /media/FILE.mkv [options]

NVIDIA: --gpus all instead of --device /dev/dri (Windows: Docker Desktop
with WSL2; Linux: the NVIDIA container toolkit).

Prints the GPU, libva's driver and each encoder's test result, then cuts one
clip per encoder asked for (default: whatever Auto picks) into /out, with
the same graph the app uses: GPU decode when it applies, tone-map for HDR,
burned-in subtitles with --subs, the app's audio chain. Compare the files
side by side.

Options:
    --start 60 --length 20   where and how long (seconds, or 1:02:03)
    --height 720             480, 720, 1080 or 2160
    --encoder auto|qsv|nvenc|vaapi|cpu|all   all: every hardware kind, plus the CPU
    --codec h264|hevc        the hardware encoders' codec (the CPU is always H.264)
    --subs N                 burn in subtitle track N (0-based, text or image)
    --no-hw-decode           decode on the CPU
    --quality 20             Encode quality, as the app uses it (plus the encoder's offset)
    --quality 20,24,26,28    several: the sweep for each encoder's quality offset. libx264
                             at 20 first as the yardstick, then one export per value per
                             encoder, and a table of video kbps, MB, time, size against
                             libx264 and SSIM against libx264, with the value whose bitrate
                             matches libx264's; the app's offsets are left off, so the
                             numbers are the encoders' own
    --kbps N                 a capped bitrate instead (Make smaller's way)
    --attrib                 the attribution label on, as the app draws it
    --no-tonemap             HDR files only: skip the tone-map (colours come out wrong);
                             run once with and once without to see the tone-map's own CPU cost
    --preview                time the app's video preview instead (360p, the preview
                             encoder settings, GPU decode when it applies, no label),
                             3 renders per encoder: each preview is a fresh ffmpeg, so
                             the first and the others show startup cost vs steady
    --preview-q 24,26,28     with --preview on Quick Sync or VA-API: the app's libx264
                             preview, then one per constant QP listed (instead of 3 at the
                             app's own), and a table of kbps, MB, time and keyframe jump
"""
import argparse
import json
import logging
import os
import resource
import subprocess
import sys
import threading
import time
from datetime import datetime
from unittest import mock

import attribution as A
import clipper as c
import encoders as E
import settings as S

SWEEP_REF = 20      # the sweep's yardstick: libx264 at the shipped Encode quality
SWEEP_PRISTINE = 6  # the sweep's near-lossless reference for SSIM (not in the table)

CHOICES = {"auto": E.AUTO, "qsv": E.QSV, "nvenc": E.NVENC, "vaapi": E.VAAPI, "cpu": E.CPU}


def streams(path, kind):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", kind, "-show_entries",
                          "stream=codec_name:stream_tags=language,title", "-of", "json", path],
                         capture_output=True, text=True, errors="replace", check=True).stdout
    return json.loads(out).get("streams") or []


def item_for(src):
    fps, transfer, dovi, size, vcodec, matrix, sar = c.video_info(src)
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", src],
                         capture_output=True, text=True, errors="replace").stdout.strip()
    hdr = transfer in c.HDR_TRANSFERS
    name = os.path.splitext(os.path.basename(src))[0]
    return c.Item(row_id=None, rating_key="0", sd={}, md={}, kind="movie", show=name, year="", top="Movies",
                  ep="", tag_title=name, duration=int(float(out or 0)), version={}, part={"streams": []},
                  src=src, dyn="HDR" if hdr else "SDR", fps=fps, transfer=transfer, dovi=dovi, size=size,
                  hdr=hdr, tm_desc="hable" if hdr else "none", vcodec=vcodec, sar=sar, matrix=matrix)


class CpuWatch:
    """CPU use while one export runs, to see how hard it works the server.
    ffmpeg's: exact CPU seconds (getrusage of the reaped children), average
    cores busy over the run, and the busiest 0.5 s (its /proc times sampled).
    The whole machine's: /proc/stat sampled the same way, so Plex or the
    indexer show up there too (a container sees the host's CPUs)."""
    STEP = 0.5

    def __init__(self):
        self.cores = os.cpu_count() or 1
        self.tick = os.sysconf("SC_CLK_TCK")

    @staticmethod
    def _sys():
        f = open("/proc/stat").readline().split()[1:]
        v = [int(x) for x in f]
        idle = v[3] + (v[4] if len(v) > 4 else 0)
        return sum(v), idle

    def _kids(self):
        """CPU ticks of every process below this one (nice -> ffmpeg is one pid)."""
        par, ticks = {}, {}
        for d in os.listdir("/proc"):
            if not d.isdigit():
                continue
            try:
                st = open(f"/proc/{d}/stat").read()
            except OSError:
                continue
            f = st[st.rfind(")") + 2:].split()
            par[int(d)] = int(f[1])
            ticks[int(d)] = int(f[11]) + int(f[12])
        mine, todo = set(), [os.getpid()]
        while todo:
            p = todo.pop()
            for k, pp in par.items():
                if pp == p and k not in mine:
                    mine.add(k)
                    todo.append(k)
        return {k: ticks[k] for k in mine}

    def _run(self):
        last_sys, last_k, last_t = self._sys(), self._kids(), time.monotonic()
        while not self._stop.wait(self.STEP):
            now_sys, now_k, now_t = self._sys(), self._kids(), time.monotonic()
            dt = now_t - last_t
            tot, idle = now_sys[0] - last_sys[0], now_sys[1] - last_sys[1]
            if tot > 0:
                self.sys_samples.append(100 * (1 - idle / tot))
            used = sum(v - last_k.get(k, 0) for k, v in now_k.items())
            if dt > 0:
                self.peak = max(self.peak, used / self.tick / dt)
            last_sys, last_k, last_t = now_sys, now_k, now_t

    def __enter__(self):
        self.peak, self.sys_samples = 0.0, []
        r = resource.getrusage(resource.RUSAGE_CHILDREN)
        self._r0, self._t0 = r.ru_utime + r.ru_stime, time.monotonic()
        self._stop = threading.Event()
        self._th = threading.Thread(target=self._run, daemon=True)
        self._th.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._th.join()
        r = resource.getrusage(resource.RUSAGE_CHILDREN)
        self.cpu = r.ru_utime + r.ru_stime - self._r0
        self.wall = time.monotonic() - self._t0

    def line(self, clip_secs):
        avg = self.cpu / self.wall if self.wall else 0
        s = self.sys_samples
        whole = (f"whole machine avg {sum(s) / len(s):.0f}%, peak {max(s):.0f}%" if s else "whole machine: too short to sample")
        return (f"ffmpeg {self.cpu:.1f} CPU-s ({self.cpu / clip_secs:.2f} per clip second) · "
                f"avg {avg:.1f} of {self.cores} cores ({100 * avg / self.cores:.0f}%), "
                f"peak {self.peak:.1f} · {whole}")


def summary(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=codec_name,width,height,pix_fmt,color_transfer:format=bit_rate",
                          "-of", "json", path], capture_output=True, text=True, errors="replace").stdout
    d = json.loads(out or "{}")
    v = (d.get("streams") or [{}])[0]
    kbps = int(d.get("format", {}).get("bit_rate") or 0) // 1000
    return (f"{v.get('codec_name')} {v.get('width')}x{v.get('height')} {v.get('pix_fmt')} "
            f"{v.get('color_transfer') or 'untagged'} · {kbps} kbps · {os.path.getsize(path) / 1e6:.1f} MB")


def rate_size(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=bit_rate", "-of", "csv=p=0", path],
                         capture_output=True, text=True, errors="replace").stdout.strip()
    return int(out or 0) // 1000, os.path.getsize(path) / 1e6


def video_kbps(path):
    """The video stream's own bitrate (the totals carry 192 kbps of audio)."""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=bit_rate",
                          "-of", "csv=p=0", path], capture_output=True, text=True, errors="replace").stdout.strip()
    try:
        return int(out) // 1000
    except ValueError:
        return 0


def ssim(path, ref):
    """SSIM of one export against the near-lossless reference (the same graph
    and frames, libx264 at SWEEP_PRISTINE), as 0-1 and in dB (-10 log10(1 - SSIM)):
    how close it stays to the source after scaling, tone-map and subtitles.
    Higher is better; under about 0.5 dB apart is hard to see."""
    import math
    import re
    err = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", path, "-i", ref, "-lavfi",
                          "[0:v]format=yuv420p[a];[1:v]format=yuv420p[b];[a][b]ssim", "-f", "null", "-"],
                         capture_output=True, text=True, errors="replace").stderr
    m = re.search(r"All:([0-9.]+)", err)
    if not m:
        return float("nan"), float("nan")
    v = float(m.group(1))
    return v, (99.0 if v >= 1 else -10 * math.log10(1 - v))


def match_quality(points, target):
    """The quality number whose video bitrate would match target, on a straight
    line through log(kbps) between the two sweep points either side of it
    (H.264's bitrate roughly halves every 6 steps). Outside the sweep: the
    line through the two nearest points, flagged as a guess by the caller.
    None if bitrate didn't fall as the number rose."""
    import math
    pts = sorted((q, math.log(k)) for q, k in points if k > 0)
    if len(pts) < 2 or target <= 0:
        return None
    t = math.log(target)
    pairs = list(zip(pts, pts[1:]))
    pick = next(((p0, p1) for p0, p1 in pairs if p1[1] <= t <= p0[1]), None)
    if pick is None:
        pick = pairs[0] if t > pts[0][1] else pairs[-1]
    (q0, l0), (q1, l1) = pick
    if l1 >= l0:
        return None
    return q0 + (t - l0) * (q1 - q0) / (l1 - l0)


def keyframe_jump(path):
    """How much the picture changes going into a keyframe against going into
    any other frame (median of signalstats' YDIF, the mean difference from
    the frame before). 1.00: keyframes blend in; a pulse reads well above
    (x264's default ipratio on grainy test video: 1.38, with ipratio=1.0:
    1.13). Scene cuts land anywhere, so the medians shrug them off."""
    import statistics
    types = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "frame=pict_type", "-of", "csv=p=0", path],
                           capture_output=True, text=True, errors="replace").stdout.split()
    log = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-an", "-vf",
                          "signalstats,metadata=mode=print:key=lavfi.signalstats.YDIF:file=-", "-f", "null", "-"],
                         capture_output=True, text=True, errors="replace").stdout
    ydif = [float(line.split("=", 1)[1]) for line in log.splitlines() if "YDIF=" in line]
    n = min(len(types), len(ydif))
    key = [ydif[i] for i in range(1, n) if types[i].startswith("I")]
    rest = [ydif[i] for i in range(1, n) if not types[i].startswith("I")]
    if not key or not rest:
        return float("nan")
    return statistics.median(key) / max(1e-6, statistics.median(rest))


def main():
    ap = argparse.ArgumentParser(description="Try Media Clips' encoders on one file.")
    ap.add_argument("src")
    ap.add_argument("--start", default="60")
    ap.add_argument("--length", type=float, default=20)
    ap.add_argument("--height", type=int, default=720, choices=sorted(c.HEIGHTS))
    ap.add_argument("--encoder", default="auto", choices=[*CHOICES, "all"])
    ap.add_argument("--subs", type=int)
    ap.add_argument("--no-hw-decode", action="store_true")
    ap.add_argument("--quality", default="20")
    ap.add_argument("--kbps", type=int, default=0)
    ap.add_argument("--attrib", action="store_true")
    ap.add_argument("--codec", default="h264", choices=["h264", "hevc"])
    ap.add_argument("--out", default="/out")
    ap.add_argument("--preview", action="store_true")
    ap.add_argument("--preview-q", default="")
    ap.add_argument("--no-tonemap", action="store_true")
    a = ap.parse_args()
    try:
        qs = [int(q) for q in a.quality.split(",") if q.strip()]
    except ValueError:
        sys.exit(f"--quality takes whole numbers: {a.quality}")
    if not qs or not all(1 <= q <= 51 for q in qs):
        sys.exit("--quality: 1 to 51")
    sweep = len(qs) > 1
    if sweep:
        # The sweep measures the encoders' own numbers, so the app's
        # per-encoder offsets (what the sweep exists to set) stay off.
        E.quality_offset = lambda name: 0
    if sweep and (a.preview or a.kbps):
        sys.exit("several --quality values sweep exports' quality numbers: leave out --preview and --kbps")
    if a.no_tonemap:
        # Same graph minus the tone-map: plain 8-bit 4:2:0 where it was, so the
        # difference in CPU between the two runs is the tone-map itself.
        c.TONEMAP = "format=yuv420p"
    # The app's own log lines (how the video was decoded, any fallback).
    logging.basicConfig(level=logging.INFO, format="         log: %(message)s")
    seen_enc = []       # the encoder the app's own log line says made each preview (a fallback shows)

    class _Enc(logging.Handler):
        def emit(self, r):
            m = r.getMessage()
            if m.startswith("video decode:") and ", encoded with " in m:
                seen_enc.append(m.rsplit(", encoded with ", 1)[1])
    logging.getLogger("uvicorn.error").addHandler(_Enc())

    vendor = E.gpu_vendor() if os.path.exists(E.RENDER_NODE) else None
    print(f"gpu    : {vendor or 'none found'} at {E.RENDER_NODE}"
          f"{'' if os.access(E.RENDER_NODE, os.R_OK | os.W_OK) else ' (no access)'}")
    if E.nvidia_present():
        smi = subprocess.run(["sh", "-c", "nvidia-smi --query-gpu=name,driver_version --format=csv,noheader"],
                             capture_output=True, text=True, errors="replace").stdout.strip()
        print(f"nvidia : {smi or 'present (nvidia-smi not available)'}")
        vendor = vendor or "NVIDIA"
    filters = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True, errors="replace").stdout
    scaler = {"cuda": "scale_cuda", "vaapi": "scale_vaapi"}.get(c.hw_decoder())
    print(f"decode : {c.hw_decoder() or 'CPU only'}"
          + (f" · {scaler} {'present' if f' {scaler} ' in filters else 'MISSING from ffmpeg'}" if scaler else ""))
    print(f"libva  : {os.environ.get('LIBVA_DRIVER_NAME') or 'auto'}")
    for kind in E.ORDER:
        for codec in ("h264", "hevc"):
            name = E.KINDS[kind][codec]
            ok, why = E.test(name, fresh=True)
            print(f"test   : {name:11} {'ok' if ok else why}")

    item = item_for(a.src)       # printed below; each run gets its own (a GPU failure marks the item)
    start = c.parse_time(a.start)
    end = min(item.duration or start + a.length, start + a.length)
    print(f"source : {os.path.basename(a.src)} · {item.size[0]}x{item.size[1]} {item.vcodec[0]} "
          f"{item.vcodec[1]} · {'HDR ' + str(item.transfer) if item.hdr else 'SDR'}"
          f"{' · Dolby Vision ' + str(item.dovi.get('dv_profile')) if item.dovi else ''}")

    sub, sub_codec, image_sub = None, "", False
    if a.subs is not None:
        subs = streams(a.src, "s")
        if not 0 <= a.subs < len(subs):
            sys.exit(f"no subtitle track {a.subs} (the file has {len(subs)})")
        sub_codec = subs[a.subs].get("codec_name") or ""
        image_sub = sub_codec in c.IMAGE_SUBS
        if not image_sub and sub_codec not in c.TEXT_SUBS:
            sys.exit(f"subtitle track {a.subs} is {sub_codec}: not burnable")
        sub = {"id": None, "subtitle_location": "internal", "subtitle_codec": sub_codec}
        tags = subs[a.subs].get("tags") or {}
        print(f"subs   : track {a.subs} · {sub_codec} · {tags.get('language', '?')} {tags.get('title', '')}".rstrip())

    runs = [*E.ORDER, "cpu"] if a.encoder == "all" else [a.encoder]
    own = E.VENDOR_KIND.get(vendor)     # the GPU's own kind: its failure is a real failure
    os.makedirs(a.out, exist_ok=True)
    failed = False

    def go(run, quality, tag=""):
        """One export (or the previews) with one encoder: (file, seconds, encoder used,
        encoder asked for) or None."""
        nonlocal failed
        choice = CHOICES["cpu" if run == "cpu" else run]
        vals = {"hardware_acceleration": 0 if a.no_hw_decode and run == "cpu" else 1, "encoder": choice}
        real = S.get
        with mock.patch.object(S, "get", side_effect=lambda k: vals[k] if k in vals else real(k)):
            item = item_for(a.src)
            if a.no_hw_decode:
                item.hw_failed = True        # hw_decode_why_not: CPU decode, whatever the switch
            enc = E.encoder_for("h264" if run == "cpu" else a.codec)
            if run not in ("auto", "cpu") and enc == E.CPU_ENCODER:
                print(f"{run:6} : skipped, its test failed: {E.resolve((a.codec,))[1]}")
                if a.encoder != "all" or run == own:
                    failed = True
                return None
            why = c.hw_decode_why_not(item)
            print(f"{run:6} : decode {'GPU' if not why else 'CPU (' + why + ')'}, encode {enc}")
            name = f"{item.tag_title} - {run} - {enc}{tag}{' - no-tonemap' if a.no_tonemap else ''}.mp4"
            p = c.Plan(item=item, start=start, end=end, dest="share", encoder=enc, quality=quality,
                       a_idx=0, a_desc="", sub=sub, sub_pos=a.subs, sub_codec=sub_codec, image_sub=image_sub,
                       sub_desc="", saved=datetime.now().astimezone(), target=os.path.join(a.out, name),
                       staging=os.path.join(a.out, ".staging"), comment="", height=a.height, kbps=a.kbps,
                       attrib=A.fixed(item) if a.attrib else None)
            if not streams(a.src, "a"):
                sys.exit("the file has no audio track (exports need one)")
            if a.preview:
                p.height, p.attrib = c.PREVIEW_HEIGHT, None
                pv = E.preview_encoder()
                if pv != enc:
                    print(f"{run:6} : preview encoder {pv}")
                times = []
                kind = "vaapi" if E.is_vaapi(pv) else "qsv" if pv.endswith("_qsv") else None
                qps = [int(q) for q in a.preview_q.split(",") if q.strip()] if a.preview_q and kind else []
                # With --preview-q: the app's libx264 preview first as the yardstick,
                # then one preview per QP, and a table to compare at the end.
                pruns = ([("libx264", "libx264", None)] + [(f"qp {q}", pv, q) for q in qps] if qps
                        else [(str(i), pv, None) for i in range(1, 4)])
                rows = []
                for label, want, q in pruns:
                    if q is not None:
                        c.PREVIEW_QP[kind] = q
                    c.PREVIEW_ENCODER = "libx264" if want == "libx264" and want != pv else ""
                    out = os.path.join(a.out, f"{item.tag_title} - preview - {run} - {label.replace(' ', '')}.mp4")
                    seen_enc.clear()
                    t0 = time.monotonic()
                    try:
                        c.render_preview(p, out)
                    except c.ClipError as e:
                        print(f"{run:6} : preview {label} FAILED with {want}: {e}")
                        failed = True
                        break
                    finally:
                        c.PREVIEW_ENCODER = ""
                    secs = time.monotonic() - t0
                    used = seen_enc[-1] if seen_enc else "?"
                    if want == pv:
                        times.append(secs)
                    note = "" if used == want else f" · FELL BACK to {used}"
                    print(f"{run:6} : preview {label} · {end - start:.1f} s in {secs:.1f} s{note} · {summary(out)}")
                    if used != want:
                        failed = True
                    if qps:
                        rows.append((label if q is None else f"{pv} {label}", out, secs))
                if rows:
                    print(f"{run:6} : compare (keyframe jump: the picture's change into each keyframe "
                          f"against the frames between, 1.00 = no pulse)")
                    print(f"         {'preview':<20} {'kbps':>6} {'MB':>6} {'time':>6} {'keyframe jump':>14}")
                    for label, out, secs in rows:
                        kb, mb = rate_size(out)
                        print(f"         {label:<20} {kb:>6} {mb:>6.2f} {secs:>5.1f}s {keyframe_jump(out):>13.2f}x")
                if times:
                    print(f"{run:6} : preview {pv} · first {times[0]:.1f} s, "
                          f"then {sum(times[1:]) / max(1, len(times) - 1):.1f} s on average")
                if item.hw_failed and not a.no_hw_decode:
                    print("         GPU decode failed on this file and the app decoded on the CPU (see the log)")
                    failed = True
                return None
            t0 = time.monotonic()
            try:
                with CpuWatch() as cw:
                    final, warnings = c.encode(p, on_progress=lambda f: print(
                        f"\r{run:6} : {f * 100:5.1f}%", end="", file=sys.stderr, flush=True))
            except c.ClipError as e:
                print(f"\r{run:6} : FAILED with {enc}: {e}")
                failed = True
                return None
            secs = time.monotonic() - t0
            if p.encoder != enc:
                # encode() retried on the CPU: the file is libx264, not this encoder.
                fixed = os.path.join(os.path.dirname(final), os.path.basename(final).replace(enc, p.encoder))
                os.replace(final, fixed)
                final = fixed
                print(f"\r{run:6} : FAILED with {enc}; the app fell back to {p.encoder} (see the log line above)")
                failed = True
            print(f"\r{run:6} : {p.encoder} · {end - start:.1f} s in {secs:.1f} s "
                  f"({(end - start) / secs:.1f}x) · {summary(final)}")
            print(f"         {final}")
            print("         cpu: " + cw.line(end - start))
            if item.hw_failed and not a.no_hw_decode:
                print("         GPU decode failed on this file and the app decoded on the CPU (see the log)")
                failed = True
            if warnings:
                print("         ffmpeg: " + " | ".join(warnings.splitlines()[-3:]))
            return final, secs, p.encoder, enc

    if not sweep:
        for run in runs:
            go(run, qs[0])
        sys.exit(1 if failed else 0)

    # The sweep: a near-lossless reference for SSIM, libx264 at the shipped
    # quality as the yardstick, then each encoder at each value.
    ref_q = SWEEP_REF
    print(f"sweep  : libx264 at {SWEEP_PRISTINE} (SSIM reference) and {ref_q} (yardstick), "
          f"then {', '.join(map(str, qs))} per encoder")
    pristine = go("cpu", SWEEP_PRISTINE, f" - q{SWEEP_PRISTINE} reference")
    ref = go("cpu", ref_q, f" - q{ref_q}")
    if not pristine or not ref:
        sys.exit(1)
    ref_kb = video_kbps(ref[0])
    rows = [("libx264", ref_q, ref[0], ref[1])]
    for run in runs:
        if run == "cpu":
            continue
        for q in qs:
            got = go(run, q, f" - q{q}")
            if got:
                f, secs, used, asked = got
                if used == asked:           # a fallback to libx264 says nothing about this encoder
                    rows.append((used, q, f, secs))
    print()
    print(f"compare: video kbps (audio left out), size against libx264 at {ref_q}, and SSIM against "
          f"a near-lossless cut (same graph; higher is closer to the source)")
    print(f"         {'encoder':<12} {'q':>3} {'kbps':>6} {'MB':>6} {'time':>6} {'vs x264':>8} {'SSIM':>7} {'dB':>6}")
    by_enc = {}
    for enc, q, f, secs in rows:
        kb, mb = video_kbps(f), os.path.getsize(f) / 1e6
        ratio = f"{kb / ref_kb:.2f}x" if ref_kb else "?"
        sv, sdb = ssim(f, pristine[0])
        print(f"         {enc:<12} {q:>3} {kb:>6} {mb:>6.2f} {secs:>5.1f}s {ratio:>8} {sv:>7.4f} {sdb:>6.2f}")
        if enc != "libx264":
            by_enc.setdefault(enc, []).append((q, kb))
    for enc, pts in by_enc.items():
        m = match_quality(pts, ref_kb)
        if m is None:
            print(f"match  : {enc}: no fit (bitrate didn't fall as the number rose)")
            continue
        lo, hi = min(q for q, _ in pts), max(q for q, _ in pts)
        out = "" if lo <= m <= hi else " (outside the sweep, a guess)"
        print(f"match  : {enc}: libx264's {ref_kb} kbps at about {m:.1f}, an offset of {m - ref_q:+.0f}{out}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
