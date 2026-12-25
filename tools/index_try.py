"""Try tool for the dialogue index: a dry run of the real ingest code
(indexer.ingest_item, ingest.choose, indexer.write_index) on the files named,
into a scratch folder. Never touches /config: the run refuses a scratch
folder under /config, and the command below doesn't mount it.

Per file it prints every subtitle track (tag, detected language, events,
kept, dropped by reason, role, script, why), the tracks picked for search
and for Dialogue mode, near-duplicate scores, sample kept and dropped
lines, read time and MB/s. A summary table and the measured MB/s come last.

Run in a throwaway container from the app image, media read-only, a
scratch folder mounted at /scratch:

    mkdir -p ~/index-try
    docker run --rm --user "$(id -u):$(id -g)" --entrypoint python3 \\
      -v /path/to/media:/data/media:ro \\
      -e MEDIA_ROOTS=/data/media \\
      -v ~/index-try:/scratch \\
      media-clips:local tools/index_try.py \\
      '*some movie*' '*some show*s01e03*' \\
      > ~/index-try/report.txt

Files: one glob per argument, matched case-insensitively against the full
path (as tools/subs_survey.py), read straight from disk: tracks from
ffprobe, sidecar .srt/.ass/.vtt files beside the video as external tracks
(language, forced and hi/sdh from the file name, as Plex reads them; a
Bazarr download is one of these). The default-flag track stands in for
Plex's selected one. Or `rk:<rating key>` to go through Plex exactly as
the background worker will (clipper.inspect_library; needs the app's env,
add `--env-file` with the app's .env).

Options:
  --want eng         the subtitle language to index (default eng)
  --fresh            re-read files even when their raw tracks are stored
  --samples N        kept lines shown per indexed track (default 6)
  --drops N          dropped lines shown per reason and track (default 3, 0 = all)
  --search "text"    after the files, search the scratch index (repeatable)

Raw tracks are kept in /scratch/raw like the app keeps them, so a second
run (after a rule change) re-cleans in seconds; the read time shown is
then the stored one. Progress goes to stderr, the report to stdout.
"""
import argparse
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOTS = [r for r in os.environ.get("MEDIA_ROOTS", "/data/media").split(":") if r]
VIDEO_EXT = (".mkv", ".mp4", ".m4v", ".avi")
SIDE_EXT = {".srt": "srt", ".ass": "ass", ".ssa": "ssa", ".vtt": "vtt"}
PLEX_CODEC = {"subrip": "srt", "hdmv_pgs_subtitle": "pgs", "webvtt": "vtt",
              "dvd_subtitle": "vobsub", "dvdsub": "vobsub"}
SIDE_FLAGS = {"forced", "hi", "sdh", "cc", "default"}

SIDECARS = {}      # external stream id -> path on disk
EXTRA = {}         # stream id -> {"file": name, "frames": n} for the report


def scratch_env(scratch):
    """Point every database and cache at the scratch folder, before the app
    modules are imported (they read these at import)."""
    real = os.path.realpath(scratch)
    if real == "/config" or real.startswith("/config/"):
        sys.exit(f"refusing to use {real}: the try tool never writes under /config")
    os.makedirs(os.path.join(real, "raw"), exist_ok=True)
    if not os.access(real, os.W_OK):
        sys.exit(f"{real} isn't writable (mount a folder at /scratch, run with --user)")
    os.environ["DIALOGUE_RAW_DIR"] = os.path.join(real, "raw")
    os.environ["INDEX_DB"] = os.path.join(real, "try-index.db")
    os.environ["SETTINGS_DB"] = os.path.join(real, "settings.db")
    return real


# ---------- files from disk ----------

def find(pattern, roots=ROOTS):
    pat = pattern.lower()
    hits = []
    for root in roots:
        for d, _, files in os.walk(root):
            for f in files:
                p = os.path.join(d, f)
                if f.lower().endswith(VIDEO_EXT) and fnmatch.fnmatch(p.lower(), pat):
                    hits.append(p)
    return sorted(hits)


def _tags(s):
    return {k.lower(): v for k, v in (s.get("tags") or {}).items()}


def sidecars(src):
    """[(path, codec, lang, forced, flags)] for subtitle files beside src."""
    folder, stem = os.path.dirname(src), os.path.splitext(os.path.basename(src))[0]
    out = []
    for f in sorted(os.listdir(folder)):
        base, ext = os.path.splitext(f)
        if ext.lower() not in SIDE_EXT or not (base == stem or base.startswith(stem + ".")):
            continue
        tokens = [t.lower() for t in base[len(stem):].split(".") if t]
        flags = [t for t in tokens if t in SIDE_FLAGS]
        lang = next((t for t in tokens if t not in SIDE_FLAGS and re.fullmatch(r"[a-z]{2,3}(-[a-z]+)?", t)), "")
        out.append((os.path.join(folder, f), SIDE_EXT[ext.lower()], lang.split("-")[0],
                    "forced" in flags, [t for t in flags if t != "forced"]))
    return out


def disk_item(src, n):
    """A clipper.Item-shaped object from ffprobe and sidecar files, with
    Plex-style streams, so indexer.ingest_item runs unchanged."""
    from types import SimpleNamespace
    info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                                      "-of", "json", src], capture_output=True, text=True, check=True).stdout)
    streams, sd = [], {"subtitles": ""}
    for s in info["streams"]:
        t, d = _tags(s), s.get("disposition") or {}
        kind = s["codec_type"]
        if kind == "video":
            streams.append({"type": "1", "id": str(s["index"])})
        elif kind == "audio":
            streams.append({"type": "2", "id": str(s["index"]), "audio_language_code": t.get("language"),
                            "selected": "1" if d.get("default") else "0"})
            if d.get("default") or "audio_language_code" not in sd:
                sd["audio_language_code"] = t.get("language")
        elif kind == "subtitle":
            codec = (s.get("codec_name") or "").lower()
            sid = str(s["index"])
            streams.append({"type": "3", "id": sid, "subtitle_language_code": t.get("language"),
                            "subtitle_codec": PLEX_CODEC.get(codec, codec), "title": t.get("title") or "",
                            "subtitle_forced": "1" if d.get("forced") else "0",
                            "selected": "1" if d.get("default") else "0"})
            frames = next((v for k, v in t.items() if k.startswith("number_of_frames")), "")
            if frames:
                EXTRA[sid] = {"frames": frames}
    for path, codec, lang, forced, flags in sidecars(src):
        sid = "x" + hashlib.sha1(path.encode()).hexdigest()[:6]     # stable, so stored raw tracks are reused
        SIDECARS[sid] = path
        EXTRA[sid] = {"file": os.path.basename(path)}
        streams.append({"type": "3", "id": sid, "subtitle_location": "external",
                        "subtitle_language_code": lang, "subtitle_codec": codec, "title": " ".join(flags),
                        "subtitle_forced": "1" if forced else "0", "selected": "0"})
    name = os.path.basename(src)
    ep = re.search(r"s(\d+)e(\d+)", name, re.I)
    md = {"title": os.path.splitext(name)[0], "section_id": None}
    if ep:
        md.update(parent_media_index=int(ep.group(1)), media_index=int(ep.group(2)))
    return SimpleNamespace(src=src, part={"streams": streams}, sd=sd, md=md,
                           kind="episode" if ep else "movie", rating_key=f"try:{n}",
                           duration=int(float(info["format"].get("duration", 0))))


# ---------- report ----------

def clock(ms):
    s = int(ms) // 1000
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}"


def short(text, n=88):
    t = text.replace("\n", " / ")
    return t if len(t) <= n else t[:n - 1] + "…"


def spread(lines, n):
    if len(lines) <= n:
        return lines
    step = len(lines) / n
    return [lines[int(step * i + step / 2)] for i in range(n)]


def flags(t):
    f = [k for k in ("forced", "selected", "external") if t.get(k)]
    return ",".join(f)


def report(item, res, args, X, I, c):
    tracks = {t.id: t for t in res.tracks}
    want = res.want
    audio = ", ".join(f"{a or '?'}" for a in X.audio_langs(item)) or "none"
    size = os.path.getsize(item.src)
    print(f"  {clock(item.duration * 1000)} · {size / 1e9:.2f} GB · audio: {audio}"
          f" · heard: {item.sd.get('audio_language_code') or '?'}")

    # read time
    if res.read_seconds is not None:
        mbs = res.bytes / 1e6 / res.read_seconds if res.read_seconds else 0
        print(f"  read: {res.read_seconds:.1f} s, {mbs:.0f} MB/s (one pass, every candidate track)"
              f" · rules {max(0, res.took - res.read_seconds):.2f} s")
    elif not res.tracks:
        print("  read: nothing to read (no text tracks in the wanted or audio languages)")
    elif not args._stored:
        print(f"  read: external tracks only (fetched, the video file isn't read) · rules {res.took:.2f} s")
    else:
        rec = X.load_raw(res.key) or {}
        rs, nb = rec.get("read_seconds"), rec.get("bytes")
        was = f"; read earlier in {rs:.1f} s, {nb / 1e6 / rs:.0f} MB/s" if rs and nb else ""
        print(f"  read: stored raw tracks, rules {res.took:.2f} s{was}")

    # every track
    print(f"  tracks ({len(c.subtitle_tracks(item))}):")
    for t in c.subtitle_tracks(item):
        tid = str(t["id"])
        ex = EXTRA.get(tid, {})
        head = (f"    #{tid:<5} tag {t['lang'] or '-':<4} {t['codec']:<8}"
                + (f" {t['title']!r}" if t["title"] else "")
                + (f" file={ex['file']!r}" if ex.get("file") else "")
                + (f" [{flags(t)}]" if flags(t) else ""))
        tr = tracks.get(tid)
        if not tr:
            if t["codec"] in c.IMAGE_SUBS:
                why = "image subtitles, not read" + (f" (frames tag {ex['frames']}, ~{int(ex['frames']) // 2} shown)"
                                                     if ex.get("frames", "").isdigit() else "")
            elif not X.readable(t):
                why = f"not read: {t['codec']} isn't readable"
            else:
                why = f"not read: tagged {t['lang'] or '?'}, not {want} or an audio language"
            print(f"{head}\n           {why}")
            continue
        lang = tr.lang + (" (from tag)" if tr.lang_from == "tag" else "")
        if tr.lang_from == "text" and tr.tag_lang and tr.tag_lang not in ("und",) and tr.lang != tr.tag_lang:
            lang += f" ≠ tag {tr.tag_lang}"
        drops = ", ".join(f"{k} {v}" for k, v in sorted(tr.dropped.items(), key=lambda kv: -kv[1])) or "nothing"
        verdict = "INDEXED" if tr in res.index else tr.note or tr.role
        extra = f" · {tr.script}" if tr.script else ""
        hi = " · SDH" if tr.hi else ""
        print(f"{head}\n           text {lang} · {tr.events} events → {len(tr.lines)} kept · dropped {drops}"
              f" · {tr.role}{extra}{hi} · {verdict}")

    # the pick
    if res.index:
        picks = "; ".join(f"#{t.id} ({t.script}, {len(t.lines)} lines)" for t in res.index)
        print(f"  search indexes: {picks}")
    else:
        print("  search indexes: nothing (state no_text)")
    d = res.dialogue
    print("  Dialogue mode lists: " + (f"#{d.id} ({d.lang}, {len(d.lines)} lines)" if d else "nothing"))
    full = [t for t in res.tracks if t.role == "full" and t.lang == want]
    if len(full) > 1:
        pairs = []
        for i, a in enumerate(full):
            for b in full[i + 1:]:
                pairs.append(f"#{a.id}↔#{b.id} {I.similarity(a, b):.2f}")
        print(f"  near-duplicates (3-word runs, ≥{I.DUP_SIMILARITY} = same script): {', '.join(pairs)}")

    # samples
    show = list(res.index)
    show += [t for t in res.tracks if t not in show and t.lines and t.lang in (want, "und")
             and t.role != "full"]
    for t in show:
        n = args.samples if t in res.index else 3
        label = "kept" if t in res.index else f"left on #{t.id} ({t.role})"
        print(f"  #{t.id} {label}:")
        for a, _b, txt in spread(t.lines, n):
            print(f"      {clock(a)}  {short(txt)}")
    for t in res.tracks:
        if t.lang not in (want, "und") or not t.dropped:
            continue
        samples = I.drop_samples(res.raw.get(t.id, ""), per_reason=args.drops or 10 ** 6)
        if not samples:
            continue
        print(f"  #{t.id} dropped:")
        for why, evs in sorted(samples.items()):
            for a, style, txt in evs:
                print(f"      {why:<8} {clock(a)}  [{style}] {short(txt, 70)}")
        if t.dropped.get("duplicate"):
            print(f"      duplicate: {t.dropped['duplicate']} stacked copies (counted only)")
    for e in res.errors:
        print(f"  error: {e}")


def progress(name):
    last = [0.0]

    def cb(p):
        now = time.time()
        if now - last[0] >= 2:
            last[0] = now
            print(f"\r  reading {name[:50]} {p:.0%}   ", end="", file=sys.stderr, flush=True)
    return cb


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="+", help="globs, or rk:<rating key>")
    ap.add_argument("--want", default="eng")
    ap.add_argument("--fresh", action="store_true")
    ap.add_argument("--samples", type=int, default=6)
    ap.add_argument("--drops", type=int, default=3, help="dropped lines shown per reason (0 = all)")
    ap.add_argument("--search", action="append", default=[])
    ap.add_argument("--scratch", default="/scratch")
    ap.add_argument("--root", action="append", help="media folder to search (repeatable; default MEDIA_ROOTS)")
    args = ap.parse_args()
    scratch = scratch_env(args.scratch)

    sys.path.insert(0, APP)
    import clipper as c
    import index_db as IX
    import indexer as X
    import ingest as I
    import search as SR

    plex_fetch = c.fetch_plex_stream

    def fetch(stream_id, dest):          # sidecars read from disk; Plex IDs from Plex
        if str(stream_id) in SIDECARS:
            shutil.copyfile(SIDECARS[str(stream_id)], dest)
            return os.path.getsize(dest)
        return plex_fetch(stream_id, dest)
    c.fetch_plex_stream = fetch

    con = IX.open_index()
    print(f"index_try · rules v{I.INGEST_VERSION} · want {args.want} · scratch {scratch}"
          f" · {time.strftime('%Y-%m-%d %H:%M')}")
    rows, n = [], 0
    for arg in args.files:
        if arg.startswith("rk:"):
            todo = [("rk", arg[3:])]
        else:
            hits = find(arg, args.root or ROOTS)
            if not hits:
                print(f"\n=== no file matches {arg!r}")
            todo = [("path", h) for h in hits]
        for how, what in todo:
            n += 1
            try:
                item = c.inspect_library(what) if how == "rk" else disk_item(what, n)
                print(f"\n=== {item.src}" + (f"  (Plex {what})" if how == "rk" else ""))
                if args.fresh:
                    key, _ = X.file_key(item.src)
                    try:
                        os.remove(X._raw_path(key))
                    except FileNotFoundError:
                        pass
                key, _ = X.file_key(item.src)
                args._stored = X.load_raw(key) is not None
                res = X.ingest_item(item, args.want, on_progress=progress(os.path.basename(item.src)))
                print("\r" + " " * 70 + "\r", end="", file=sys.stderr)
                nlines = X.write_index(con, item, res)
                report(item, res, args, X, I, c)
                rec = X.load_raw(res.key) or {}
                rows.append((os.path.basename(item.src), res, nlines,
                             res.read_seconds if res.read_seconds is not None else rec.get("read_seconds"),
                             res.bytes if res.bytes is not None else rec.get("bytes"),
                             res.read_seconds is None))
            except Exception as e:
                print(f"\n=== {what}\n  error: {type(e).__name__}: {e}")
            sys.stdout.flush()

    if rows:
        print("\n=== summary")
        print(f"  {'file':<52} {'indexed':<16} {'lines':>6} {'read s':>7} {'MB/s':>6}")
        tot_s = tot_b = 0
        for name, res, nlines, rs, nb, stored in rows:
            idx = ",".join(f"#{t.id}{'(dub)' if t.script == 'dub' else ''}" for t in res.index) or "no_text"
            mbs = f"{nb / 1e6 / rs:.0f}" if rs and nb else "-"
            print(f"  {short(name, 52):<52} {short(idx, 16):<16} {nlines:>6} "
                  f"{(f'{rs:.1f}' if rs else '-'):>7}{'*' if stored else ' '}{mbs:>6}")
            if rs and nb:
                tot_s, tot_b = tot_s + rs, tot_b + nb
        if tot_s:
            print(f"  read {tot_b / 1e9:.1f} GB in {tot_s / 60:.1f} min: {tot_b / 1e6 / tot_s:.0f} MB/s overall"
                  " (* = stored raw tracks, read time from the earlier read)")

    for q in args.search:
        hits = SR.find(con, q, lang=I.lang_norm(args.want))
        print(f"\n=== search {q!r}: {len(hits)} lines")
        for h in hits[:10]:
            print(f"  {short(h['title'] or '?', 40):<40} {clock(h['start_ms'])} t{h['tier']}  {short(h['text'], 60)}")
    con.close()


if __name__ == "__main__":
    main()
