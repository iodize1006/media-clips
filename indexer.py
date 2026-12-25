"""indexer.py - reading subtitle tracks into the dialogue index.

    res = ingest_item(item, want="eng")     # read (or reuse stored raw tracks), then apply the rules
    write_index(con, item, res)             # the file's lines into the index
    res.view()                              # what the Clip screen needs (roles, the dialogue track)

The rules live in ingest.py; this file does the I/O around them.

One read per file: every candidate text track comes out of a single ffmpeg
pass (the whole file is read once whatever the number of tracks), plus a
quick download from Plex for external ones. Candidates are the text tracks
tagged with the wanted language, untagged, or tagged with one of the file's
audio languages (dual-audio anime tags subtitles by the audio they go with:
an English translation may be tagged jpn), plus any track asked for by
hand.

Raw tracks are kept, xz-compressed, in RAW_DIR (one file per media file,
keyed by path + modified time), so a rule change (ingest.INGEST_VERSION)
re-cleans from them instead of re-reading the library. They're never swept;
deleting the folder only costs re-reads.
"""
import gzip
import lzma
import hashlib
import json
import logging
import os
import re
import subprocess
import tempfile
import threading
import time
from collections import Counter
from dataclasses import dataclass, field

import clipper as c
import index_db as IX
import ingest as I
import pgs
import vobsub
import search as SR

log = logging.getLogger("uvicorn.error")   # lands in `docker logs` (the app's logger)

RAW_DIR = os.environ.get("DIALOGUE_RAW_DIR", "/config/dialogue-raw")
READ_TIMEOUT = 900          # seconds; a whole-file read of a big remux on a busy pool
# OCR of image subtitles (pgs.py), source 3: only for files with no text
# track in the wanted language, only in the background lane (the worker),
# never while a Clip screen waits. Switched on /admin (Image subtitles;
# worker.Worker.set_ocr sets this, saved in the index's meta table);
# INDEX_OCR (default 1) is only the default before the switch is first used; INDEX_OCR=0 starts with it off.
OCR_ENABLED = os.environ.get("INDEX_OCR", "1") == "1"   # On by default
PGS_CODECS = {"pgs", "hdmv_pgs_subtitle"}
VOBSUB_CODECS = vobsub.CODECS
OCR_CODECS = PGS_CODECS | VOBSUB_CODECS
# The note a no-text row gets when OCR found no image track to read. Its
# "OCR:" keeps the row from being queued for OCR again (worker.ocr_pending).
NO_OCR_TRACK = "OCR: no PGS or VobSub track it can read"


# Tesseract and its model for the language, checked before an OCR read
# (otherwise a non-Docker install without them turns every file needing OCR
# into an error row). Such a file is left as OCR hasn't tried it yet,
# with OCR_MISSING in its note (no "OCR:" in it, so worker.ocr_pending
# reads it again once the check passes). Asked again after OCR_CHECK_SECONDS,
# so an install is picked up without a restart.
OCR_MISSING = "image subtitles not read: Tesseract or its language model isn't installed"
OCR_CHECK_SECONDS = 600
_ocr_ready = {}


def ocr_ready(lang):
    """pgs.available(lang), remembered for OCR_CHECK_SECONDS."""
    now = time.monotonic()
    got = _ocr_ready.get(lang)
    if got is None or now - got[0] > OCR_CHECK_SECONDS:
        got = _ocr_ready[lang] = (now, pgs.available(lang))
        if not got[1]:
            log.warning("index: OCR unavailable: Tesseract (%s) or its %s model is missing;"
                        " files needing OCR wait", pgs.TESSERACT, lang)
    return got[1]


def ocr_version(codec):
    """The OCR version a track was read with (raw tracks' rec["ocr"]): a
    newer one makes the worker read it again."""
    return vobsub.OCR_VERSION if codec in VOBSUB_CODECS else pgs.OCR_VERSION
_mem_raw = {}               # fallback when RAW_DIR can't be written
_raw_lock = threading.Lock()


# ---------- which tracks ----------

def file_key(src):
    """Path + modified time, hashed: an upgraded file is a new key."""
    try:
        mtime = os.stat(src).st_mtime_ns
    except OSError:
        mtime = 0
    return raw_key(src, mtime), mtime


def raw_key(src, mtime_ns):
    return hashlib.sha1(f"{src}\0{mtime_ns}".encode()).hexdigest()


def has_raw(src, mtime_ns):
    """Stored raw tracks exist for this file version (a re-clean needs no read)."""
    key = raw_key(src, mtime_ns)
    return key in _mem_raw or os.path.exists(_raw_path(key))


def audio_langs(item):
    return [I.lang_norm(s.get("audio_language_code")) for s in item.part["streams"]
            if str(s.get("type")) == "2" and s.get("audio_language_code")]


def audio_info(item, titles=None):
    """[{"pos", "lang", "title"}]: every audio track in file order (pos =
    0:a:N, the Clip screen's Audio track index), for naming dub scripts.
    titles: file_titles(), where the media server's listing has none."""
    out, mine = [], (titles or {}).get("audio") or []
    for s in item.part["streams"]:
        if str(s.get("type")) == "2":
            n = len(out)
            out.append({"pos": n, "lang": I.lang_norm(s.get("audio_language_code")),
                        "title": s.get("title") or (mine[n] if n < len(mine) else "")})
    return out


def file_titles(item, key, rec):
    """{"audio": [...], "subs": [...]}: the audio and (internal) subtitle
    tracks' titles from the file's own headers, by 0:a:N and 0:s:N. Tautulli's
    stream listing carries no titles (an audio track titled as a dub would
    never reach the rules), so dub files read them here: one ffprobe of the
    headers, kept with the stored tracks so a re-clean doesn't ask again.
    None when the file can't be probed."""
    if rec and isinstance(rec.get("titles"), dict):
        return rec["titles"]
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type:stream_tags=title",
                              "-of", "json", item.src], capture_output=True, text=True, errors="replace", timeout=30, check=True).stdout
        streams = json.loads(out).get("streams", [])
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        log.warning("index: %s: track titles unreadable: %s", os.path.basename(item.src), e)
        return None
    titles = {k: [(st.get("tags") or {}).get("title") or "" for st in streams if st.get("codec_type") == t]
              for k, t in (("audio", "audio"), ("subs", "subtitle"))}
    if rec is not None:
        with _raw_lock:
            fresh = load_raw(key)
            if fresh is not None:
                fresh["titles"] = titles
                save_raw(key, fresh)
    return titles


def _titled(t, titles):
    """A subtitle track dict with its title from the file when the listing has none."""
    subs = (titles or {}).get("subs") or []
    if t.get("title") or t.get("pos") is None or t["pos"] >= len(subs):
        return t
    return dict(t, title=subs[t["pos"]])


def dub_file(audio, want="eng"):
    """A foreign original with a dub in want: audio in want (not a
    commentary) beside another language, and either the first track isn't
    in want or a want track calls itself a dub (some files put the dub
    first). An English film with a Chinese dub is not one."""
    mine = [a for a in audio if a["lang"] == want and not I._COMMENTARY_TITLE.search(a["title"])]
    other = [a for a in audio if a["lang"] not in (want, "", "und") and not I._COMMENTARY_TITLE.search(a["title"])]
    if not mine or not other:
        return False
    return audio[0]["lang"] != want or any(I._DUBBED_AUDIO.search(a["title"]) for a in mine)


# An image track that may hold the dub's script: titled SDH / CC / dub, or
# untitled; not one titled as full subtitles, signs or forced.
_DUB_HINT = re.compile(r"dub|\bsdh\b|\bcc\b|closed caption", re.I)
_NOT_DUB = re.compile(r"full|subtitle|\bsubs?\b|sign|song|forced|comment|translat|official|retail|dialog", re.I)
DUB_OCR_PENDING = "dub script: image tracks to read"
# A language's dialogue only from sidecar files, beside an image track inside
# the file that OCR can read. The worker reads it once: a downloaded .srt may
# be out of sync with the film, and without this the film's own PGS would
# never be read because text exists. Inside-the-file subtitles are made for
# this release, so they win (ingest.choose).
SIDECAR_OCR_PENDING = "sidecar only: image tracks inside to read"


def dub_candidate(title):
    return bool(_DUB_HINT.search(title or "")) or not _NOT_DUB.search(title or "")


def track_sig(t, ext_n=None):
    """A subtitle track's place in its file's layout (clipper.subtitle_tracks
    dict): position (external ones: their order among the sidecars, ext_n),
    codec, language, title. Episodes of a show ripped the same way share
    it, so a label set on one covers them all."""
    where = f"ext{ext_n or 0}" if t.get("external") else str(t.get("pos"))
    title = " ".join((t.get("title") or "").split())
    return f"{where}|{t.get('codec') or ''}|{I.lang_norm(t.get('lang'))}|{title}"


def _sigs(item):
    """[(track dict, sig)] for every subtitle track of the item."""
    out, n = [], 0
    for t in c.subtitle_tracks(item):
        out.append((t, track_sig(t, n)))
        if t.get("external"):
            n += 1
    return out


def label_scope(item):
    """Where a track label applies: the show (episodes) or the movie."""
    if item.kind == "episode":
        return str(item.md.get("grandparent_rating_key") or "") or str(item.rating_key)
    return str(item.rating_key)


def track_labels(con, item):
    """{track ID: {"script", "name", "audio"}}: labels set by hand for this
    item's tracks (track_labels, by the file's track layout), and where none is set,
    what listening found (track_matches, listen.py; a hand label > a match >
    the rules). A match carries "matched": True and "also" (more audio
    tracks of the same dub); it's no hand label (the Label track form
    doesn't show it, and the dub's name still comes from its audio track's
    title)."""
    if con is None:
        return {}
    import listen as L
    scope = label_scope(item)
    # Keyed by the file's whole track layout: a sig's position means
    # something only among the same tracks. A label without one ('' : set
    # where the layout wasn't known) covers any layout; one set for this
    # layout beats it.
    layout = L.file_layout(con, item.src)
    try:
        rows = {}
        for sig, script, name, apos, lay in con.execute(
                "SELECT sig, script, name, audio_pos, layout FROM track_labels WHERE scope = ? AND layout IN (?, '')"
                " ORDER BY layout = ''", (scope, layout or "")):
            rows.setdefault(sig, {"script": script, "name": name, "audio": apos})
    except Exception:
        rows = {}
    for sig, m in L.matches(con, scope, layout).items():
        if sig not in rows:
            rows[sig] = {"script": m["script"], "name": None, "audio": m["audio"] if m["script"] == "dub" else None,
                         "also": m["also"] if m["script"] == "dub" else [], "matched": True}
    out = {str(t["id"]): rows[sig] for t, sig in _sigs(item) if sig in rows}
    # Each English audio track's own result from listening: "none" says no
    # English script is its words ("No matching dialogue"), unless a hand
    # label gives that audio a dub script.
    audio = L.audio_verdicts(con, scope, layout)
    claimed = {r.get("audio") for r in rows.values() if not r.get("matched") and r.get("script") == "dub"}
    audio = {p: v for p, v in audio.items() if not (v == "none" and p in claimed)}
    if audio:
        out["_audio"] = audio
    return out


def sig_map(item):
    """{track ID: sig} for the item's subtitle tracks."""
    return {str(t["id"]): sig for t, sig in _sigs(item)}


def set_track_label(con, item, stream_id, script, name=None, audio=None):
    """Label one track by hand (script None: take the label off). Returns the
    scope it was set for. audio: for a dub's script, the audio track it goes
    with; for a translation, the audio track whose voices it was written for
    (only its language is used; None: the file's own guess)."""
    hit = next(((t, sig) for t, sig in _sigs(item) if str(t["id"]) == str(stream_id)), None)
    if hit is None:
        raise c.ClipError("no such subtitle track", status=404)
    import listen as L
    scope, sig = label_scope(item), hit[1]
    # Covers the episodes ripped the same way (the file's track layout), or
    # any layout of the show when this file's isn't known.
    layout = L.file_layout(con, item.src) or ""
    if script is None:
        # Off for this file: its layout's label, and a layout-less one that
        # would otherwise still apply.
        con.execute("DELETE FROM track_labels WHERE scope = ? AND sig = ? AND layout IN (?, '')", (scope, sig, layout))
    else:
        if script not in I.LABEL_SCRIPTS:
            raise c.ClipError(f"unknown label {script}", status=400)
        con.execute("INSERT OR REPLACE INTO track_labels (scope, layout, sig, script, name, audio_pos, set_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)", (scope, layout, sig, script, (name or "").strip()[:40] or None,
                                                  audio if script in ("dub", "translation") else None, time.time()))
    con.commit()
    return scope


def readable(t):
    """A text track that can be read: embedded text, or an external one Plex can serve."""
    return t["codec"] in c.TEXT_SUBS and (not t["external"] or t["codec"] in c.SUB_EXT)


def candidates(item, want="eng", extra_ids=()):
    """Subtitle tracks (clipper.subtitle_tracks dicts) worth reading."""
    langs = {I.lang_norm(want), "", "und"} | set(audio_langs(item))
    extra = {str(x) for x in extra_ids if x is not None}
    return [t for t in c.subtitle_tracks(item)
            if readable(t) and (I.lang_norm(t["lang"]) in langs or str(t["id"]) in extra)]


def foreign_ocr(t, want, keep=()):
    """An image track tagged another language whose OCR text isn't `want`:
    image tracks in a language the file has audio in are read in case
    they're mistagged `want`, with `want`'s reader, so a real French track
    comes out French and a Russian one gibberish. Neither is dialogue here:
    left out of what the rules and the Clip screen see (one film has 17 such
    tracks, which would fill the Dialogue track picker, the Russian one
    marked Matches audio). The stored read stays, so it's never read again.
    Untagged tracks, and one labelled by hand or watched with (keep), stay."""
    return (t.codec in OCR_CODECS and t.tag_lang not in ("", "und", I.lang_norm(want))
            and t.lang != I.lang_norm(want) and t.id not in {str(k) for k in keep if k is not None})


def ocr_candidates(item, want="eng"):
    """Image subtitle tracks OCR could read for want: tagged want, untagged,
    or tagged with an audio language (the dual-audio rule), not forced and
    not a commentary track (title). PGS and VobSub inside the file, and
    VobSub sidecars (.idx/.sub beside it; the track gets "idx", its path)."""
    langs = {I.lang_norm(want), "", "und"} | set(audio_langs(item))
    out = []
    idx = None
    for t in c.subtitle_tracks(item):
        if (t["codec"] not in OCR_CODECS or t["forced"] or I._FORCED_TITLE.search(t["title"] or "")
                or I._COMMENTARY_TITLE.search(t["title"] or "") or I.lang_norm(t["lang"]) not in langs):
            continue
        if t["pos"] is not None:
            out.append(t)
        elif t["external"] and t["codec"] in VOBSUB_CODECS:
            if idx is None:
                idx = idx_sidecars(item.src)
            path = pick_idx(idx, t["lang"], item.src)
            if path:
                out.append(dict(t, idx=path))
    return out


def idx_sidecars(src):
    """VobSub .idx files beside a media file (with their .sub), by the same naming rule as text sidecars."""
    folder, base = os.path.split(src)
    stem = os.path.splitext(base)[0]
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    out = []
    for n in sorted(names):
        if is_sidecar(n, stem, (".idx",)):
            sub = os.path.splitext(n)[0] + ".sub"
            if sub in names:
                out.append(os.path.join(folder, n))
    return out


def pick_idx(paths, lang, src=None):
    """The .idx for a track in lang: one tagged with it after the media
    file's own name (Name.en.idx), else the only one."""
    want = I.lang_norm(lang)
    stem = os.path.splitext(os.path.basename(src))[0] if src else None
    for p in paths:
        root = os.path.splitext(os.path.basename(p))[0]
        rest = root[len(stem):] if stem and root.startswith(stem) else "." + root.split(".", 1)[-1]
        toks = [t for t in rest.split(".") if t]
        if want and any(I.lang_norm(t) == want for t in toks):
            return p
    return paths[0] if len(paths) == 1 else None


def viewing_track_id(item):
    """The subtitle track this viewing had on, or None (always read)."""
    if str(item.sd.get("subtitles")) != "1":
        return None
    sub = c.default_subtitle(item)
    return str(sub.get("id")) if sub else None


def default_ids(item, want="eng"):
    """Track IDs a plain read of this file covers."""
    return {str(t["id"]) for t in candidates(item, want, [viewing_track_id(item)])}


# ---------- sidecars ----------

SIDECAR_EXTS = (".srt", ".ass", ".ssa", ".vtt")
# What may sit between the media file's name and the extension: language
# codes (en, eng, pt-BR) and Plex/Bazarr flags, up to three. Anything else
# ("Show.S01E01.Proper.en.srt" beside "Show.S01E01.mkv") is another file's.
_SIDECAR_TOKEN = re.compile(r"[a-z]{2,3}(?:[-_][a-z0-9]{2,4})?|hi|sdh|cc|forced|foreign|default|sub|subs|\d{1,2}", re.I)
PENDING_TRIES = 3            # passes a new sidecar waits for Plex to list it before the fingerprint settles


def is_sidecar(name, stem, exts=SIDECAR_EXTS):
    """name is a text subtitle file (or another of exts) belonging to the media file named stem (no extension)."""
    root, ext = os.path.splitext(name)
    if ext.lower() not in exts or not root.startswith(stem):
        return False
    rest = root[len(stem):]
    if rest == "":
        return True
    if not rest.startswith("."):
        return False
    toks = rest[1:].split(".")
    return len(toks) <= 3 and all(_SIDECAR_TOKEN.fullmatch(t) for t in toks)


def sidecar_print(src, listing=None):
    """A fingerprint of the text subtitle files beside a media file (Bazarr's
    `Name.en.srt`, `Name.en.hi.srt`): names, sizes and mtimes, hashed. "" when
    there are none. listing: the folder's names, when the caller already has
    them (worker.plan lists each folder once)."""
    folder, base = os.path.split(src)
    stem = os.path.splitext(base)[0]
    try:
        names = listing if listing is not None else os.listdir(folder)
    except OSError:
        return ""
    parts = []
    for n in sorted(names):
        if is_sidecar(n, stem):
            try:
                st = os.stat(os.path.join(folder, n))
            except OSError:
                continue
            parts.append(f"{n}\0{st.st_size}\0{st.st_mtime_ns}")
    return hashlib.sha1("\n".join(parts).encode()).hexdigest()[:16] if parts else ""


def sidecar_record(item, prev=None):
    """The fingerprint write_index stores. When there are more .srt/.ass
    files beside the media than Plex lists external tracks, Plex hasn't
    scanned the new one yet (Bazarr usually asks it to): stored as
    `pending<N>:<fp>`, so the next pass looks again, at most PENDING_TRIES
    times for the same files; then it settles (Plex ignores that file)."""
    fp = sidecar_print(item.src)
    if not fp:
        return fp
    folder, base = os.path.split(item.src)
    stem = os.path.splitext(base)[0]
    try:
        on_disk = sum(1 for n in os.listdir(folder) if is_sidecar(n, stem)
                      and n.lower().endswith((".srt", ".ass")))
    except OSError:
        return fp
    in_plex = sum(1 for t in c.subtitle_tracks(item) if t["external"])
    if on_disk <= in_plex:
        return fp
    n = 1
    m = re.match(r"pending(\d+):(.*)$", prev or "")
    if m and m.group(2) == fp:
        n = int(m.group(1)) + 1
    return fp if n > PENDING_TRIES else f"pending{n}:{fp}"


def sidecar_settled(stored, now):
    """plan(): the stored fingerprint matches what's on disk now (a pending one doesn't)."""
    return stored == now


def _mtime(src):
    """The file's mtime now; -1 when it can't be read (then only rows with
    no mtime apply)."""
    try:
        return os.stat(src).st_mtime_ns
    except OSError:
        return -1


def skipped_ids(con, src):
    """Track IDs /admin said never to use for this file (Report wrong dialogue → Skip track)."""
    if con is None:
        return set()
    try:
        return {r[0] for r in con.execute("SELECT stream_id FROM track_skips WHERE path = ?"
                                          " AND (mtime_ns IS NULL OR mtime_ns = ?)", (src, _mtime(src)))}
    except Exception:
        return set()


def role_marks(con, src):
    """{stream ID: "dialogue" | "commentary"}: tracks /admin marked for this
    file (a commentary report), which the rules follow (ingest.choose)."""
    if con is None:
        return {}
    try:
        return {r[0]: r[1] for r in con.execute("SELECT stream_id, role FROM track_roles WHERE path = ?"
                                                " AND (mtime_ns IS NULL OR mtime_ns = ?)", (src, _mtime(src)))}
    except Exception:
        return {}


# ---------- stored raw tracks ----------

# xz: half gzip's size on a whole library's tracks (2.9 GB -> ~1.4 GB),
# ~2 ms more a read and ~50 ms more a write. A gzip copy (.json.gz) still
# reads; the next write for that file replaces it with xz (a fresh index
# rewrites them all).
def _raw_path(key):
    return os.path.join(RAW_DIR, key[:2], f"{key}.json.xz")


def _old_raw_path(key):
    return os.path.join(RAW_DIR, key[:2], f"{key}.json.gz")


def load_raw(key):
    """{"src", "mtime_ns", "read_at", "read_seconds", "bytes", "tracks": {id: ass}} or None."""
    if key in _mem_raw:
        return _mem_raw[key]
    for path, opener in ((_raw_path(key), lzma.open), (_old_raw_path(key), gzip.open)):
        try:
            with opener(path, "rt", encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            continue
        except (OSError, ValueError, EOFError, lzma.LZMAError) as e:
            log.warning("dialogue raw: unreadable %s (%s); reading the file again", path, e)
            return None
    return None


def save_raw(key, rec):
    path = _raw_path(key)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{threading.get_ident()}.tmp"
        with lzma.open(tmp, "wt", encoding="utf-8", preset=6) as f:
            json.dump(rec, f, separators=(",", ":"))
        os.replace(tmp, path)
        try:
            os.remove(_old_raw_path(key))     # its gzip copy, if any
        except FileNotFoundError:
            pass
        _mem_raw.pop(key, None)
    except OSError as e:
        log.warning("dialogue raw: couldn't write %s (%s); keeping it in memory", path, e)
        if len(_mem_raw) > 50:
            _mem_raw.clear()
        _mem_raw[key] = rec


def forget_raw(src):
    """Drop a file's stored raw tracks (Report wrong dialogue → Read again), so the next read starts fresh."""
    key, _ = file_key(src)
    with _raw_lock:
        _mem_raw.pop(key, None)
        gone = False
        for path in (_raw_path(key), _old_raw_path(key)):
            try:
                os.remove(path)
                gone = True
            except FileNotFoundError:
                pass
        return gone


# ---------- reading ----------

def extract(item, tracks, on_progress=None):
    """{track id: ASS text} for the given tracks, plus (read_seconds, bytes)
    of the whole-file read (None, None when only external tracks were read).
    Embedded tracks: one ffmpeg pass, converted to ASS (ASS/SSA copied as
    is) so styles and positioning reach the rules. The video is stream-copied
    to the null muxer so out_time follows the read position (progress)."""
    out, read_s, nbytes = {}, None, None
    embedded = [t for t in tracks if not t["external"]]
    with tempfile.TemporaryDirectory(prefix="dlg-") as work:
        for t in tracks:
            if t["external"]:
                ext = os.path.join(work, f"ext-{t['id']}{c.SUB_EXT[t['codec']]}")
                c.fetch_plex_stream(t["id"], ext, lang=t.get("lang"))
                dst = os.path.join(work, f"{t['id']}.ass")
                r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                                    "-i", ext, "-c:s", "ass", dst], capture_output=True, text=True, errors="replace")
                if r.returncode == 0:
                    out[str(t["id"])] = _read_text(dst)
                else:
                    log.warning("dialogue: external track %s unreadable: %s", t["id"], r.stderr.strip()[-200:])
        if embedded:
            cmd = ["nice", "-n", "10", "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
                   "-nostats", "-stats_period", "0.5", "-progress", "pipe:1", "-y", "-i", item.src]
            dsts = {}
            for t in embedded:
                dst = dsts[str(t["id"])] = os.path.join(work, f"{t['id']}.ass")
                cmd += ["-map", f"0:s:{t['pos']}", "-c:s", "copy" if t["codec"] in ("ass", "ssa") else "ass",
                        "-f", "ass", dst]
            cmd += ["-map", "0:V:0", "-c", "copy", "-f", "null", "-"]
            t0 = time.time()
            rc, err = _run(cmd, item.duration, on_progress)
            if rc != 0:
                raise c.ClipError(f"couldn't read the subtitle tracks: {err or f'ffmpeg exited {rc}'}",
                                  status=500)
            read_s = round(time.time() - t0, 1)
            try:
                nbytes = os.path.getsize(item.src)
            except OSError:
                pass
            for tid, dst in dsts.items():
                if os.path.exists(dst):
                    out[tid] = _read_text(dst)
    return out, read_s, nbytes


def _read_text(path):
    # No control characters: a NUL from a Matroska track's header makes the
    # stored copy unreadable to ffmpeg at burn-in (clipper.clean_ass_text).
    with open(path, encoding="utf-8", errors="replace") as f:
        return c.clean_ass_text(f.read())


def _run(cmd, duration, on_progress):
    """Run ffmpeg with -progress on stdout; (returncode, stderr tail)."""
    with tempfile.TemporaryFile("w+", errors="replace") as err, \
            subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, text=True, errors="replace") as proc:
        timed_out = threading.Event()
        killer = threading.Timer(READ_TIMEOUT, lambda: (timed_out.set(), proc.kill()))
        killer.start()
        try:
            total = max(1, duration or 1)
            for line in proc.stdout:
                k, _, v = line.strip().partition("=")
                if k == "out_time_us" and v.isdigit() and on_progress:
                    on_progress(min(0.99, int(v) / 1e6 / total))
            rc = proc.wait()
        finally:
            killer.cancel()
        if timed_out.is_set():
            raise c.ClipError("reading the subtitle tracks took too long", status=504)
        err.seek(0)
        return rc, err.read().strip()[-300:]


# ---------- one file ----------

@dataclass
class Result:
    key: str
    mtime_ns: int
    want: str
    tracks: list                     # ingest.Track for every candidate read
    index: list                      # the tracks to index
    dialogue: object                 # the track Dialogue mode lists (or None)
    raw: dict                        # id -> ASS text
    read_seconds: float = None       # None: everything came from stored raw tracks
    bytes: int = None
    took: float = 0.0
    errors: list = field(default_factory=list)
    ocr_note: str = None             # set when OCR was on and gave nothing (written to files.note)
    ocr_seconds: float = None        # OCR read + Tesseract for this file; None: no OCR this time
    dub_note: str = None             # DUB_OCR_PENDING / SIDECAR_OCR_PENDING: image tracks to read (files.note)
    audio_text: dict = None          # {audio pos: "pair" | "none"}: listening's result per English audio track
    versions: dict = None            # file_versions(): the voices tracks and their texts, for search's pills

    def track(self, tid):
        return next((t for t in self.tracks if t.id == str(tid)), None)

    def lines_for(self, tid):
        """Dialogue mode's lines for one track: cleaned, or everything when
        the rules leave nothing (a signs track picked by hand)."""
        ass = self.raw.get(str(tid))
        if ass is None:
            return None
        return I.display_lines(ass) or I.display_lines(ass, styles=False)

    def view(self):
        """For the Clip screen: which track Dialogue mode lists, and what the
        rules made of each track read."""
        d = self.dialogue
        return {"dialogue": d.id if d else None, "lang": d.lang if d else self.want,
                "tracks": {t.id: {"role": t.role, "lang": t.lang, "script": t.script, "name": t.name or None,
                                  "audio": t.audio, "audio_also": t.audio_also or None, "matched": t.matched,
                                  "labelled": t.labelled, "label": t.label or None,
                                  "label_audio": t.label_audio, "voices": t.voices or None, "same_as": t.same_as or None, "out_of_sync": t.out_of_sync or None, "hi": t.hi,
                                  "kept": len(t.lines), "note": t.note} for t in self.tracks},
                "audio_text": {str(p): v for p, v in (self.audio_text or {}).items()}}


def ingest_item(item, want="eng", extra_ids=(), on_progress=None, read=True, ocr=False,
                refresh_external=False, skip=(), roles=None, tlabels=None, on_phase=None):
    """Read (or reuse) a file's candidate tracks and apply the rules.
    read=False: only stored raw tracks are used; None if any are missing.
    ocr=True (the background worker, with OCR_ENABLED): when no text track
    gives the wanted language a dialogue track, its PGS tracks are read by
    OCR and stored with the raw tracks (rec["ocr"]), so a re-clean or a
    Clip screen reuses them without OCR. Stored OCR tracks are always used.
    refresh_external: stored external tracks are fetched again (a sidecar
    was replaced; its Plex stream ID may not have changed). skip: track IDs
    never to use (track_skips), unless asked for by hand (extra_ids).
    roles: {track ID: "dialogue" | "commentary"} marked on /admin (track_roles).
    tlabels: track_labels(): labels set by hand. A dub file (dub_file) with
    no dub script also has its likely dub image tracks read by OCR (the
    worker, ocr=True), whatever the text tracks.
    Dialogue mode's track follows the viewing: its own subtitle track when
    it was on and qualifies (in its own language), else the
    wanted language's best track for the audio heard."""
    t0 = time.time()
    want = I.lang_norm(want) or "eng"
    key, mtime = file_key(item.src)
    prefer = viewing_track_id(item)
    skip = {str(s) for s in skip} - {str(x) for x in extra_ids if x is not None}
    cands = [t for t in candidates(item, want, [*extra_ids, prefer]) if str(t["id"]) not in skip]
    with _raw_lock:
        rec = load_raw(key)
        if rec and refresh_external:
            ext = {str(t["id"]) for t in c.subtitle_tracks(item) if t["external"]}
            gone = [tid for tid in rec.get("tracks", {}) if tid in ext]
            if gone:
                for tid in gone:
                    rec["tracks"].pop(tid, None)
                save_raw(key, rec)
    have = (rec or {}).get("tracks", {})
    missing = [t for t in cands if str(t["id"]) not in have]
    read_s = nbytes = None
    if missing:
        if not read:
            return None
        got, read_s, nbytes = extract(item, missing, on_progress)
        with _raw_lock:
            rec = load_raw(key) or {"src": item.src, "mtime_ns": mtime, "tracks": {}}
            rec["tracks"].update(got)
            for t in missing:                  # read but empty: remember, don't read again
                rec["tracks"].setdefault(str(t["id"]), "")
            rec["read_at"] = time.time()
            if read_s is not None:             # an external-only read keeps the file's measured read
                rec.update(read_seconds=read_s, bytes=nbytes)
            save_raw(key, rec)
        have = rec["tracks"]
    # A file with audio in want beside another language (a dub file, maybe):
    # its tracks' own titles, which the rules for dub scripts go by.
    langs = audio_langs(item)
    titles = None
    if want in langs and any(l not in (want, "", "und") for l in langs):
        titles = file_titles(item, key, rec)
        cands = [_titled(t, titles) for t in cands]
    tracks = [I.analyse_track(t, have.get(str(t["id"]), "")) for t in cands]
    viewing_audio = I.lang_norm(item.sd.get("audio_language_code"))
    ainfo = audio_info(item, titles)
    pick = I.choose(tracks, want, audio_langs(item), item.duration, viewing_audio, prefer, roles, ainfo, tlabels)
    pgs_c = [_titled(t, titles) for t in ocr_candidates(item, want) if str(t["id"]) not in skip]
    # Dub scripts: in a dub file whose text gave no dub script, its
    # English (or untagged) image tracks that may be one.
    dub_c = []
    if pick["index"] and dub_file(ainfo, want) and not any(t.script == "dub" for t in pick["index"]):
        dub_c = [t for t in pgs_c if I.lang_norm(t["lang"]) in (want, "", "und") and dub_candidate(t["title"])]
    # Dialogue only from sidecars: the image tracks inside the file in that
    # language, which carry the release's own timing.
    side_c = []
    full_w = [t for t in pick["index"] if t.script != "commentary"]
    if full_w and all(t.external for t in full_w):
        side_c = [t for t in pgs_c if not t.get("external") and I.lang_norm(t["lang"]) in (want, "", "und")]
    ocr_done = (rec or {}).get("ocr", {})
    ocr_s = None
    stored_ocr = [t for t in pgs_c if str(t["id"]) in have]
    # Re-OCR only from the worker, and only when OCR itself improved (pgs.OCR_VERSION).
    todo_ocr = [t for t in pgs_c if str(t["id"]) not in have
                or (ocr and ocr_done.get(str(t["id"]), ocr_version(t["codec"])) < ocr_version(t["codec"]))]
    if pick["index"] and (dub_c or side_c):
        todo_ocr = [t for t in todo_ocr if t in dub_c or t in side_c]   # only those, not the whole set
    ocr_missing = False
    if (not pick["index"] or dub_c or side_c) and ocr and read and todo_ocr:
        ocr_missing = want in pgs.OCR_LANGS and not ocr_ready(want)
    if (not pick["index"] or dub_c or side_c) and ocr and read and todo_ocr and not ocr_missing:
        try:
            got, ocr_s, _ocr_b = ocr_tracks(item, todo_ocr, want, on_progress, on_phase)
        except c.ClipError as e:
            if not pick["index"]:
                raise
            # The dub look is extra: a file already indexed from its text
            # never becomes an error row over it. Stored empty, so it isn't
            # tried again for this file version (the note clears).
            log.warning("index: %s: extra image tracks unreadable: %s", os.path.basename(item.src), e)
            got, ocr_s = {str(t["id"]): "" for t in todo_ocr}, None
        with _raw_lock:
            rec = load_raw(key) or {"src": item.src, "mtime_ns": mtime, "tracks": {}}
            rec["tracks"].update(got)
            vers = {str(t["id"]): ocr_version(t["codec"]) for t in todo_ocr}
            rec.setdefault("ocr", {}).update({tid: vers.get(tid, pgs.OCR_VERSION) for tid in got})
            rec["read_at"] = time.time()
            save_raw(key, rec)
        have = rec["tracks"]
        # Not added to read_seconds: OCR is CPU, and the read model
        # (worker.read_model) fits disk reads only.
        stored_ocr = [t for t in pgs_c if str(t["id"]) in have]
    if stored_ocr:
        read = [I.analyse_track(t, have.get(str(t["id"]), "")) for t in stored_ocr]
        tracks += [t for t in read if not foreign_ocr(t, want, {prefer} | set((tlabels or {}).keys()))]
        pick = I.choose(tracks, want, audio_langs(item), item.duration, viewing_audio, prefer, roles, ainfo, tlabels)
    dub_note = None
    if dub_c and not any(t.script == "dub" for t in pick["index"]) and any(str(t["id"]) not in have for t in dub_c):
        dub_note = DUB_OCR_PENDING          # worker.ocr_pending queues it once OCR is on
    elif side_c and any(str(t["id"]) not in have for t in side_c):
        dub_note = SIDECAR_OCR_PENDING
    ocr_note = None
    if (ocr or OCR_ENABLED) and not pick["index"]:
        # Every no-text row written with OCR on says so, so the worker
        # doesn't queue it for OCR again (worker.ocr_pending), whichever
        # lane wrote it. Only a file whose PGS tracks OCR hasn't tried yet
        # (the interactive lane, OCR on) is left without a note.
        if stored_ocr:
            ocr_note = "OCR: no dialogue in the image subtitles"
        elif not pgs_c:
            ocr_note = NO_OCR_TRACK
        elif ocr_missing:
            ocr_note = OCR_MISSING
    dialogue = pick["dialogue"]
    pt = next((t for t in tracks if t.id == prefer), None) if prefer else None
    if pt and pt.role == "full" and pt.lang != want:
        # Watched with Danish subtitles: Dialogue mode lists Danish (indexing stays `want`).
        dialogue = pt
    audio_text = (tlabels or {}).get("_audio")
    vinfo = ainfo
    if len(ainfo) > 1 and titles is None and not all(a["title"] for a in ainfo) and not (rec or {}).get("titles_failed"):
        # Commentary and described audio go by title: the file's own, for
        # the pills only (the rules above keep what they were given). A
        # probe that failed isn't tried again for this file version.
        got = file_titles(item, key, rec)
        if got is None and rec is not None:
            with _raw_lock:
                fresh = load_raw(key)
                if fresh is not None:
                    fresh["titles_failed"] = True
                    save_raw(key, fresh)
        vinfo = audio_info(item, got)
    return Result(key=key, mtime_ns=mtime, want=want, tracks=tracks, index=pick["index"],
                  dialogue=dialogue, raw=have, read_seconds=read_s, bytes=nbytes,
                  took=round(time.time() - t0, 2), ocr_note=ocr_note, ocr_seconds=ocr_s or None, dub_note=dub_note,
                  audio_text=audio_text, versions=file_versions(vinfo, tracks, pick["index"], dialogue, audio_text))


AUDIO_WORD = {"voices": "Voices", "commentary": "Commentary", "described": "Described"}


def audio_kind(title):
    """"commentary", "described" or "voices", by the track's title (the
    Clip screen also reads the file's flags: web/api_play.py's audio_roles)."""
    if I._COMMENTARY_TITLE.search(title or ""):
        return "commentary"
    if I._DESCRIBED_TITLE.search(title or ""):
        return "described"
    return "voices"


def audio_tags(ainfo):
    """{pos: tag}: the Clip screen's words for the audio tracks ("JPN
    Voices", "ENG Voices 2", "ENG Commentary"), numbered per language and
    kind when two or more (the page's audioTags)."""
    key = lambda a: ((a["lang"] if a["lang"] not in ("", "und") else ""), audio_kind(a.get("title")))
    per, seen, out = Counter(key(a) for a in ainfo), Counter(), {}
    for a in ainfo:
        k = key(a)
        seen[k] += 1
        out[a["pos"]] = f"{k[0].upper()} {AUDIO_WORD[k[1]]}{f' {seen[k]}' if per[k] > 1 else ''}".strip()
    return out


def fits_audio(t, a, by_id):
    """The text track goes with these voices (the page's matchesAudio): a
    dub's script with its own audio track (and the same dub's other
    tracks), a translation or a film's own text with voices of its
    language. A dub's script not yet paired goes with none. A near-duplicate
    follows the track it copies."""
    if t.role != "full" or audio_kind(a.get("title")) != "voices":
        return False
    b = by_id.get(t.same_as, t) if t.same_as else t
    if b.script == "dub":
        return b.audio is not None and (a["pos"] == b.audio or a["pos"] in (b.audio_also or []))
    return bool(t.voices) and I.lang_norm(t.voices) == a["lang"]


def file_versions(ainfo, tracks, index, dialogue=None, audio_text=None):
    """The file's versions for search's pills: {"audio": [{"pos", "tag",
    "text", "none"}] for each voices track (text: the indexed track its
    lines come from, as the Clip screen picks: the dialogue track if it
    fits, else plain before SDH; none: listening found no English text is
    its words), "texts": {track id: [pos]}}. None with fewer than two voices
    tracks: nothing to choose."""
    voices = [a for a in ainfo if audio_kind(a.get("title")) == "voices"]
    if len(voices) < 2:
        return None
    tags, by_id = audio_tags(ainfo), {t.id: t for t in tracks}
    said = {int(k): v for k, v in (audio_text or {}).items()}
    out, texts = [], {}
    for a in voices:
        fit = [t for t in index if fits_audio(t, a, by_id)]
        for t in fit:
            texts.setdefault(t.id, []).append(a["pos"])
        fit.sort(key=lambda t: (t is not dialogue, t.hi))
        out.append({"pos": a["pos"], "tag": tags[a["pos"]], "text": fit[0].id if fit else None,
                    "none": not fit and said.get(a["pos"]) == "none"})
    return {"audio": out, "texts": texts}


def ocr_tracks(item, tracks, want, on_progress=None, on_phase=None):
    """{track id: ASS} of image subtitle tracks by OCR, plus (seconds, bytes)
    of the read and OCR. PGS and VobSub inside the file each take one
    ffmpeg pass for all their tracks; a VobSub sidecar is read on its own.
    A track OCR can't read stores "" so it isn't tried again for this file
    version. on_phase(phase, 0..1): "copy", ("count", pictures to OCR), then "ocr" for a file whose
    image tracks are all of one kind (the read-on-open time estimate);
    on_progress(0..1) covers the whole read."""
    t0 = time.time()
    lang = want if want in pgs.OCR_LANGS else None
    out = {str(t["id"]): "" for t in tracks}
    if lang is None:
        return out, 0.0, None
    groups = [("pgs", [t for t in tracks if t["codec"] in PGS_CODECS and t["pos"] is not None]),
              ("vobsub", [t for t in tracks if t["codec"] in VOBSUB_CODECS and t["pos"] is not None])]
    groups += [("idx", [t]) for t in tracks if t.get("idx")]
    groups = [(kind, ts) for kind, ts in groups if ts]
    whole = any(kind != "idx" for kind, _ in groups)
    phased = on_phase if len(groups) == 1 else None
    for k, (kind, ts) in enumerate(groups):
        def step(f, k=k):
            if on_progress:
                on_progress((k + f) / len(groups))
            if phased:
                phased("ocr", f)
        copy = (lambda f: phased("copy", f)) if phased else None
        count = (lambda n: phased("count", n)) if phased else None
        try:
            if kind == "pgs":
                got = pgs.read_tracks(item.src, [t["pos"] for t in ts], lang, step,
                                      duration=getattr(item, "duration", None), on_copy=copy, on_count=count)
            elif kind == "vobsub":
                got = vobsub.read_tracks(item.src, [t["pos"] for t in ts], lang, step,
                                         duration=getattr(item, "duration", None), on_copy=copy, on_count=count)
            else:
                got = {None: vobsub.read_idx(ts[0]["idx"], lang, ts[0]["lang"] or want, step)}
        except (pgs.PGSError, vobsub.VobSubError, OSError, subprocess.SubprocessError) as e:
            if kind == "idx":
                # A broken sidecar costs only itself: the file's own tracks
                # still count (an error row would drop them until the file changes).
                log.warning("index: %s: VobSub sidecar unreadable: %s", os.path.basename(ts[0]["idx"]), e)
                continue
            raise c.ClipError(f"OCR of the image subtitles failed: {e}", status=500)
        for t in ts:
            out[str(t["id"])] = got.get(None if kind == "idx" else t["pos"], "")
    nbytes = None
    if whole:
        try:
            nbytes = os.path.getsize(item.src)
        except OSError:
            pass
    return out, round(time.time() - t0, 1), nbytes


# ---------- the index ----------

def is_current(con, item, want="eng"):
    """True when the index already holds this file (same version) for want."""
    _, mtime = file_key(item.src)
    row = con.execute("SELECT mtime_ns, ingest_version FROM files WHERE path = ? AND language = ?",
                      (item.src, I.lang_norm(want))).fetchone()
    return bool(row) and row[0] == mtime and row[1] == I.INGEST_VERSION


def write_index(con, item, res):
    """Replace this file's lines for res.want with the indexed tracks."""
    md = item.md
    episode = item.kind == "episode"
    now = time.time()
    con.execute("BEGIN IMMEDIATE")
    try:
        prev = con.execute("SELECT sidecars, ocr_seconds, mtime_ns FROM files WHERE path = ? AND language = ?",
                           (item.src, res.want)).fetchone()
        ocr_s = res.ocr_seconds
        if ocr_s is None and prev and prev[2] == res.mtime_ns:
            ocr_s = prev[1]                    # a re-clean keeps the file's measured OCR
        # A track whose lines are the same times in the same order as before
        # (a re-clean after a rules change, usually) keeps its media row and
        # line ids: only lines whose text changed are rewritten. Deleting and
        # re-inserting every line would rewrite the whole search index on
        # each rules change. Anything else is replaced.
        old = {r[1]: r[0] for r in con.execute(
            "SELECT id, stream_id FROM media WHERE path = ? AND language = ? AND mtime_ns = ?",
            (item.src, res.want, res.mtime_ns))}
        _drop_replaced(con, item, res.want)
        nlines = churn = 0
        kept = set()
        for t in res.index:
            names = I.speaker_names(t.lines)
            rows = [(a, b, SR.straight(I.speakerless(txt, names))) for a, b, txt in t.lines]
            vals = (item.rating_key, item.kind, str(md.get("section_id") or "") or None,
                    str(md.get("grandparent_rating_key") or "") or None if episode else None,
                    str(md.get("parent_rating_key") or "") or None if episode else None,
                    _int(md.get("parent_media_index")) if episode else None,
                    _int(md.get("media_index")) if episode else None,
                    md.get("title"), item.src, res.mtime_ns, t.id, res.want,
                    "ocr" if t.codec in OCR_CODECS else "text", now,
                    t.script, I.INGEST_VERSION, t.name or None, t.audio)
            mid = old.get(str(t.id))
            same = None
            if mid is not None:
                prev_rows = con.execute("SELECT id, start_ms, end_ms, text, plain FROM lines WHERE media_id = ? ORDER BY id",
                                        (mid,)).fetchall()
                if len(prev_rows) == len(rows) and all(p[1] == a and p[2] == b for p, (a, b, _) in zip(prev_rows, rows)):
                    same = prev_rows
                else:
                    con.execute("DELETE FROM media WHERE id = ?", (mid,))
            if same is not None:
                con.execute(
                    "UPDATE media SET rating_key = ?, kind = ?, section = ?, show_key = ?, season_key = ?, season_index = ?,"
                    " episode_index = ?, title = ?, path = ?, mtime_ns = ?, stream_id = ?, language = ?, source = ?,"
                    " indexed_at = ?, script = ?, ingest_version = ?, script_name = ?, audio_pos = ? WHERE id = ?",
                    (*vals, mid))
                changed = []
                for p, (_, _, txt) in zip(same, rows):
                    pl = SR.plain(txt)
                    if p[3] != txt or p[4] != pl:
                        changed.append((txt, pl, p[0]))
                if changed:
                    con.executemany("UPDATE lines SET text = ?, plain = ? WHERE id = ?", changed)
                churn += len(changed)
            else:
                cur = con.execute(
                    "INSERT INTO media (rating_key, kind, section, show_key, season_key, season_index,"
                    " episode_index, title, path, mtime_ns, stream_id, language, source, indexed_at,"
                    " script, ingest_version, script_name, audio_pos) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", vals)
                mid = cur.lastrowid
                IX.insert_lines(con, mid, rows)
                churn += len(rows)
            kept.add(mid)
            nlines += len(rows)
        # This file's other tracks (gone, or from before the file changed).
        stale = [r[0] for r in con.execute("SELECT id FROM media WHERE path = ? AND language = ?", (item.src, res.want))
                 if r[0] not in kept]
        for mid in stale:
            churn += con.execute("SELECT COUNT(*) FROM lines WHERE media_id = ?", (mid,)).fetchone()[0]
            con.execute("DELETE FROM media WHERE id = ?", (mid,))
        IX.note_churn(con, churn)            # for the search index's merge: lines rewritten
        note = res.dub_note if res.index else None
        if not res.index:
            note = "; ".join(f"track {t.id} ({t.title or t.tag_lang or '?'}): {t.note or t.role}"
                             for t in res.tracks) or no_text_reason(item)
            if res.ocr_note:
                note = f"{note}; {res.ocr_note}"
        con.execute(
            "INSERT OR REPLACE INTO files (path, language, mtime_ns, rating_key, state, ingest_version,"
            " tracks, lines, read_seconds, bytes, note, done_at, sidecars, ocr_seconds,"
            " kind, show_key, show_title, title, versions)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (item.src, res.want, res.mtime_ns, item.rating_key, "indexed" if res.index else "no_text",
             I.INGEST_VERSION, len(res.index), nlines, res.read_seconds, res.bytes, note, now,
             sidecar_record(item, prev[0] if prev else None), ocr_s,
             *labels_tautulli(md).values(),
             json.dumps(res.versions) if res.index and res.versions else None))
        con.execute("COMMIT")
    except Exception:
        # A full disk can end the transaction itself; a ROLLBACK then raises
        # "cannot rollback" and hides the real error.
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    return nlines


def _drop_replaced(con, item, want):
    """An upgraded file (Radarr/Sonarr swapped it for a new name) keeps its
    rating key but not its path. The old path's rows would stay forever:
    stale lines in search, and a row from older rules that every Re-clean
    sends to be read again (the read indexes the new path, never the old
    one). One rating key is one file here (the worker reads the first), so
    any other path under it is the replaced file."""
    key = str(item.rating_key)
    con.execute("DELETE FROM media WHERE rating_key = ? AND language = ? AND path != ?", (key, want, item.src))
    con.execute("DELETE FROM files WHERE rating_key = ? AND language = ? AND path != ?", (key, want, item.src))


def drop_replaced(con, item, want):
    """_drop_replaced in its own transaction (Re-clean, when the new file is already indexed)."""
    con.execute("BEGIN IMMEDIATE")
    try:
        _drop_replaced(con, item, I.lang_norm(want))
        con.execute("COMMIT")
    except Exception:
        # A full disk can end the transaction itself; a ROLLBACK then raises
        # "cannot rollback" and hides the real error.
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise


NO_TRACKS = "no subtitles"     # no_text_reason when a file has no subtitle track at all


def carry_no_tracks(con, want):
    """A file with no subtitle track at all can't gain text from a rules
    change: its row moves to the current rules with no media-server call
    (a new rip changes its mtime and a new sidecar its fingerprint, and
    plan() catches both). Files whose tracks the rules turned
    down are left stale: new rules may take one. Returns how many moved."""
    # Only rows with a sidecar fingerprint, so a sidecar added since is still
    # seen as a change.
    n = con.execute("UPDATE files SET ingest_version = ? WHERE language = ? AND state = 'no_text'"
                    " AND note = ? AND ingest_version < ? AND sidecars IS NOT NULL",
                    (I.INGEST_VERSION, want, NO_TRACKS, I.INGEST_VERSION)).rowcount
    if n:
        log.info("index: %d file(s) with no subtitle tracks carried to rules v%d (nothing for new rules to read)",
                 n, I.INGEST_VERSION)
    return n


def no_text_reason(item):
    """Why a file with no candidate track has no text: "image subtitles
    only (pgs)", "text subtitles only in fre, spa", or "no subtitles"."""
    subs = c.subtitle_tracks(item)
    if not subs:
        return NO_TRACKS
    image = sorted({t["codec"] for t in subs if t["codec"] in c.IMAGE_SUBS or t["codec"] == "pgs"})
    text = sorted({I.lang_norm(t["lang"]) or "und" for t in subs if readable(t)})
    if text:
        return f"text subtitles only in {', '.join(text)}"
    return f"image subtitles only ({', '.join(image)})" if image else "no readable subtitles"


def record_error(con, path, want, mtime_ns, rating_key, note, labels=None):
    """A file the background worker couldn't read: an `error` row (on
    /admin's gaps list), so the next pass skips it instead of trying again
    every time. Its lines, if any from an earlier read, stay searchable.
    labels (labels_plex of the listing it came from) name it on /admin;
    without them a row keeps the labels it had."""
    lab = labels or {"kind": None, "show_key": None, "show_title": None, "title": None}
    con.execute(
        "INSERT INTO files (path, language, mtime_ns, rating_key, state, ingest_version, note, done_at,"
        " kind, show_key, show_title, title)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT (path, language) DO UPDATE SET mtime_ns = excluded.mtime_ns,"
        " rating_key = excluded.rating_key, state = 'error', ingest_version = excluded.ingest_version,"
        " note = excluded.note, done_at = excluded.done_at, kind = coalesce(excluded.kind, kind),"
        " show_key = coalesce(excluded.show_key, show_key), show_title = coalesce(excluded.show_title, show_title),"
        " title = coalesce(excluded.title, title)",
        (path, I.lang_norm(want), mtime_ns or 0, rating_key, "error", I.INGEST_VERSION,
         (note or "")[:500], time.time(), lab["kind"], lab["show_key"], lab["show_title"], lab["title"]))


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


# ---------- what a files row is in the library ----------
# /admin's gaps are grouped by show and searched by title without a media
# server call per row, so each row carries its labels.

def _labels(kind, show_key, show_title, season, episode, title, year):
    if kind == "episode":
        return {"kind": "episode", "show_key": str(show_key or "") or None, "show_title": show_title or None,
                "title": f"S{_int(season) or 0:02d}E{_int(episode) or 0:02d}" + (f" · {title}" if title else "")}
    if kind == "movie":
        return {"kind": "movie", "show_key": None, "show_title": None,
                "title": f"{title or ''} ({year})" if year else (title or None)}
    return {"kind": None, "show_key": None, "show_title": None, "title": None}


def labels_tautulli(md):
    """From Tautulli get_metadata (clipper.index_item's md)."""
    md = md or {}
    return _labels(md.get("media_type"), md.get("grandparent_rating_key"), md.get("grandparent_title"),
                   md.get("parent_media_index"), md.get("media_index"), md.get("title"), md.get("year"))


def labels_plex(m):
    """From the media server's own metadata (library listings, /library/metadata)."""
    m = m or {}
    return _labels(m.get("type"), m.get("grandparentRatingKey"), m.get("grandparentTitle"),
                   m.get("parentIndex"), m.get("index"), m.get("title"), m.get("year"))


GONE = {"kind": "gone", "show_key": None, "show_title": None, "title": None}
