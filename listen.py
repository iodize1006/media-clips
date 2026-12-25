"""listen.py - Whisper Identify (docs/spec/dialogue-mode.md, "Matched by
listening"): which English subtitle track, if any, is each English audio
track's exact words.

For each show (or movie) and track layout, Whisper (faster-whisper,
small.en, CPU) listens to a few 40 s stretches of each English voices audio
track of one file; each stretch is scored against every English script's
lines at the same times. A clear winner pairs that script with that audio
track (a dub's script); nothing close means the scripts are translations.
The results go in track_matches, keyed by show (or movie), the file's
whole track layout (layout_of) and the subtitle track's sig, and are merged
into the labels the rules get (indexer.track_labels): a hand label > a
match > the rules. A file reads only its own layout's results.

Matching only: nothing here makes dialogue for missing subtitles.

The scoring rules were measured over a whole library. The pure parts
(words, recall, pick_windows, decide, ...) are unit-tested in
test_dub_identify.py; the database parts in test_listen.py.

Off by default (/admin -> Dialogue index -> Match subtitles to audio). Off:
the model isn't downloaded or loaded, faster-whisper isn't even imported.
"""
import bisect
import hashlib
import collections
import json
import logging
import errno
import os
import shutil
from pathlib import Path
import re
import select
import subprocess
import threading
import time
from collections import Counter

import clipper as C        # downmix_filter, audio_readable
import ingest as I         # lang_norm, commentary / described titles
import search as S         # plain(): the search index's own cleaning
import listen_child as LC  # Whisper's own process (TRANSCRIBE, the frames)

log = logging.getLogger("uvicorn.error")

# ---------- the rules (bump RULES_VERSION when they change) ----------

RULES_VERSION = 2          # a change here (or MODEL) listens again
MODEL = "small.en"
# Pinned: the exact Hugging Face commit of Systran/faster-whisper-small.en
# the rules were measured with, and the weights' SHA-256 (the repo's LFS
# pointer for model.bin). A commit can't change once made, so the pin stops
# a later push to the repo from reaching new installs; the checksum, checked
# on every load, stops a bad download or a swapped file in the cache. A
# mismatch is never loaded.
MODEL_REVISION = "d1d751a5f8271d482d14ca55d9e2deeebbae577f"
MODEL_SHA256 = {"model.bin": "62b2a45b05ee59acb4a5341b33ee35e041395d378d418a18acfe4c9e768ee37a"}
MODELS_DIR = os.environ.get("WHISPER_MODELS", "/config/whisper-models")


def cpu_count():
    """CPUs this process may use: the affinity mask, capped by a cgroup CPU
    quota when there is one (compose's `cpus: 2` sets a quota but leaves
    every host CPU in the mask)."""
    try:
        n = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        n = os.cpu_count() or 1
    q = None
    try:                                   # cgroup v2: "max 100000" or "200000 100000"
        a, b = open("/sys/fs/cgroup/cpu.max").read().split()[:2]
        if a != "max":
            q = int(a) / int(b)
    except (OSError, ValueError):
        try:                               # cgroup v1
            a = int(open("/sys/fs/cgroup/cpu/cpu.cfs_quota_us").read())
            b = int(open("/sys/fs/cgroup/cpu/cpu.cfs_period_us").read())
            if a > 0 and b > 0:
                q = a / b
        except (OSError, ValueError):
            pass
    if q:
        n = min(n, max(1, int(q + 0.999)))
    return max(1, n)


def default_threads(cpus=None):
    """About half the CPU's threads, 1 to 6 (a fixed 6 would take every core
    of a small NAS). 6 on a 12-thread CPU."""
    return max(1, min(6, (cpu_count() if cpus is None else cpus) // 2))


THREADS = int(os.environ.get("WHISPER_THREADS") or default_threads())
NICE = 15                  # listening's priority, as OCR's Tesseract runs
WINDOWS = 3                # stretches per audio track
SECONDS = 40               # ...of this many seconds
TRIES = 3                  # files of one scope and layout tried for a verdict

# Measured on 60 titles with known answers: exact scripts 0.62-0.96 (most
# 0.70+), translations 0.06-0.40 (0.51 and 0.58 only beside a clear winner),
# one true in-between at 0.49. Over a whole library, scores of 0.45-0.60 are
# translations close to the dub (checked by ear), so the bar sits above them.
PAIR_MIN = 0.65      # a script's share of the heard word pairs to count as this audio's words
MARGIN = 0.20        # ahead of the next best by at least this
# Every 0.45-0.65 case checked by ear was a translation reworded from the
# dub (at 0.55, 0.63, 0.63 and 0.64), and calling those "unclear"
# would keep the rules' guesses, wrong ones included (a second script taken
# for a dub's). So under the pairing bar is a translation; unclear is left
# for close calls above it (two scripts within MARGIN), unreadable audio and
# too little heard.
NONE_MAX = PAIR_MIN  # every script under this: no script is this audio's words
SAME_DUB = 0.10      # tracks this close on one script are one dub on several tracks (5.1 + 2.0)
EXTRA_LO, EXTRA_HI = 0.45, PAIR_MIN + 0.05       # a best score in here: listen to more stretches
# A stretch tolerates a few seconds off (40 s of words, 2 s slack), so timing
# only drags a score down when a script is far off: another cut or intro
# (minutes), or a PAL speed-up (4%: drifting to ~4 min over a film). Each
# stretch is searched on its own, so drift shows as offsets that grow.
SHIFT_MS = 300000    # a low score is tried again with the script moved up to this far either way
SHIFT_STEP = 5000
SHIFT_GAIN = 0.20    # ...and called a timing difference when it then gains this much and pairs
SLACK_MS = 2000      # script lines this far either side of a stretch still count (timing drift)
EDGE = 0.08          # skip the first and last 8% (openings, endings, credits songs)
MIN_WORDS = 12       # a stretch where Whisper heard fewer words is left out of the score

ON_KEY = "match_audio"     # meta: the /admin switch (JSON true/false)


# ---------- scoring (pure) ----------

def words(text):
    return S.plain(text).split()


def pairs(ws):
    return Counter(zip(ws, ws[1:]))


def recall(heard, script):
    """Share of the heard word pairs found in the script's words (counted
    with repeats, each script pair used once). A dub's script holds nearly
    all of what's heard; a translation of the same scene shares the odd
    phrase ("See you later, Anna." / "Until later, Anna.")."""
    h, s = pairs(heard), pairs(script)
    n = sum(h.values())
    if not n:
        return 0.0
    return sum(min(c, s[p]) for p, c in h.items()) / n


def pick_windows(lines, duration_ms, n, secs, step_ms=5000):
    """n stretches of secs seconds, one in each of n equal parts of the
    file (bar its first and last EDGE), each where the scripts hold the
    most lines. lines: [(start_ms, end_ms)] of every script together."""
    lo, hi = int(duration_ms * EDGE), int(duration_ms * (1 - EDGE))
    w = secs * 1000
    if hi - lo < w:
        return [(max(0, (duration_ms - w) // 2), w)] if duration_ms > 0 else []
    starts = sorted(a for a, _ in lines)
    part = (hi - lo) / n
    out = []
    for k in range(n):
        a0, a1 = int(lo + k * part), int(lo + (k + 1) * part) - w
        best, best_n = a0, -1
        for a in range(a0, max(a0, a1) + 1, step_ms):
            c = _count_in(starts, a, a + w)
            if c > best_n:
                best, best_n = a, c
        if best_n > 0:
            out.append((best, w))
    return out


def _count_in(sorted_starts, a, b):
    return bisect.bisect_left(sorted_starts, b) - bisect.bisect_left(sorted_starts, a)


def extra_windows(every, duration_ms, wins, n=WINDOWS, secs=SECONDS):
    """Up to n more stretches, between the first ones (for a best score
    near the bar)."""
    return [x for x in pick_windows(every, duration_ms, 2 * n, secs)
            if all(abs(x[0] - y[0]) >= secs * 1000 for y in wins)][:n]


def script_words(lines, a, b, slack=SLACK_MS):
    """The words of a script's lines that overlap [a - slack, b + slack]."""
    out = []
    for s, e, plain in lines:
        if e >= a - slack and s <= b + slack:
            out.extend(plain.split())
    return out


def best_shift(stretches, lines, shift=SHIFT_MS, step=SHIFT_STEP):
    """(score, [offset_ms per stretch]): each heard stretch [(start, length,
    heard words)] scored against the script moved by whichever offset
    (within ±shift) fits it best, weighted as the main score. Tells "timed
    for another release" (the score jumps) from "different words" (low at
    every offset). Text only, no Whisper. For reports only
    (check_file's timing=True)."""
    num = den = 0.0
    offs = []
    for start, w, heard in stretches:
        best = (0.0, 0)
        for o in range(-shift, shift + 1, step):
            sc = recall(heard, script_words(lines, start + o, start + o + w))
            if sc > best[0] + 1e-9 or (abs(sc - best[0]) <= 1e-9 and abs(o) < abs(best[1])):
                best = (sc, o)
        num += best[0] * len(heard)
        den += len(heard)
        offs.append(best[1])
    return (num / den if den else 0.0), offs


def timing_note(base, shifted):
    """A note when the words match once the timing is moved: the script is
    this audio's words, timed for another release. None otherwise."""
    sc, offs = shifted
    if base < PAIR_MIN and sc >= PAIR_MIN and sc - base >= SHIFT_GAIN and any(offs):
        at = ", ".join(f"{o / 1000:+.0f} s" for o in offs)
        return f"{sc:.2f} moved {at}: same words, timed for another release"
    return None


def decide(matrix):
    """matrix: {audio_pos: {script_id: score}}. Returns {audio_pos:
    ("pair", script_id) | ("none", None) | ("unclear", None)}. One script
    per audio track, best scores first; a script pairs with several tracks
    only when they score within SAME_DUB of each other on it (the same dub
    in 5.1 and 2.0: both tracks measured 0.90). Two different dubs never
    came close on one script (0.49 / 0.08, 0.81 / 0.21)."""
    out, taken = {}, set()
    cells = sorted(((sc, a, s) for a, row in matrix.items() for s, sc in row.items()), reverse=True)
    for sc, a, s in cells:
        if a in out or s in taken:
            continue
        group = [k for k, row in matrix.items() if k not in out and row.get(s, 0.0) >= max(PAIR_MIN, sc - SAME_DUB)]
        if a not in group:
            continue
        others_s = [row.get(s, 0.0) for k, row in matrix.items() if k not in group]
        ahead = all(matrix[k][s] - max((v for j, v in matrix[k].items() if j != s), default=0.0) >= MARGIN for k in group)
        if ahead and sc - max(others_s, default=0.0) >= MARGIN:
            for k in group:
                out[k] = ("pair", s)
            taken.add(s)
    for a, row in matrix.items():
        if a in out:
            continue
        free = [v for k, v in row.items() if k not in taken]
        out[a] = ("none", None) if max(free, default=0.0) < NONE_MAX else ("unclear", None)
    return out


def verdict(decided, current):
    """For reports. decided: decide()'s result; current: {audio_pos:
    script_id} the index pairs now. AGREES, NEW (pairs the index doesn't
    have, none it has changed), CHANGES (moves or drops a pairing the index
    has), NO MATCH (no script is any English audio's words, and the index
    pairs none), UNCLEAR (anything left undecided)."""
    prop = {a: s for a, (k, s) in decided.items() if k == "pair"}
    if any(k == "unclear" for k, _ in decided.values()):
        return "UNCLEAR"
    if any(prop.get(a) != s for a, s in current.items()):
        return "CHANGES"
    if not prop:
        return "NO MATCH"
    return "AGREES" if prop == current else "NEW"


def script_rows(decided, matrix, script_ids):
    """What a run says about each script: {script_id: ("dub", [audio_pos,
    best first]) | ("translation", [])}. A script paired with audio is that
    audio's dub script. A script paired with none is a translation only
    when every English voices track was decided (paired or none): one
    unclear track might be its voices. Scripts left out: no verdict (the
    rules stand)."""
    out = {}
    for sid in script_ids:
        tracks = [a for a, (k, s) in decided.items() if k == "pair" and s == sid]
        if tracks:
            out[sid] = ("dub", sorted(tracks, key=lambda a: (-matrix.get(a, {}).get(sid, 0.0), a)))
    if decided and not any(k == "unclear" for k, _ in decided.values()):
        for sid in script_ids:
            out.setdefault(sid, ("translation", []))
    return out


# ---------- the file and Whisper ----------

def probe(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a",
         "-show_entries", "stream=channels,channel_layout:stream_tags=language,title:format=duration",
         "-of", "json", path], capture_output=True, text=True, errors="replace", check=True, timeout=60).stdout
    j = json.loads(out)
    tracks = [{"pos": n, "lang": I.lang_norm((s.get("tags") or {}).get("language")),
               "title": (s.get("tags") or {}).get("title") or "",
               "layout": s.get("channel_layout") or "", "channels": int(s.get("channels") or 0)}
              for n, s in enumerate(j.get("streams", []))]
    return tracks, float((j.get("format") or {}).get("duration") or 0) * 1000


def english_voices(tracks):
    """English audio tracks that are voices (not commentary or described)."""
    return [t for t in tracks if t["lang"] == "eng"
            and not I._COMMENTARY_TITLE.search(t["title"]) and not I._DESCRIBED_TITLE.search(t["title"])]


def audio_slice(path, t, start_ms, secs, timeout=120):
    """Mono 16 kHz float samples of audio track t from start_ms, through the
    app's dialogue-weighted downmix (centre kept at full level). Reads
    exactly secs of samples and stops ffmpeg there, or at the timeout
    whatever ffmpeg is doing: on a 4K film's TrueHD track a read can run
    out of memory, or hang with nothing coming out. stdout is read with
    select() so a silent ffmpeg can't block the timeout; stderr
    is drained by a thread keeping only its last lines, so a flood of
    errors can neither fill the pipe (and stall ffmpeg) nor memory."""
    import numpy as np
    dm, _ = C.downmix_filter(t["layout"], t["channels"])
    want = int(secs * 16000) * 4
    p = subprocess.Popen(
        ["nice", "-n", "10", "ffmpeg", "-nostdin", "-v", "error", "-ss", f"{start_ms / 1000:.3f}", "-t", str(secs), "-i", path,
         "-map", f"0:a:{t['pos']}", "-af", f"{dm},aresample=16000", "-ac", "1", "-t", str(secs), "-f", "f32le", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    tail = collections.deque(maxlen=20)
    drain = threading.Thread(target=lambda: [tail.append(x) for x in iter(p.stderr.readline, b"")], daemon=True)
    drain.start()
    buf, t0, fd = bytearray(), time.time(), p.stdout.fileno()
    timed_out = False
    try:
        while len(buf) < want:
            left = timeout - (time.time() - t0)
            if left <= 0:
                timed_out = True
                break
            ready, _, _ = select.select([fd], [], [], min(left, 1.0))
            if not ready:
                continue
            chunk = os.read(fd, min(1 << 16, want - len(buf)))
            if not chunk:
                break
            buf += chunk
    finally:
        if p.poll() is None:
            p.kill()
        p.wait()
        drain.join(timeout=2)
    err = b"".join(tail)
    if timed_out and len(buf) < want // 2:
        raise subprocess.TimeoutExpired(p.args, timeout, stderr=err)
    if not buf and p.returncode:
        raise subprocess.CalledProcessError(p.returncode, p.args, stderr=err)
    return np.frombuffer(bytes(buf[: len(buf) // 4 * 4]), dtype=np.float32)


def why(e):
    """ffmpeg's own complaint (its last stderr lines), not the whole command."""
    if isinstance(e, subprocess.TimeoutExpired):
        err = (e.stderr or b"").decode("utf-8", "replace").strip().splitlines()
        return f"timed out after {e.timeout:.0f} s" + (": " + " | ".join(err[-3:]) if err else ", nothing from ffmpeg")
    err = (getattr(e, "stderr", None) or b"").decode("utf-8", "replace").strip().splitlines()
    code = getattr(e, "returncode", "?")
    return f"ffmpeg exit {code}: " + (" | ".join(err[-3:]) if err else "no message")


class ModelMismatch(Exception):
    pass


# The model on disk, for /admin's model line:
# none / downloading (bytes so far, polled) / downloaded (checksum passed) /
# error (checksum mismatch).
MODEL_REPO_DIR = "models--Systran--faster-whisper-small.en"   # faster_whisper's repo for small.en, HF cache layout
MODEL_BYTES = 484_000_000          # about 480 MB, the size shown before and during the download
_verified = {}                     # (model.bin, size, mtime) -> None (ok) or the mismatch


def _snap(root=MODELS_DIR):
    return os.path.join(root, MODEL_REPO_DIR, "snapshots", MODEL_REVISION)


def _tree_bytes(d):
    """Bytes of the files under d (symlinks not followed: the HF cache links snapshots to blobs)."""
    n = 0
    for dd, _dirs, files in os.walk(d):
        for f in files:
            pth = os.path.join(dd, f)
            try:
                if not os.path.islink(pth):
                    n += os.lstat(pth).st_size
            except OSError:
                continue
    return n


def model_bytes(root=MODELS_DIR):
    """The pinned model's own files (what the line shows once downloaded)."""
    n = 0
    snap = _snap(root)
    for f in os.listdir(snap) if os.path.isdir(snap) else []:
        try:
            n += os.path.getsize(os.path.join(snap, f))
        except OSError:
            continue
    return n


def download_bytes(root=MODELS_DIR):
    """Bytes landed so far while it downloads: the repo's folder plus the
    cache-wide shared blob store (root/blobs), where huggingface_hub 2.x
    puts the file contents and links them from the repo's folder. Capped at
    the model's size."""
    n = _tree_bytes(os.path.join(root, MODEL_REPO_DIR)) + _tree_bytes(os.path.join(root, "blobs"))
    return min(n, MODEL_BYTES)


def _sweep_shared_blobs(root):
    """Shared blobs nothing links to any more (the model's folder gone):
    huggingface_hub's own sweep, which checks each blob's reference list
    against the disk and never deletes one still in use. Bytes freed."""
    try:
        from huggingface_hub.utils import _shared_blobs as SB
    except Exception:
        return 0                   # an older huggingface_hub: blobs live in the repo's folder
    store, freed = os.path.join(root, "blobs"), 0
    if not os.path.isdir(store):
        return 0
    for prefix in os.listdir(store):
        d = os.path.join(store, prefix)
        if len(prefix) != 2 or not os.path.isdir(d):
            continue
        for name in os.listdir(d):
            if re.fullmatch(r"[0-9a-f]{64}", name):
                try:
                    freed += SB.sweep_shared_blob(Path(d, name), cache_dir=root)
                except Exception as e:
                    log.warning("listen: shared blob %s not swept: %s", name[:12], e)
    return freed


def model_on_disk(root=MODELS_DIR):
    return os.path.exists(os.path.join(_snap(root), "model.bin"))


def fetch_model(root=MODELS_DIR, model=MODEL, on_fetch=None):
    """The pinned model's folder, downloaded first when missing (on_fetch
    is called then), checksummed."""
    os.makedirs(root, exist_ok=True)
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    from faster_whisper.utils import download_model
    try:
        path = download_model(model, cache_dir=root, local_files_only=True, revision=MODEL_REVISION)
    except Exception:
        if on_fetch:
            on_fetch()
        path = download_model(model, cache_dir=root, revision=MODEL_REVISION)
    verify_model(path)
    return path


def model_status(fetching=False, root=MODELS_DIR):
    """{"state": "none" | "downloading" | "downloaded" | "error", "bytes",
    "total", "error"}. The checksum runs once per model file (cached)."""
    if fetching:
        return {"state": "downloading", "bytes": download_bytes(root), "total": MODEL_BYTES, "error": None}
    snap = _snap(root)
    mb = os.path.join(snap, "model.bin")
    try:
        st = os.stat(mb)
    except OSError:
        return {"state": "none", "bytes": 0, "total": MODEL_BYTES, "error": None}
    key = (mb, st.st_size, st.st_mtime_ns)
    if key not in _verified:
        try:
            verify_model(snap)
            _verified[key] = None
        except ModelMismatch as e:
            _verified[key] = str(e)
    err = _verified[key]
    return {"state": "error" if err else "downloaded", "bytes": model_bytes(root), "total": MODEL_BYTES, "error": err}


def remove_model(root=MODELS_DIR):
    """Remove model (/admin, only while Match subtitles to audio is Off and
    nothing holds it): this model's folder and download locks, then any
    shared blob left with no links (where huggingface_hub 2.x keeps the
    actual 480 MB: removing the folder alone leaves it behind). Never the
    rest of root. Returns the bytes freed by the sweep."""
    _verified.clear()
    for d in (os.path.join(root, MODEL_REPO_DIR), os.path.join(root, ".locks", MODEL_REPO_DIR)):
        if os.path.isdir(d) and not os.path.islink(d):
            shutil.rmtree(d)
    return _sweep_shared_blobs(root)


def file_sha256(path, chunk=1 << 22):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(chunk), b""):
            h.update(b)
    return h.hexdigest()


def verify_model(path, sums=None):
    """Every pinned file in path has its pinned SHA-256, or ModelMismatch."""
    for name, want in (MODEL_SHA256 if sums is None else sums).items():
        f = os.path.join(path, name)
        if not os.path.exists(f):
            raise ModelMismatch(f"Whisper model file missing: {name}")
        got = file_sha256(f)
        if got != want:
            raise ModelMismatch(f"Whisper model checksum mismatch ({name}): expected {want[:12]}…, got {got[:12]}…. Not loaded.")
    return path


class Ear:
    """Whisper, loaded once and kept while there is something to match.
    The model is fetched into root on first use (~480 MB, the media
    server's network) and only ever used from there afterwards: never
    updated on its own. self.model names it with its revision
    ("small.en@1a2b3c4d"), stored with each run.

    It runs in a child process at low priority (listen_child.py, `nice`
    NICE), not in the app's own: searches, previews, exports and the media
    server come first, and close() (or the app ending) gives back all the
    memory it used."""

    def __init__(self, model=MODEL, threads=THREADS, root=MODELS_DIR, on_fetch=None, nice=NICE):
        path = fetch_model(root, model, on_fetch)
        t0 = time.time()
        child = os.path.join(os.path.dirname(os.path.abspath(__file__)), "listen_child.py")
        import sys
        self.p = subprocess.Popen(["nice", "-n", str(nice), sys.executable, child, path, str(threads)],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self._lock = threading.Lock()
        try:
            reply = self._recv()
            if reply != b"ready":
                raise RuntimeError(self._err(reply, "Whisper model didn't load"))
        except BaseException:
            self.close()
            raise
        rev = os.path.basename(os.path.normpath(path))
        self.model = f"{model}@{rev[:8]}" if len(rev) >= 8 and rev != model else model
        log.info("listen: model %s loaded in %.0f s (%d threads, nice %d, pid %d)",
                 self.model, time.time() - t0, threads, nice, self.p.pid)
        self.audio_s = self.cpu_s = 0.0

    def _recv(self):
        try:
            data = LC.recv(self.p.stdout)
        except (OSError, ValueError) as e:
            raise EarGone(f"listening process gone: {e}") from e
        if data is None:
            code = self.p.wait()
            raise EarGone(f"listening process ended (exit {code})")
        return data

    @staticmethod
    def _err(reply, what):
        return reply[1:].decode(errors="replace") if reply.startswith(b"!") else what

    def hear(self, samples):
        import numpy as np
        t0 = time.time()
        with self._lock:
            if self.p.poll() is not None:
                raise EarGone(f"listening process ended (exit {self.p.returncode})")
            try:
                LC.send(self.p.stdin, np.ascontiguousarray(samples, dtype=np.float32).tobytes())
            except (OSError, ValueError) as e:     # BrokenPipeError: it died between replies
                raise EarGone(f"listening process gone: {e}") from e
            reply = self._recv()
        if reply.startswith(b"!"):
            raise RuntimeError(self._err(reply, ""))
        text = reply.decode()
        self.cpu_s += time.time() - t0
        self.audio_s += len(samples) / 16000
        return text

    def close(self):
        """Stops the child (it exits when its input closes): the model and
        everything it held go back to the system."""
        p = getattr(self, "p", None)
        if p is None:
            return
        try:
            p.stdin.close()
        except OSError:
            pass
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
        try:
            p.stdout.close()
        except OSError:
            pass

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass


class EarGone(RuntimeError):
    """The listening process died (out of memory, killed): nothing heard
    can be trusted, so nothing is recorded; the worker lets the Ear go and
    tries again later."""


class Stop(Exception):
    """Matching yields (a stream started, other index work, switched Off)."""


def scripts_of(con, path):
    """[{id, stream, script, name, audio, lines: [(s, e, plain)]}] for the
    file's English scripts (dialogue only: translation, dub, original)."""
    out = []
    for mid, sid, script, name, apos in con.execute(
            "SELECT id, stream_id, script, script_name, audio_pos FROM media"
            " WHERE path = ? AND language = 'eng' AND script IN ('translation', 'dub', 'original') ORDER BY id",
            (path,)):
        lines = [(s, e, p) for s, e, p in con.execute(
            "SELECT start_ms, end_ms, COALESCE(plain, '') FROM lines WHERE media_id = ? ORDER BY start_ms", (mid,))]
        if not any(p for *_, p in lines):     # an index from before lines.plain: clean them here
            lines = [(s, e, S.plain(t)) for s, e, t in con.execute(
                "SELECT start_ms, end_ms, text FROM lines WHERE media_id = ? ORDER BY start_ms", (mid,))]
        out.append({"id": mid, "stream": sid, "script": script, "name": name, "audio": apos, "lines": lines})
    return out


TRANSIENT_ERRNOS = {errno.EIO, errno.ENOTCONN, errno.ESTALE, errno.EHOSTDOWN, errno.EHOSTUNREACH,
                    errno.ETIMEDOUT, errno.ENETDOWN, errno.ENETUNREACH}


def path_away(path):
    """Why the disk holding path isn't readable just now (an I/O error, a
    dropped or stale mount), else None. A file that's simply gone is None."""
    for p in (path, os.path.dirname(path)):
        try:
            os.stat(p)
            return None
        except OSError as e:
            if e.errno in TRANSIENT_ERRNOS:
                return e.strerror or errno.errorcode.get(e.errno, str(e.errno))
            if e.errno != errno.ENOENT:
                return None
    return None


def check_file(ear, con, path, windows=WINDOWS, seconds=SECONDS, timing=False, ok=None, readable=None):
    """Listen to one file. Returns {"skip": why, "final": bool} (final: the
    whole layout would skip the same way) or the matrix and decision.
    ok(): called before each stretch; False stops (raises Stop).
    readable(path, pos, at): an audio track ffmpeg can decode
    (clipper.audio_readable); a track it can't is left out, no verdict.
    timing: also the ±5 min timing check (best_shift, for reports)."""
    try:
        tracks, dur = probe(path)
    except (subprocess.SubprocessError, OSError, ValueError) as e:
        # A disk or share that's away for a moment (I/O error, a dropped
        # mount) is no verdict on the file: the worker leaves it pending and
        # tries again later.
        # ffprobe's own failure carries no errno (CalledProcessError): the
        # file is asked directly.
        away = path_away(path) if not isinstance(e, OSError) else None
        return {"skip": f"ffprobe failed: {e}" + (f" ({away})" if away else ""), "final": False,
                "transient": bool(away) or (isinstance(e, OSError) and e.errno in TRANSIENT_ERRNOS)}
    eng = english_voices(tracks)
    if not eng:
        return {"skip": "no English voices audio", "final": True}
    scr = scripts_of(con, path)
    if not scr:
        return {"skip": "no English script indexed", "final": False}
    if any(x["script"] == "original" for x in scr):
        # English is the original language here: its text is the film's
        # own; there's no dub's script to find.
        return {"skip": "English original (an original-language script)", "final": True}
    every = sorted((s, e) for x in scr for s, e, _ in x["lines"])
    wins = pick_windows(every, dur, windows, seconds)
    if not wins:
        return {"skip": "no stretch with lines", "final": False}
    unreadable = []
    if readable:
        keep = []
        for t in eng:
            (keep if readable(path, t["pos"], wins[0][0] / 1000) else unreadable).append(t)
        eng = keep
        if not eng:
            return {"skip": "audio can't be read", "final": False, "unreadable": [t["pos"] for t in unreadable]}
    matrix, heard_log, usable, tmg, checked, extra = {}, {}, {}, {}, set(), {}
    # More stretches for a track whose best score lands near the bar: 3
    # more, between the first ones (EXTRA_LO to EXTRA_HI).
    more = extra_windows(every, dur, wins, windows, seconds)
    for t in eng:
        got = collections.defaultdict(list)       # script id -> [(score, weight)]
        heard_log[t["pos"]] = []
        kept = []                                 # (start, length, words) of the usable stretches

        def listen(stretches):
            for start, w in stretches:
                if ok and not ok():
                    raise Stop()
                try:
                    heard = words(ear.hear(audio_slice(path, t, start, seconds)))
                except subprocess.TimeoutExpired as e:
                    # A hung read: the track's other stretches would hang too
                    # (2 min each). Left out, no verdict, as if unreadable.
                    heard_log[t["pos"]].append((start, f"(audio read failed: {why(e)})"))
                    unreadable.append(t)
                    return False
                except subprocess.SubprocessError as e:
                    heard_log[t["pos"]].append((start, f"(audio read failed: {why(e)})"))
                    continue
                heard_log[t["pos"]].append((start, " ".join(heard)))
                if len(heard) < MIN_WORDS:
                    continue
                usable[t["pos"]] = usable.get(t["pos"], 0) + 1
                kept.append((start, w, heard))
                for x in scr:
                    got[x["id"]].append((recall(heard, script_words(x["lines"], start, start + w)), len(heard)))
            return True

        def row():
            # Weighted by how much was heard in each stretch.
            r = {sid: (sum(s_ * n for s_, n in v) / sum(n for _, n in v)) for sid, v in got.items()}
            for x in scr:
                r.setdefault(x["id"], 0.0)
            return r

        if not listen(wins):
            continue
        r = row()
        if more and EXTRA_LO <= max(r.values(), default=0.0) < EXTRA_HI:
            extra[t["pos"]] = round(max(r.values()), 2)
            listen(more)
            r = row()
        matrix[t["pos"]] = r
        if timing:
            for x in scr:
                # A low score: the same words timed for another release, or different words?
                if kept and r[x["id"]] < PAIR_MIN:
                    checked.add((t["pos"], x["id"]))
                    note = timing_note(r[x["id"]], best_shift(kept, x["lines"]))
                    if note:
                        tmg[(t["pos"], x["id"])] = note
    current = {x["audio"]: x["id"] for x in scr if x["script"] == "dub" and x["audio"] is not None}
    dec = decide(matrix)
    for pos in matrix:                   # nothing usable heard: no verdict for that track
        if not usable.get(pos):
            dec[pos] = ("unclear", None)
    return {"tracks": tracks, "eng": eng, "scripts": scr, "wins": wins, "matrix": matrix,
            "decided": dec, "current": current, "verdict": verdict(dec, current), "heard": heard_log,
            "timing": tmg, "checked": checked, "extra": extra, "more": more,
            "unreadable": [t["pos"] for t in unreadable], "heard_any": bool(usable)}


# ---------- the database ----------

def is_on(con):
    try:
        row = con.execute("SELECT value FROM meta WHERE key = ?", (ON_KEY,)).fetchone()
        return bool(row and json.loads(row[0]))
    except Exception:
        return False


def set_on(con, on):
    con.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (ON_KEY, json.dumps(bool(on))))


def matches(con, scope, layout):
    """{sig: {"script", "audio", "also": [pos], "score"}} for a scope and
    track layout (layout_of; file_layout for a file). Only that layout's:
    a sig's position means something only among the same tracks (without
    it, four rips of one show read each other's answers)."""
    if not layout:
        return {}
    try:
        rows = con.execute("SELECT sig, script, audio_pos, audio_also, score FROM track_matches"
                           " WHERE scope = ? AND layout = ?", (scope, layout)).fetchall()
    except Exception:
        return {}
    out = {}
    for sig, script, apos, also, score in rows:
        try:
            also = [int(x) for x in json.loads(also or "[]")]
        except (ValueError, TypeError):
            also = []
        out[sig] = {"script": script, "audio": apos, "also": also, "score": score}
    return out


def candidate_files(con):
    """[(path, rating_key, scope, mtime_ns)]: files with an English script
    read as a translation or a dub (so another language may be heard), in
    episode order within each scope."""
    return con.execute(
        "SELECT path, MIN(rating_key), COALESCE(show_key, rating_key), MAX(mtime_ns) FROM media"
        " WHERE language = 'eng' AND script IN ('translation', 'dub')"
        " GROUP BY path ORDER BY 3, MIN(season_index), MIN(episode_index), 1").fetchall()


LAYOUT_V = "v2"       # bump when layout_of changes: every file's layout is looked up again


def layout_of(streams):
    """What decides a listen, from the media server's streams: the audio
    tracks' languages and channels (audio_key) and the English (or
    untagged) subtitle tracks with their place among the subtitle tracks,
    codec, title and forced flag (what indexer.track_sig keys a match by).
    Episodes ripped the same way share it; one listen covers a show and
    layout. Not in it: audio codecs and titles, other languages'
    subtitles except as they shift the English ones' places (with every
    track's title and codec in it, one library split into 1,260
    layouts)."""
    sub, n = [], 0
    for s in streams or ():
        if str(s.get("streamType")) != "3":
            continue
        lang = I.lang_norm(s.get("languageCode") or s.get("language") or "")
        if lang in ("eng", "", "und"):
            ext = "ext" if s.get("key") else "in"
            sub.append(f"{n}:{ext}:{lang}:{s.get('codec') or ''}:{' '.join((s.get('title') or '').split())}"
                       f":{1 if s.get('forced') else 0}")
        n += 1
    return f"{LAYOUT_V} A[{audio_key(streams)}] S[" + ";".join(sub) + "]"


def layout_now(con, path, rating_key, scope, streams_fn):
    """The file's layout, looked up from the media server now if it isn't
    known (a hand label set on a file the matching pass hasn't reached:
    keyed to its own layout, not to every rip of the show). None when the
    server can't say."""
    lay = file_layout(con, path)
    if lay:
        return lay
    try:
        got = streams_fn([rating_key]) or {}
        mtime = os.stat(path).st_mtime_ns
    except Exception:
        return None
    st = got.get(str(rating_key))
    if not st:
        return None
    lay = layout_of(st)
    con.execute("INSERT OR REPLACE INTO match_layouts (path, mtime_ns, scope, layout, audio_key) VALUES (?, ?, ?, ?, ?)",
                (path, mtime, scope, lay, audio_key(st)))
    return lay


def has_english_voices(akey):
    """An English audio track in the layout: something to listen to."""
    return any(x.split(":")[0] == "eng" for x in (akey or "").split(";"))


def audio_key(streams):
    """The audio tracks' languages and channels in file order ("jpn:2;eng:6"),
    from either the media server's streams (streamType 2) or the indexer's
    (type "2", audio_language_code): a match's audio_pos means something only
    in the same audio layout. Track titles aren't in the indexer's listing,
    so they aren't part of it."""
    out = []
    for s in streams or ():
        if str(s.get("streamType", s.get("type"))) != "2":
            continue
        lang = I.lang_norm(s.get("languageCode") or s.get("audio_language_code") or s.get("language") or "")
        ch = s.get("channels", s.get("audio_channels")) or ""
        out.append(f"{lang}:{ch}")
    return ";".join(out)


def fill_layouts(con, streams_fn, files=None, batch=50, stop=None, added=None, on_todo=None):
    """Layouts for candidate files that have none (or changed since):
    the media server's streams, 50 items a call (one call per batch, so an
    empty answer is a failed call, tried again next time, and an item
    missing from a good answer is gone from the server: layout "", never
    listened to). Returns how many were added; added (a list) gets
    (path, rating_key, scope, layout) for each, so files new to a layout
    already listened to can be cleaned again with its results. on_todo(n)
    is called first when there are n files to look up (the /admin card
    says so only while it runs)."""
    files = files if files is not None else candidate_files(con)
    have = {p: m for p, m in con.execute("SELECT path, mtime_ns FROM match_layouts"
                                         " WHERE layout = '' OR layout LIKE ?", (LAYOUT_V + " %",))}
    todo = [(p, rk, sc, m) for p, rk, sc, m in files if have.get(p) != m]
    if todo and on_todo:
        on_todo(len(todo))
    n = 0
    for i in range(0, len(todo), batch):
        if stop and stop():
            break
        part = todo[i:i + batch]
        got = streams_fn([rk for _, rk, _, _ in part])
        if not got:
            continue
        rows = [(p, m, sc, layout_of(got[str(rk)]) if str(rk) in got else "", audio_key(got.get(str(rk))))
                for p, rk, sc, m in part]
        con.executemany("INSERT OR REPLACE INTO match_layouts (path, mtime_ns, scope, layout, audio_key)"
                        " VALUES (?, ?, ?, ?, ?)", rows)
        if added is not None:
            added += [(p, rk, sc, row[3]) for (p, rk, sc, _), row in zip(part, rows) if row[3]]
        n += len(rows)
    return n


def groups(con, files=None):
    """{(scope, layout): [(path, rating_key)]} of candidate files with a
    known layout, in episode order."""
    lay = {p: (sc, l, a) for p, sc, l, a in con.execute(
        "SELECT path, scope, layout, audio_key FROM match_layouts WHERE layout LIKE ?", (LAYOUT_V + " %",))}
    out = {}
    for p, rk, sc, m in (files if files is not None else candidate_files(con)):
        # No English audio track (Japanese only, say): nothing to listen to,
        # so not counted or queued.
        if p in lay and lay[p][0] == sc and has_english_voices(lay[p][2]):
            out.setdefault((sc, lay[p][1]), []).append((p, rk))
    return out


def file_layout(con, path):
    """The file's track layout (layout_of, as fill_layouts stored it), or
    None: not looked up yet, or the file has changed since (a new rip at the
    same path is another layout until it's looked up again)."""
    try:
        row = con.execute("SELECT layout, mtime_ns FROM match_layouts WHERE path = ? AND layout LIKE ?",
                          (path, LAYOUT_V + " %")).fetchone()
    except Exception:
        return None
    if not row:
        return None
    try:
        if os.stat(path).st_mtime_ns != row[1]:
            return None
    except OSError:
        pass                      # away for a moment: the stored layout stands
    return row[0]


def run_key_version(rules=None):
    return f"{RULES_VERSION if rules is None else rules}/{MODEL}"


def current_runs(con):
    """{(scope, layout): verdict} of runs that stand: today's rules and
    model, today's layouts."""
    return {(s, l): v for s, l, v in con.execute(
        "SELECT scope, layout, verdict FROM match_runs WHERE layout LIKE ? AND version = ?",
        (LAYOUT_V + " %", run_key_version()))}


ERROR = "error: "               # a listen that failed: tried once more
ERROR_AGAIN = "error again: "   # failed twice: stands until the rules, model or file change


def error_note(con, scope, layout, msg):
    """The note for a listen that failed with msg: a first failure is tried
    once more (pending), as the cause may have been a passing one; a second
    one stands."""
    row = con.execute("SELECT note, version FROM match_runs WHERE scope = ? AND layout = ?",
                      (scope, layout)).fetchone()
    again = bool(row and row[1] == run_key_version() and (row[0] or "").startswith((ERROR, ERROR_AGAIN)))
    return (ERROR_AGAIN if again else ERROR) + msg


def retry_runs(con):
    """{(scope, layout)} whose listen failed once: listened to again."""
    return set(con.execute("SELECT scope, layout FROM match_runs WHERE version = ? AND note LIKE ?",
                           (run_key_version(), ERROR + "%")).fetchall())


def pending(con):
    """[(scope, layout, [(path, rating_key)])] not yet listened to with these
    rules and this model (or failed once), in scope order."""
    done = set(current_runs(con)) - retry_runs(con)
    # Candidate order (show, season, episode): a show's main layout first.
    return [(s, l, fs) for (s, l), fs in groups(con).items() if (s, l) not in done]


def record(con, scope, layout, verdict_, rows, model, path=None, note=None, clear=(), audio=None):
    """A run's outcome. rows: {sig: ("dub", [pos...], score) | ("translation",
    [], score)} for this track layout. clear: the listened file's subtitle
    sigs; their old rows not in rows go (a re-listen that ends unclear
    leaves the rules, not an old match). Other layouts' rows are kept.
    audio: {audio_pos: ("pair" | "none", score)}, each English audio track's
    own result; given (even empty), it replaces this layout's. Returns True
    when the scope's matches (or audio results) for this layout changed."""
    before = matches(con, scope, layout)
    a_before = audio_verdicts(con, scope, layout)
    now = time.time()
    con.execute("BEGIN")
    try:
        # Runs of layouts from an older layout_of are never read again.
        con.execute("DELETE FROM match_runs WHERE scope = ? AND layout NOT LIKE ?", (scope, LAYOUT_V + " %"))
        if audio is not None:
            con.execute("DELETE FROM audio_matches WHERE scope = ? AND layout = ?", (scope, layout))
            for pos, (v, sc) in audio.items():
                con.execute("INSERT INTO audio_matches (scope, layout, audio_pos, verdict, score, run_at)"
                            " VALUES (?, ?, ?, ?, ?, ?)", (scope, layout, int(pos), v,
                                                           round(sc, 3) if sc is not None else None, now))
        for sig in set(clear) - set(rows):
            con.execute("DELETE FROM track_matches WHERE scope = ? AND layout = ? AND sig = ?", (scope, layout, sig))
        _record(con, scope, layout, verdict_, rows, model, path, note, now)
        con.execute("COMMIT")
    except Exception:
        if con.in_transaction:          # a full disk can end it first
            con.execute("ROLLBACK")
        raise
    after = matches(con, scope, layout)
    strip = lambda d: {k: (v["script"], v["audio"], tuple(v["also"])) for k, v in d.items()}
    return strip(before) != strip(after) or a_before != audio_verdicts(con, scope, layout)


def audio_verdicts(con, scope, layout):
    """{audio_pos: "pair" | "none" | "unreadable"} for a scope and track layout."""
    if not layout:
        return {}
    try:
        return {p: v for p, v in con.execute("SELECT audio_pos, verdict FROM audio_matches"
                                             " WHERE scope = ? AND layout = ?", (scope, layout))}
    except Exception:
        return {}


def audio_outcome(res):
    """{audio_pos: ("pair" | "none", best score)} from check_file's result:
    each heard English audio track's own result (unclear and unheard ones
    left out)."""
    out = {}
    for a, (k, _) in res["decided"].items():
        if k in ("pair", "none") and a in res["matrix"]:
            out[a] = (k, max(res["matrix"][a].values(), default=0.0))
    for a in res.get("unreadable") or ():      # couldn't be decoded: said so, for the rules (ingest.choose)
        out.setdefault(a, ("unreadable", None))
    return out


def _record(con, scope, layout, verdict_, rows, model, path, note, now):
    for sig, (script, pos, score) in rows.items():
        con.execute("INSERT OR REPLACE INTO track_matches (scope, layout, sig, script, audio_pos, audio_also, score,"
                    " model, run_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (scope, layout, sig, script, pos[0] if pos else None, json.dumps(pos[1:]) if len(pos) > 1 else None,
                     round(score, 3) if score is not None else None, model, now))
    con.execute("INSERT OR REPLACE INTO match_runs (scope, layout, verdict, version, model, path, note, run_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (scope, layout, verdict_, run_key_version(), model, path, note, now))


def outcome(res, sig_of):
    """(verdict, rows) from check_file's result. sig_of: {media id: track
    sig} for the file. verdict: paired | translation | unclear."""
    sids = [x["id"] for x in res["scripts"]]
    per = script_rows(res["decided"], res["matrix"], sids)
    if res.get("unreadable"):
        # An English track left unheard (ffmpeg can't decode it, or the read
        # hung) might be any unpaired script's voices: no translation verdict.
        per = {k: v for k, v in per.items() if v[0] == "dub"}
    rows = {}
    for sid, (script, pos) in per.items():
        sig = sig_of.get(sid)
        if not sig:
            continue
        score = max((res["matrix"][a].get(sid, 0.0) for a in pos), default=None) if pos else \
            max((row.get(sid, 0.0) for row in res["matrix"].values()), default=None)
        rows[sig] = (script, pos, score)
    if any(s == "dub" for s, _, _ in rows.values()):
        v = "paired"
    elif rows:
        v = "translation"
    else:
        v = "unclear"
    return v, rows


VERDICTS = ("paired", "translation", "unclear", "unreadable", "skipped")


def view(con):
    """/admin: progress, counts, disagreements with hand labels."""
    try:
        cand = candidate_files(con)
        gs = groups(con, cand)
        runs = current_runs(con)
        laid = {p for (p,) in con.execute("SELECT path FROM match_layouts WHERE layout = '' OR layout LIKE ?",
                                          (LAYOUT_V + " %",))}
        unknown = sum(1 for p, *_ in cand if p not in laid)
    except Exception:
        return {"total": 0, "checked": 0, "counts": {}, "files": {}, "titles": 0, "titles_done": 0,
                "disagree": [], "layouts_pending": 0, "problems": []}
    counts = Counter(runs.get(k) for k in gs if k in runs)
    # What the card says: shows and movies, and the episodes and movies each
    # verdict covers. Layouts stay internal: the time left is worked out per
    # layout (total, checked).
    files = Counter()
    for k, fs in gs.items():
        if k in runs:
            files[runs[k]] += len(fs)
    titles = {sc for sc, _ in gs}
    open_ = {k[0] for k in gs if k not in runs}
    return {"total": len(gs), "checked": sum(counts.values()),
            "counts": {v: counts.get(v, 0) for v in VERDICTS},
            "files": {v: files.get(v, 0) for v in VERDICTS},
            "titles": len(titles), "titles_done": len(titles - open_),
            "layouts_pending": unknown, "disagree": disagreements(con),
            "problems": problems(con, gs, runs)}


def _reason(verdict, path, note):
    """A listen's Unclear or Can't read, in plain words."""
    note = (note or "").strip()
    if note.startswith(ERROR_AGAIN):
        return "Listening failed twice: " + note[len(ERROR_AGAIN):]
    if note.startswith(ERROR):
        return "Listening failed, tried once more: " + note[len(ERROR):]
    if verdict == "unclear" and path:
        return "Close call: no script clearly matched the audio"
    if not note:
        return "Audio can't be read" if verdict == "unreadable" else "No clear result"
    return note[:1].upper() + note[1:]


def problems(con, gs, runs, limit=200):
    """Unclear and Can't read listens, for /admin: [{verdict, title,
    rating_key, file, files, reason}], one per show or movie and layout,
    by title. file: the file listened to (else the layout's first)."""
    keys = [k for k in gs if runs.get(k) in ("unclear", "unreadable")]
    if not keys:
        return []
    info = {(sc, l): (p, n) for sc, l, p, n in con.execute(
        "SELECT scope, layout, path, note FROM match_runs WHERE version = ? AND verdict IN ('unclear', 'unreadable')",
        (run_key_version(),))}
    out = []
    for k in keys:
        path, note = info.get(k, (None, None))
        fs = gs[k]
        rk = next((r for p, r in fs if p == path), fs[0][1])
        out.append({"verdict": runs[k], "title": scope_title(con, k[0]), "rating_key": rk,
                    "file": os.path.basename(path or fs[0][0]), "files": len(fs),
                    "reason": _reason(runs[k], path, note)})
    out.sort(key=lambda x: (x["verdict"], (x["title"] or "").lower()))
    return out[:limit]


def disagreements(con, limit=50):
    """Hand labels that say otherwise than a match: [{scope, title, sig,
    label, match}]. Listed on /admin; nothing is decided from them."""
    try:
        rows = con.execute(
            "SELECT m.scope, m.sig, m.script, m.audio_pos, l.script, l.audio_pos FROM track_matches m"
            " JOIN track_labels l ON l.scope = m.scope AND l.sig = m.sig AND l.layout IN (m.layout, '')"
            " WHERE l.script != m.script OR (m.script = 'dub' AND COALESCE(l.audio_pos, -1) != COALESCE(m.audio_pos, -1))"
            " ORDER BY m.scope LIMIT ?", (limit,)).fetchall()
    except Exception:
        return []
    out = []
    for scope, sig, ms, mpos, ls, lpos in rows:
        out.append({"scope": scope, "title": scope_title(con, scope), "track": track_words(sig),
                    "label": _say(ls, lpos), "match": _say(ms, mpos)})
    return out


def scope_title(con, scope):
    row = con.execute("SELECT COALESCE(show_title, title) FROM files WHERE show_key = ? AND show_title IS NOT NULL LIMIT 1",
                      (scope,)).fetchone()
    if row and row[0]:
        return row[0]
    row = con.execute("SELECT f.title FROM files f JOIN media m ON m.path = f.path WHERE m.rating_key = ? LIMIT 1",
                      (scope,)).fetchone()
    return (row and row[0]) or scope


def track_words(sig):
    """A track sig ("3|pgs|eng|SDH") in words: "Subtitles 4 · SDH"."""
    where, codec, lang, title = (sig.split("|", 3) + ["", "", "", ""])[:4]
    if where.startswith("ext"):
        n = f"sidecar {int(where[3:] or 0) + 1}"
    else:
        n = str(int(where) + 1) if where.isdigit() else where
    return " · ".join(x for x in (f"track {n}", (lang or "").upper(), codec.upper(), title) if x)


def _say(script, pos):
    if script == "dub":
        return f"dub script, audio {pos + 1}" if pos is not None else "dub script"
    return script
