"""A survey for the dialogue index: what is really inside a file's
subtitle tracks, so the ingest rules (language from the text, full
dialogue vs signs/songs, dub vs translation) come from real files, not
labels. Read-only: tracks are copied to a temp folder and deleted.

Run in a throwaway container from the app image (not docker exec), media
mounted read-only, with one glob per file, matched case-insensitively
against the full path:

    docker run --rm --entrypoint python3 \\
      -v /path/to/media:/data/media:ro \\
      -e MEDIA_ROOTS=/data/media \\
      media-clips:local tools/subs_survey.py \\
      '*some movie*' '*some show*s01e03*' \\
      > ~/subs-survey.txt

Each matching file is read once (the whole file, like Dialogue mode's
first read), so a big remux takes a minute or two.
"""
import collections
import fnmatch
import json
import os
import re
import subprocess
import sys
import tempfile

ROOTS = [r for r in os.environ.get("MEDIA_ROOTS", "/data/media").split(":") if r]
VIDEO_EXT = (".mkv", ".mp4", ".m4v", ".avi")
SIDE_EXT = (".srt", ".ass", ".ssa", ".vtt", ".sup", ".sub", ".idx")
TEXT = {"subrip", "ass", "ssa", "webvtt", "mov_text", "text"}
STOP = set("the you i to a and it is that of what in me this be no not we have "
           "your are on do for my was don't i'm it's he she they can just know".split())
TAG = re.compile(r"\{[^}]*\}")


def find(patterns):
    pats = [p.lower() for p in patterns]
    hits = []
    for root in ROOTS:
        for d, _, files in os.walk(root):
            for f in files:
                p = os.path.join(d, f)
                if f.lower().endswith(VIDEO_EXT) and any(fnmatch.fnmatch(p.lower(), x) for x in pats):
                    hits.append(p)
    return sorted(hits)


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def tags(s):
    t = {k.lower(): v for k, v in (s.get("tags") or {}).items()}
    frames = next((v for k, v in t.items() if k.startswith("number_of_frames")), "")
    return t.get("language", "?"), t.get("title", ""), frames


def flags(s):
    d = s.get("disposition") or {}
    return ",".join(k for k in ("default", "forced", "hearing_impaired", "visual_impaired",
                                "comment", "dub", "original") if d.get(k)) or "-"


def ms(t):
    h, m, rest = t.strip().split(":")
    return int((int(h) * 3600 + int(m) * 60 + float(rest)) * 1000)


def clock(m):
    s = m // 1000
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}"


def parse_ass(path):
    """[(kind, style, start_ms, end_ms, raw_text)] from an .ass file."""
    rows, fmt, section = [], None, ""
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.rstrip("\n")
            if line.startswith("["):
                section = line.strip().lower()
                continue
            if section != "[events]":
                continue
            if line.startswith("Format:"):
                fmt = [x.strip().lower() for x in line[7:].split(",")]
                continue
            kind, _, rest = line.partition(":")
            if kind not in ("Dialogue", "Comment") or not fmt:
                continue
            parts = rest.lstrip().split(",", len(fmt) - 1)
            if len(parts) != len(fmt):
                continue
            r = dict(zip(fmt, parts))
            try:
                rows.append((kind, r.get("style", "?"), ms(r["start"]), ms(r["end"]), r.get("text", "")))
            except (KeyError, ValueError):
                pass
    return rows


def plain(raw):
    return re.sub(r"\s+", " ", TAG.sub("", raw).replace("\\N", " ").replace("\\n", " ").replace("\\h", " ")).strip()


def lang_sniff(texts):
    joined = " ".join(texts)
    letters = [c for c in joined if c.isalpha()]
    if not letters:
        return "no letters"
    cjk = sum(1 for c in letters if "\u3040" <= c <= "\u30ff" or "\u4e00" <= c <= "\u9fff") / len(letters)
    words = re.findall(r"[a-z']+", joined.lower())
    stop = sum(1 for w in words if w in STOP) / len(words) if words else 0
    return f"cjk {cjk:.0%}, english stopwords {stop:.0%}"


def report_text(path):
    rows = parse_ass(path)
    dlg = [r for r in rows if r[0] == "Dialogue"]
    print(f"      events {len(dlg)}, comments {len(rows) - len(dlg)}", end="")
    if not dlg:
        print()
        return
    print(f", {clock(min(r[2] for r in dlg))}–{clock(max(r[3] for r in dlg))}")
    texts = [plain(r[4]) for r in dlg]
    hi = sum(1 for t in texts if re.search(r"\[[^\]]+\]|\([A-Z ]{3,}\)|♪", t))
    print(f"      language guess: {lang_sniff(texts)}; [cues]/♪ lines {hi}")
    by_style = collections.defaultdict(list)
    for r in dlg:
        by_style[r[1]].append(r)
    for style, rs in sorted(by_style.items(), key=lambda kv: -len(kv[1])):
        pos = sum(1 for r in rs if re.search(r"\\(pos|move)\(", r[4]))
        kara = sum(1 for r in rs if re.search(r"\\[kK][fo]?\d", r[4]))
        print(f"      style {style!r}: {len(rs)} events, \\pos/\\move {pos}, karaoke {kara}, "
              f"{clock(rs[0][2])}–{clock(rs[-1][3])}")
        n = 5 if style == max(by_style, key=lambda k: len(by_style[k])) else 2
        step = max(1, len(rs) // (n + 1))
        picks = rs if len(rs) <= n else rs[step::step][:n]
        for r in picks:
            t = plain(r[4])
            if t:
                print(f"        {clock(r[2])}  {t[:90]}")


def survey(src):
    print(f"\n=== {src}")
    info = probe(src)
    streams = info["streams"]
    print(f"  duration {clock(int(float(info['format'].get('duration', 0)) * 1000))}")
    for s in streams:
        if s["codec_type"] == "audio":
            lang, title, _ = tags(s)
            print(f"  audio #{s['index']}: {lang} {s.get('codec_name')} {s.get('channels')}ch "
                  f"title={title!r} flags={flags(s)}")
    subs = [s for s in streams if s["codec_type"] == "subtitle"]
    stem = os.path.splitext(src)[0]
    folder = os.path.dirname(src)
    side = sorted(f for f in os.listdir(folder)
                  if os.path.join(folder, f).startswith(stem) and f.lower().endswith(SIDE_EXT))
    print(f"  sidecar subtitle files: {', '.join(side) or 'none'}")
    if not subs:
        print("  no embedded subtitle tracks")
        return
    with tempfile.TemporaryDirectory() as work:
        cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", src]
        outs = {}
        for s in subs:
            c = s.get("codec_name")
            if c in TEXT:
                outs[s["index"]] = os.path.join(work, f"{s['index']}.ass")
                cmd += ["-map", f"0:{s['index']}", "-c:s", "copy" if c in ("ass", "ssa") else "ass",
                        outs[s["index"]]]
            elif c == "hdmv_pgs_subtitle":
                outs[s["index"]] = os.path.join(work, f"{s['index']}.sup")
                cmd += ["-map", f"0:{s['index']}", "-c:s", "copy", outs[s["index"]]]
        if outs:
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode:
                print(f"  ffmpeg failed: {r.stderr.strip()[-300:]}")
        for s in subs:
            lang, title, frames = tags(s)
            c = s.get("codec_name")
            print(f"  subtitle #{s['index']}: {lang} {c} title={title!r} flags={flags(s)}"
                  + (f" frames-tag={frames}" if frames else ""))
            out = outs.get(s["index"])
            if not out or not os.path.exists(out):
                continue
            if c == "hdmv_pgs_subtitle":
                p = subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-show_entries",
                                    "stream=nb_read_packets", "-of", "csv=p=0", out],
                                   capture_output=True, text=True).stdout.strip()
                print(f"      PGS packets {p} (roughly 2 per subtitle shown)")
            else:
                report_text(out)
    for f in side:
        if f.lower().endswith((".srt", ".ass", ".ssa", ".vtt")):
            print(f"  sidecar {f}:")
            with tempfile.TemporaryDirectory() as work:
                out = os.path.join(work, "side.ass")
                subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", os.path.join(folder, f), out],
                               capture_output=True)
                if os.path.exists(out):
                    report_text(out)


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    for pat in sys.argv[1:]:
        hits = find([pat])
        if not hits:
            print(f"\n=== no file matches {pat!r}")
        for src in hits:
            try:
                survey(src)
            except Exception as e:
                print(f"  error: {e}")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
