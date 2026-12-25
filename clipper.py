"""clipper.py - Media Clips core, shared by the CLI (clip.py) and the API (app.py).

    item = inspect(row_id, rating_key)    # Tautulli + ffprobe; unclippable flag, no encode
    p = plan(item, start, end, ...)       # tracks, naming, validation
    final, warnings = encode(p, on_progress)

Errors are raised as ClipError with a plain message instead of
exiting, so the API can show them.
"""
import json
import logging
import math
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from types import SimpleNamespace

import attribution as A
import encoders as E
import settings as S
from naming import DEFAULT_TEMPLATE, clip_filename, title_folder, title_slug

TAUTULLI_URL = os.environ.get("TAUTULLI_URL", "http://tautulli:8181")
TAUTULLI_API_KEY = os.environ.get("TAUTULLI_API_KEY", "")
# The server owner's Plex account ID (Tautulli's user ID for it is the same
# number): the one account with /admin, the vault and no limits by default.
OWNER_PLEX_ID = os.environ.get("OWNER_PLEX_ID", "").strip()
PLEX_URL = os.environ.get("PLEX_URL", "").rstrip("/")
PLEX_TOKEN = os.environ.get("PLEX_TOKEN", "")
OUTPUT_CODEC = os.environ.get("OUTPUT_CODEC", "h264").lower()
SHARE_CODEC = os.environ.get("SHARE_CODEC", "h264").lower()
# Quality and max clip length are admin settings (settings.py), read live.

CLIPS = "/clips"
SHARE = "/share"
VAULT_STAGING = os.path.join(CLIPS, ".media-clips-staging")


def vault_on():
    """The vault is optional: on when a folder is mounted at /clips. Not
    mounted, Keep in vault is hidden and the app still starts (a mounted
    folder the app can't write to still stops it at start)."""
    return os.path.isdir(CLIPS)
SHARE_STAGING = os.path.join(SHARE, ".staging")


def _roots(paths):
    """Folders as allowlist entries: absolute, resolved, with a trailing
    slash. "/" alone would allow every file, so it's ignored, and so is
    anything relative (a Windows media server's "D:\\Movies")."""
    out = []
    for p in paths:
        p = (p or "").strip()
        if p.startswith("/"):
            p = os.path.realpath(p).rstrip("/")
            if p:
                out.append(p + "/")
    return tuple(dict.fromkeys(out))


# Library folders inside the container that may be clipped (the path
# allowlist, check_source): every folder of the media server's movie and
# show libraries, as the server sees them (the container mounts them at the
# same paths), from media_roots(). MEDIA_ROOTS (colon-separated) replaces
# that list when set.
MEDIA_ROOTS = _roots(os.environ.get("MEDIA_ROOTS", "").split(":"))
ROOTS_TTL = 600             # s: the library folders are read again after this
ROOTS_RETRY = 60            # s: after a failed read
_lib_roots = {"at": 0.0, "roots": None, "err": None}
_roots_lock = threading.Lock()
_SYSTEM_DIRS = ("/proc", "/sys", "/dev", "/etc", "/usr", "/bin", "/sbin", "/lib", "/boot", "/root", "/run")


def _app_dirs():
    """Folders a library folder must never be, sit inside or hold: the app's
    own data and code, and the system's. A media server reporting one (by
    mistake or not) would otherwise open them to ffmpeg."""
    own = (S.CONFIG_DIR, SHARE, CLIPS, tempfile.gettempdir(), os.path.dirname(os.path.abspath(__file__)))
    return tuple(dict.fromkeys(os.path.realpath(d).rstrip("/") + "/" for d in (*own, *_SYSTEM_DIRS) if d))


def _app_overlap(root):
    """True when the allowlist entry root is, holds or sits in an app or system folder."""
    return any(root.startswith(d) or d.startswith(root) for d in _app_dirs())
# The video encoder (Quick Sync, the CPU, ...) is picked by encoders.py from
# /admin's Hardware acceleration and Encoder settings.
CODECS = ("h264", "hevc")
CODEC_ALIASES = {"dca": "dts"}   # Plex name -> ffprobe name
SUB_EXT = {"srt": ".srt", "subrip": ".srt", "ass": ".ass", "ssa": ".ass",
           "vtt": ".vtt", "webvtt": ".vtt"}
TEXT_SUBS = {"ass", "ssa", "srt", "subrip", "mov_text", "webvtt", "vtt"}
CC_IN_VIDEO = {"eia_608", "eia_708", "cea_608", "cea_708", "cc_dec"}   # captions inside the video stream
IMAGE_SUBS = {"pgs", "hdmv_pgs_subtitle", "vobsub", "dvd_subtitle", "dvdsub"}
HDR_TRANSFERS = {"smpte2084", "arib-std-b67"}   # PQ (HDR10, Dolby Vision base), HLG
# Output size caps. Each is a 16:9 box (≤720p = fits in 1280x720), so a
# scope film gets the same width as a 16:9 one and is never upscaled.
HEIGHTS = {480: 854, 720: 1280, 1080: 1920, 2160: 3840}
DEFAULT_HEIGHT = 1080
# Video preview (Clip screen, Preview): a small disposable render, never an
# export size, so it isn't in HEIGHTS (the resolution picker and limits).
PREVIEW_HEIGHT = 360
# Constant QP for hardware previews (preview_codec_args); hwtest.py --preview-q overrides.
PREVIEW_QP = {"qsv": 24, "vaapi": 30}
_BOX = {**HEIGHTS, PREVIEW_HEIGHT: 640}
# Empty: the export encoder's H.264 (encoders.preview_encoder); set only to
# force one (test setups: libvpx-vp9).
PREVIEW_ENCODER = os.environ.get("PREVIEW_ENCODER", "")

# Software tone-map to SDR BT.709, not vpp_qsv (whose picture came out dim
# on an HDR test file). Runs on the CPU, so it chains with subtitle burn-in.
TONEMAP = ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
           "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p")

# GPU decode (/admin Video decoding). The GPU decodes and shrinks the
# picture to the output size (VA-API, on Intel the same Quick Sync hardware
# the encoder uses), the small frame is downloaded, and everything after it
# runs as with CPU decode: the CPU hable tone-map, subtitles, attribution.
# Same look; on a 4K HDR film, decoding 20 s took 1.3 s and ~1% of the CPU
# on the GPU (an Intel UHD 770) against 4.3 s with every core busy in software.
# Formats from vainfo on a UHD 770: 8-bit 4:2:0 for all six, 10-bit
# 4:2:0 for HEVC, AV1 and VP9. Not 10-bit H.264 (Hi10P anime), not 4:2:2 or
# 4:4:4: those decode on the CPU without trying the GPU first.
RENDER_NODE = os.environ.get("RENDER_NODE", "/dev/dri/renderD128")
HW_CODECS = {"hevc", "h264", "av1", "vp9", "mpeg2video", "vc1"}
HW_PIX = {"yuv420p": "nv12", "yuvj420p": "nv12", "yuv420p10le": "p010"}
HW_10BIT = {"hevc", "av1", "vp9"}


# Encodes run at the lowest CPU priority and, where ionice exists, idle I/O:
# a Plex transcode or a stream's reads win.
LOW_PRIORITY = ["nice", "-n", "19"] + (["ionice", "-c", "3"] if shutil.which("ionice") else [])


class ClipError(Exception):
    """A problem worth showing the user as-is. status is the HTTP
    code the API answers with: 400 for bad input, 502 when Tautulli or
    Plex fails."""
    def __init__(self, msg, status=400, public=None):
        super().__init__(msg)
        self.status = status
        self.public = public        # what anyone but the admin sees, when set


class RootsUnknown(ClipError):
    """The media server's library folders couldn't be read and none are known
    yet: a passing outage, not the file's fault."""


class TautulliError(ClipError):
    """Tautulli missing, unreachable or misconfigured (the app can't run
    without it). The message says what's wrong and
    which .env line to check; users only see `public`. reason: unset,
    unreachable, not_tautulli, bad_key, bad_user, failed."""
    def __init__(self, msg, reason, status=502):
        super().__init__(msg, status=status, public="Play history unavailable")
        self.reason = reason


# ---------- outside services ----------

def tautulli(cmd, **params):
    if not TAUTULLI_API_KEY or not TAUTULLI_URL:
        raise TautulliError("Tautulli isn't set up. TAUTULLI_URL and TAUTULLI_API_KEY are both needed in media-clips.env.",
                            "unset", status=503)
    q = urllib.parse.urlencode({"apikey": TAUTULLI_API_KEY, "cmd": cmd, **params})
    try:
        with urllib.request.urlopen(f"{TAUTULLI_URL}/api/v2?{q}", timeout=20) as r:
            resp = json.load(r)["response"]
    except urllib.error.HTTPError as e:
        # Tautulli answers every API error with a 4xx and its usual JSON
        # body (400 for a failed command, 401 for a wrong key), so the body
        # is read before blaming the address: only a reply that isn't
        # Tautulli's means TAUTULLI_URL is wrong.
        resp = _tautulli_body(e)
        if resp is None:
            raise TautulliError(f"No Tautulli API at {TAUTULLI_URL} (HTTP {e.code}). Check TAUTULLI_URL in media-clips.env.",
                                "not_tautulli") from e
    except OSError as e:
        why = "no reply in 20 s" if isinstance(getattr(e, "reason", e), TimeoutError) or isinstance(e, TimeoutError) \
            else str(getattr(e, "reason", e))
        raise TautulliError(f"Can't reach Tautulli at {TAUTULLI_URL} ({why}). Check it's running and TAUTULLI_URL in media-clips.env.",
                            "unreachable") from e
    except (ValueError, KeyError, TypeError) as e:
        raise TautulliError(f"{TAUTULLI_URL} isn't answering as Tautulli. Check TAUTULLI_URL in media-clips.env.",
                            "not_tautulli") from e
    if resp.get("result") != "success":
        m = str(resp.get("message") or "")
        if "apikey" in m.lower().replace(" ", ""):
            raise TautulliError("Tautulli refused the API key. Check TAUTULLI_API_KEY in media-clips.env.", "bad_key")
        if cmd == "get_metadata" and "unable to retrieve metadata" in m.lower():
            return {}       # no such item on the media server: the callers' "not found"
        raise TautulliError(f"Tautulli {cmd} failed: {m}", "failed")
    return resp["data"]


def _tautulli_body(err):
    """The "response" object of an HTTP error from Tautulli's API, or None
    when the body isn't Tautulli's JSON (another service at that address)."""
    try:
        resp = json.loads(err.read(65536))["response"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return resp if isinstance(resp, dict) and "result" in resp else None


def _not_in_library(rating_key):
    """The Clip screen's "not found": the item was removed or replaced (a new
    rip gets a new item), unless the media server itself is away, which
    makes every item read as missing."""
    try:
        up = bool((tautulli("server_status") or {}).get("connected"))
    except TautulliError:
        up = False
    if not up:
        return ClipError(f"Media server not connected to Tautulli (item {rating_key})", status=502,
                         public="Media server unavailable")
    return ClipError(f"No longer in the library (item {rating_key})", status=404,
                     public="No longer in the library")


def tautulli_check():
    """The setup as a whole, for /admin and the startup log: reachable,
    the key accepted, and OWNER_PLEX_ID one of its users. None when
    all is well, else the TautulliError."""
    try:
        users = tautulli("get_users")
    except TautulliError as e:
        return e
    if not OWNER_PLEX_ID:
        return TautulliError("OWNER_PLEX_ID is missing in media-clips.env (the server owner's Plex account ID).", "unset")
    if not any(str(u.get("user_id")) == str(OWNER_PLEX_ID) for u in users or []):
        return TautulliError(f"OWNER_PLEX_ID {OWNER_PLEX_ID} isn't one of Tautulli's users. Check it in media-clips.env.",
                             "bad_user")
    return None


# Old Windows code pages by subtitle language: a sidecar that isn't UTF-8 is
# almost always one of these, and the track's language says which. Anything
# not listed: Western European (cp1252), which covers English and most of
# Western Europe.
_CODEPAGES = {
    "cp1250": ("pol", "pl", "hrv", "hr", "scr", "slv", "sl", "ron", "rum", "ro", "hun", "hu", "ces", "cze",
               "cs", "slk", "slo", "sk", "bos", "bs", "sqi", "alb", "sq"),
    "cp1251": ("rus", "ru", "bul", "bg", "ukr", "uk", "srp", "scc", "sr", "mkd", "mac", "mk", "bel", "be"),
    "cp1253": ("ell", "gre", "el"),
    "cp1254": ("tur", "tr", "aze", "az"),
    "cp1255": ("heb", "he"),
    "cp1256": ("ara", "ar", "fas", "per", "fa", "urd", "ur"),
    "cp1257": ("lit", "lt", "lav", "lv", "est", "et"),
    "cp1258": ("vie", "vi"),
    "cp874": ("tha", "th"),
    "cp932": ("jpn", "ja"),
    "cp936": ("zho", "chi", "zh", "zh-cn", "zh-hans", "zh-sg"),
    "cp950": ("zh-tw", "zh-hk", "zh-hant", "zh-mo"),
    "cp949": ("kor", "ko"),
}
_CODEPAGE = {code: cp for cp, codes in _CODEPAGES.items() for code in codes}
# Written in either alphabet: picked from the bytes, below.
_EITHER_SCRIPT = {"srp", "scc", "sr", "bos", "bs"}


def _codepage(data, lang):
    """The old code page for a language tag: "ru", "rus", "ru-RU" and "pt_BR"
    all count (only Chinese keeps its region, which picks the script)."""
    tag = (lang or "").strip().lower().replace("_", "-")
    base = tag.split("-")[0]
    if base in _EITHER_SCRIPT:
        # Cyrillic words are all high bytes; Latin Serbian or Bosnian is
        # mostly ASCII with the odd č or š.
        high = sum(b >= 0x80 for b in data)
        latin = sum(65 <= b <= 90 or 97 <= b <= 122 for b in data)
        return "cp1251" if high > latin else "cp1250"
    return _CODEPAGE.get(tag) or _CODEPAGE.get(base, "cp1252")


def to_utf8(data, lang=None):
    """Subtitle file bytes as UTF-8, so libass, the index's reader and GIF
    captions read every line. ffmpeg reads text subtitles as UTF-8 only:
    a cp1252 file loses every line with an accent, curly quote or ellipsis,
    silently (35 such sidecars in one real library). UTF-8 (with
    or without a BOM) and UTF-16 with a BOM are recognised; anything else is
    read as the language's old Windows code page. Returns (bytes, the
    encoding it was read as)."""
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:], "utf-8-sig"
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16").encode("utf-8"), "utf-16"
        except UnicodeDecodeError:
            pass
    try:
        data.decode("utf-8")
        return data, "utf-8"
    except UnicodeDecodeError:
        pass
    cp = _codepage(data, lang)
    return data.decode(cp, errors="replace").encode("utf-8"), cp


def fetch_plex_stream(stream_id, dest, timeout=20, lang=None):
    """External subtitles have no readable path; Plex serves the file
    itself at /library/streams/{id}, exactly as it's stored. Written to
    dest as UTF-8 (to_utf8, by the track's language); the library's own
    file is never changed."""
    if not (PLEX_URL and PLEX_TOKEN):
        raise ClipError("PLEX_URL and PLEX_TOKEN are needed for external subtitles")
    req = urllib.request.Request(f"{PLEX_URL}/library/streams/{stream_id}",
                                 headers={"X-Plex-Token": PLEX_TOKEN})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read()
    except OSError as e:
        raise ClipError(f"couldn't download subtitle stream {stream_id} from Plex: {e}",
                        status=502) from e
    data, enc = to_utf8(data, lang)
    if enc not in ("utf-8", "utf-8-sig"):
        logging.getLogger("uvicorn.error").info("subtitle stream %s read as %s (not UTF-8)", stream_id, enc)
    with open(dest, "wb") as f:
        f.write(data)
    return os.path.getsize(dest)


# ---------- small helpers ----------

def parse_time(s):
    """'14:10' -> 850, '1:02:03' -> 3723, '850' -> 850."""
    s = str(s)
    if not re.fullmatch(r"\d+(:\d{1,2}){0,2}", s):
        raise ClipError(f"bad time {s!r}; use 14:10, 1:02:03 or seconds")
    secs = 0
    for part in s.split(":"):
        secs = secs * 60 + int(part)
    return secs


def hms(secs, sep=":"):
    """Whole seconds only (filenames): a tenth is dropped, not rounded up."""
    secs = int(secs)
    return f"{secs // 3600:02d}{sep}{secs % 3600 // 60:02d}{sep}{secs % 60:02d}"


def msecs(secs):
    """Seconds to the millisecond: Start and End are tenths from a drag, or
    exact from a snap point (a shot cut or a line's edge)."""
    return round(float(secs), 3)


def short_time(secs):
    """14:10 under an hour, 1:02:03 at or over (matches the UI fields);
    14:10.5 when a tenth is set."""
    t = round(float(secs) * 10)
    w, d = t // 10, t % 10
    h, m, s = w // 3600, w % 3600 // 60, w % 60
    out = f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
    return f"{out}.{d}" if d else out


def ff_secs(x):
    """A time for an ffmpeg argument: 850, 850.5 (no float noise)."""
    return f"{x:.3f}".rstrip("0").rstrip(".")


def unique_path(path):
    """Append _2, _3 instead of overwriting."""
    base, ext = os.path.splitext(path)
    n, out = 1, path
    while os.path.exists(out):
        n += 1
        out = f"{base}_{n}{ext}"
    return out


def library_folders():
    """[(library title, folder)] for every folder of the media server's
    movie and show libraries, as the server sees them. Raises OSError or
    ValueError when the server can't be read."""
    req = urllib.request.Request(f"{PLEX_URL}/library/sections",
                                 headers={"X-Plex-Token": PLEX_TOKEN, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        dirs = (json.load(r).get("MediaContainer") or {}).get("Directory") or []
    return [(str(d.get("title") or ""), str(loc["path"])) for d in dirs if d.get("type") in ("movie", "show")
            for loc in d.get("Location") or [] if loc.get("path")]


def media_roots():
    """The path allowlist: MEDIA_ROOTS when set, else the library folders
    (library_folders) minus any that overlap the app's or the system's own
    folders, read again every ROOTS_TTL. A failed read keeps the last list;
    with none yet it raises RootsUnknown, so nothing is allowed until the
    media server answers (nothing opens without it anyway). While one
    thread reads, the others keep using the last list."""
    if MEDIA_ROOTS:
        return MEDIA_ROOTS
    roots = _lib_roots["roots"]
    if roots is not None and time.time() - _lib_roots["at"] < ROOTS_TTL:
        return roots
    if not _roots_lock.acquire(blocking=roots is None):
        return roots
    try:
        now, roots = time.time(), _lib_roots["roots"]
        if roots is not None and now - _lib_roots["at"] < ROOTS_TTL:
            return roots
        if roots is None and _lib_roots["err"] and now - _lib_roots["at"] < ROOTS_RETRY:
            raise _lib_roots["err"]
        try:
            got = tuple(r for r in _roots(p for _, p in library_folders()) if not _app_overlap(r))
        except Exception as e:      # unreachable, an HTTP or JSON error, a reply of the wrong shape
            if roots is not None:
                _lib_roots["at"] = now - ROOTS_TTL + ROOTS_RETRY
                return roots
            err = RootsUnknown(f"Can't read the media server's library folders ({e})", status=502,
                               public="Media server unavailable")
            _lib_roots.update(at=now, err=err)
            raise err from e
        _lib_roots.update(at=now, roots=got, err=None)
        return got
    finally:
        _roots_lock.release()


def unmounted_folders():
    """[(library title, folder, why)] for library folders this container
    can't clip from: one of the app's own folders, not mounted at the
    server's path, or (with MEDIA_ROOTS set) outside it. Raises like
    library_folders."""
    out = []
    for title, folder in library_folders():
        real = _roots([folder])
        if real and not MEDIA_ROOTS and _app_overlap(real[0]):
            out.append((title, folder, "an app or system folder"))
        elif not real or not os.path.isdir(real[0]):
            out.append((title, folder, "not mounted"))
        elif MEDIA_ROOTS and not real[0].startswith(MEDIA_ROOTS):
            out.append((title, folder, "outside MEDIA_ROOTS"))
    return out


def _unmounted_root(src):
    """The library folder src is in, when that folder is missing or empty
    (its drive or volume isn't mounted); else None."""
    root = max((r for r in media_roots() if src.startswith(r)), key=len, default="").rstrip("/")
    try:
        return None if not root or os.listdir(root) else root
    except OSError:
        return root


def check_source(path):
    """Path allowlist: only files under the media roots, resolved through
    symlinks and '..' first, ever reach ffmpeg."""
    src = os.path.realpath(path)
    if not src.startswith(media_roots()):
        raise ClipError(f"path outside media roots: {src}", status=403)
    if not os.path.isfile(src):
        folder = _unmounted_root(src)
        if folder:
            raise ClipError(f"Library folder not mounted: {folder}", status=404, public="Library folder not mounted")
        raise ClipError(f"file not found (removed or upgraded?): {src}", status=404)
    return src


# ---------- probing ----------

def pick_version(media_info, recorded_res):
    if len(media_info) > 1 and recorded_res:
        for m in media_info:
            if m.get("video_full_resolution") == recorded_res:
                return m, None
        return media_info[0], f"no version matched {recorded_res}; using the first"
    return media_info[0], None


PROBE_TIMEOUT = 30          # s: a probe that takes longer is a stuck mount or a broken file
_audio_probes = {}          # (path, size, mtime) -> the streams' JSON text


def ffprobe_audio(path):
    """The file's audio streams, probed once per version of the file: the
    Clip screen's open and its export ask more than once (pick_audio, then
    audio_tracks), and each probe is a fresh ffprobe."""
    try:
        st = os.stat(path)
        key = (path, st.st_size, st.st_mtime_ns)
    except OSError:
        key = None
    out = _audio_probes.get(key) if key else None
    if out is None:
        try:
            # Every stream's header (audio and subtitles, one ffprobe):
            # subtitle titles for the picker come from here (sub_titles).
            out = subprocess.run(
                ["ffprobe", "-v", "error",
                 "-show_entries", "stream=index,codec_type,codec_name,channels,channel_layout:stream_tags=language,title"
                                  ":stream_disposition=comment,visual_impaired,descriptions",
                 "-of", "json", path],
                capture_output=True, text=True, errors="replace", check=True, timeout=PROBE_TIMEOUT).stdout
        except subprocess.TimeoutExpired as e:
            raise ClipError(f"reading the file's audio tracks took over {PROBE_TIMEOUT} s", status=502) from e
        if key:
            if len(_audio_probes) >= 64:
                _audio_probes.pop(next(iter(_audio_probes)))
            _audio_probes[key] = out
    streams = json.loads(out).get("streams", [])     # parsed each time: callers get their own copy
    return [t for t in streams if t.get("codec_type", "audio") == "audio"]


def sub_titles(path):
    """The internal subtitle tracks' titles from the file's own headers, by
    0:s:N (the same cached probe as ffprobe_audio). The media server's
    track listing carries none (a PGS track titled "Full Subs (Official
    Subs)" in the file has no title in the listing). [] when unreadable."""
    try:
        ffprobe_audio(path)
        st = os.stat(path)
        out = _audio_probes.get((path, st.st_size, st.st_mtime_ns))
    except (OSError, ClipError, subprocess.CalledProcessError):
        return []
    if not out:
        return []
    return [(t.get("tags") or {}).get("title") or "" for t in json.loads(out).get("streams", [])
            if t.get("codec_type") == "subtitle"]


def titled_subs(tracks, path):
    """subtitle_tracks() with each internal track's title from the file
    when the listing has none (the Clip screen's pickers)."""
    if not path or all(t.get("title") or t.get("external") for t in tracks):
        return tracks
    names = sub_titles(path)
    return [dict(t, title=names[t["pos"]]) if not t.get("title") and t.get("pos") is not None
            and t["pos"] < len(names) and names[t["pos"]] else t for t in tracks]


# ---------- audio: dialogue-weighted downmix and loudness ----------
# Film mixes sit around -24 to -27 LUFS and ffmpeg's plain -ac 2 downmix
# lowers the centre channel, where dialogue is, so clips would play quiet next
# to phone content (~-14 to -16). Exports and Listen both: keep the centre
# near full level with the surrounds lower, then one linear gain to the
# admin's target (measured first) under a peak ceiling. No compressor or
# dynamic normalizer: those give the squashed, blaring sound.

# Surround channels per side, by ffprobe's channel_layout name. Unknown
# layouts fall back to ffmpeg's own -ac 2 downmix.
_SURROUND = {
    "5.0": ("BL", "BR"), "5.1": ("BL", "BR"), "5.0(side)": ("SL", "SR"), "5.1(side)": ("SL", "SR"),
    "6.1": ("SL", "SR", "BC"), "6.1(back)": ("BL", "BR", "BC"),
    "7.1": ("BL", "BR", "SL", "SR"), "7.1(wide)": ("BL", "BR", "FLC", "FRC"), "7.1(wide-side)": ("SL", "SR", "FLC", "FRC"),
    "quad": ("BL", "BR"), "quad(side)": ("SL", "SR"),
}
PEAK_CEILING_DB = -1.5
MAX_GAIN_DB = 20.0          # never lift near-silence by more than this
MEASURE_MAX = 60            # seconds measured at most: the range is read from disk, a slow remux slice
                            # would hold the export (and Listen) back; a minute speaks for the clip


def downmix_filter(layout, channels):
    """Stereo from the chosen track: a pan that keeps the centre at full
    level (fronts at 0.707, surrounds at 0.5) for surround layouts; plain
    stereo conversion otherwise. Returns (filter, label)."""
    sur = _SURROUND.get((layout or "").strip())
    if sur:
        left = [x for x in sur if x.endswith("L") and x != "FLC"] + (["FLC"] if "FLC" in sur else [])
        right = [x for x in sur if x.endswith("R") and x != "FRC"] + (["FRC"] if "FRC" in sur else [])
        bc = "+0.35*BC" if "BC" in sur else ""
        fc = "FC+" if layout not in ("quad", "quad(side)") else ""
        l = f"{fc}0.707*FL" + "".join(f"+0.5*{x}" for x in left) + bc
        r = f"{fc}0.707*FR" + "".join(f"+0.5*{x}" for x in right) + bc
        # Float samples first: lossless decoders (TrueHD, DTS-HD MA, FLAC,
        # PCM) give whole-number samples, and the pan's ~2.2x sum would clip
        # before the gain brings it down (-ac 2 normalises its mix; pan doesn't).
        return f"aformat=sample_fmts=fltp,pan=stereo|FL={l}|FR={r}", "dialogue downmix"
    return "aformat=sample_fmts=fltp:channel_layouts=stereo", "stereo"


def track_layout(path, a_idx):
    """(channel_layout, channels) of audio track a_idx, or ("", 0)."""
    try:
        t = ffprobe_audio(path)[int(a_idx)]
        return t.get("channel_layout") or "", int(t.get("channels") or 0)
    except (subprocess.CalledProcessError, IndexError, ValueError, OSError):
        return "", 0


def measure_loudness(path, a_idx, start, end, downmix, timeout=60):
    """Integrated loudness (LUFS) and true peak (dBTP) of the range after
    the downmix, or None. Audio only (video and subtitles discarded at the
    demuxer) with ebur128, which runs at the source rate (loudnorm's
    192 kHz resampling makes the pass ~6x slower): ~0.5 s for 10 s of 5.1."""
    try:
        r = subprocess.run(["nice", "-n", "5", "ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-loglevel", "info",
                            "-vn", "-sn", "-dn", "-ss", ff_secs(start), "-t", ff_secs(min(end - start, MEASURE_MAX)), "-i", path,
                            "-map", f"0:a:{int(a_idx)}",
                            "-af", f"{downmix},ebur128=peak=true:framelog=verbose", "-f", "null", "-"],
                           capture_output=True, text=True, errors="replace", timeout=timeout)
        summary = r.stderr[r.stderr.rindex("Summary:"):]
        i = float(re.search(r"I:\s+(-?inf|-?[\d.]+) LUFS", summary).group(1))
        tp = float(re.search(r"Peak:\s+(-?inf|-?[\d.]+) dBFS", summary).group(1))
    except (OSError, ValueError, AttributeError, subprocess.TimeoutExpired):
        return None
    if not (math.isfinite(i) and math.isfinite(tp)) or i <= -70:
        return None      # silence, or under one 400 ms block (ebur128 reports -70.0)
    return i, tp


# An audio track ffmpeg can't decode (a 4K film's TrueHD track: "Decode
# error rate 1 exceeds maximum", from the start too) doesn't make an export
# or preview fail: the audio side stops, the video side waits for it, and
# ffmpeg never exits or reports progress (Export sits at 0%, Preview
# stalls, a Whisper read fills memory). So one second of the
# chosen track is decoded first, audio only (a fraction of a second), and
# a track that gives nothing back fails at once with a plain message.
# Remembered per file and track (until the file changes).
AUDIO_UNREADABLE = "This audio track can't be read. Pick another in Clip options."
_audio_ok = {}


def audio_readable(path, a_idx, at, timeout=15):
    """False only when ffmpeg plainly can't decode audio track a_idx at `at`:
    a second's read gives less than half a second of samples and ffmpeg
    complained (an undecodable TrueHD track: nothing at all, "Decode error
    rate…"; a mislabelled track: a few concealed frames, "Invalid data…",
    exit 0). A healthy track gives the whole second.
    ffmpeg may also hang on such a track instead of exiting: a timeout with
    nothing decoded and errors already reported counts as unreadable too (else
    the export would still sit at 0%). A timeout with no
    complaint, or anything else unclear, counts as readable: never block a
    clip on a slow disk."""
    try:
        key = (path, int(a_idx), os.stat(path).st_mtime_ns)
    except (OSError, TypeError, ValueError):
        return True
    if key in _audio_ok:
        return _audio_ok[key]
    try:
        r = subprocess.run(["nice", "-n", "5", "ffmpeg", "-nostdin", "-v", "error", "-vn", "-sn", "-dn",
                            "-ss", ff_secs(max(0.0, at)), "-i", path, "-map", f"0:a:{int(a_idx)}",
                            "-t", "1", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"],
                           capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:            # run() has killed it; what it said is kept
        out, err, rc = e.stdout or b"", (e.stderr or b"").decode("utf-8", "replace"), "timeout"
    except OSError:
        return True
    else:
        out, err, rc = r.stdout, r.stderr.decode("utf-8", "replace"), r.returncode
    ok = len(out) >= 8000 or not err.strip()          # 8000 = half a second (8 kHz, 16-bit mono)
    if not ok:
        logging.getLogger("uvicorn.error").warning(
            "audio track %s of %s can't be decoded (exit %s): %s", a_idx, os.path.basename(path),
            rc, " | ".join(err.strip().splitlines()[-2:]))
    _audio_ok[key] = ok
    return ok


def check_audio(p):
    """Raises ClipError when the plan's audio track can't be decoded (above)."""
    if getattr(p, "fmt", None) == "gif" or getattr(p, "a_idx", None) is None:
        return
    if not audio_readable(p.item.src, p.a_idx, p.start):
        raise ClipError(AUDIO_UNREADABLE, status=422)


def audio_chain(path, a_idx, start, end, target=None, timeout=60):
    """(-af filter, note) for a stereo track at the target loudness.
    target: LUFS, 0/None = off (downmix only). The gain is one number for
    the whole clip; alimiter (5 ms look-ahead) holds peaks under
    PEAK_CEILING_DB where the gain would push them over."""
    layout, ch = track_layout(path, a_idx)
    dm, label = downmix_filter(layout, ch)
    if not target:
        return dm, label
    m = measure_loudness(path, a_idx, start, end, dm, timeout=timeout)
    if m is None:
        return dm, label + ", level unchanged (not measurable)"
    gain = max(-MAX_GAIN_DB, min(MAX_GAIN_DB, target - m[0]))
    limit = 10 ** ((PEAK_CEILING_DB - 0.5) / 20)   # 0.5 dB spare: AAC/Opus encoding overshoots a little
    chain = f"{dm},volume={gain:.2f}dB"
    if m[1] + gain > PEAK_CEILING_DB:
        chain += f",alimiter=limit={limit:.4f}:attack=5:release=50:level=false"
    return chain, f"{label}, {m[0]:.1f} LUFS → {target:g} ({gain:+.1f} dB)"


def parse_sar(text):
    """A sample aspect ratio ('16:15', '32:27') as a number; 1.0 when it's
    missing, unknown (0:1, N/A) or square to within 1%."""
    num, _, den = str(text or "").partition(":")
    try:
        v = float(num) / float(den)
    except (ValueError, ZeroDivisionError):
        return 1.0
    # DVDs are 8:9 to 64:45; anything far outside is a broken tag, not a shape.
    return v if 0.25 <= v <= 4 and abs(v - 1) > 0.01 else 1.0


def video_info(path):
    """Frame rate ('num/den'), HDR details, size, (codec, pixel format),
    colour matrix ('' when the file doesn't say) and sample aspect ratio
    (1.0 = square pixels; DVDs aren't) of the main video stream.
    The frame rate is stated again at the end of the filter chain: setpts
    drops it, and h264_qsv won't open without one."""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "V:0",
             "-show_entries", "stream=codec_name,pix_fmt,width,height,sample_aspect_ratio,avg_frame_rate,r_frame_rate,"
             "color_transfer,color_space:stream_side_data:stream_tags=rotate",
             "-of", "json", path],
            capture_output=True, text=True, errors="replace", check=True, timeout=PROBE_TIMEOUT).stdout
    except subprocess.TimeoutExpired as e:
        raise ClipError(f"reading the file's video took over {PROBE_TIMEOUT} s", status=502) from e
    except subprocess.CalledProcessError as e:
        raise ClipError(f"ffprobe failed on {path}: {e.stderr.strip()}") from e
    s = (json.loads(out).get("streams") or [{}])[0]
    fps = "24000/1001"   # anime/film default if the file doesn't say
    for key in ("avg_frame_rate", "r_frame_rate"):
        num, _, den = (s.get(key) or "0/0").partition("/")
        if num.isdigit() and den.isdigit() and int(num) > 0 and int(den) > 0:
            fps = f"{num}/{den}"
            break
    dovi = next((d for d in s.get("side_data_list", [])
                 if d.get("side_data_type") == "DOVI configuration record"), None)
    matrix = s.get("color_space") or ""
    size = (s.get("width") or 0, s.get("height") or 0)
    # A phone's portrait video is stored landscape with a rotation, and
    # ffmpeg turns the frames upright before the filters: the size the
    # filters see is the stored one turned (otherwise the exact scale
    # flattens a portrait clip to 1280x720).
    rot = next((d.get("rotation") for d in s.get("side_data_list", []) if "rotation" in d), None)
    if rot is None:
        rot = (s.get("tags") or {}).get("rotate")
    try:
        if round(abs(float(rot or 0))) % 180 == 90:
            size = (size[1], size[0])
    except (TypeError, ValueError):
        pass
    return (fps, s.get("color_transfer"), dovi, size,
            (s.get("codec_name") or "", s.get("pix_fmt") or ""), "" if matrix == "unknown" else matrix,
            parse_sar(s.get("sample_aspect_ratio")))


def hw_decode_why_not(item):
    """'' when the GPU should decode this item's video, else the reason it
    won't (shown in the log line)."""
    if not S.get("hardware_acceleration"):
        return "CPU set in /admin"
    if item.hw_failed:
        return "GPU failed on this file earlier"
    codec, pix = item.vcodec
    if codec not in HW_CODECS:
        return f"{codec or 'unknown'} video"
    if pix not in HW_PIX or (HW_PIX[pix] == "p010" and codec not in HW_10BIT):
        return f"{codec} {pix or 'unknown pixel format'}"
    if not (item.size and item.size[0] and item.size[1]):
        return "picture size unknown"
    if getattr(item, "interlaced", False):
        return "interlaced: deinterlaced on the CPU"
    if getattr(item, "rotated", False):
        return "rotated: turned upright on the CPU"
    if not hw_decoder():
        return f"no access to {RENDER_NODE}" + ("" if os.path.exists(RENDER_NODE) else ", no NVIDIA GPU")
    return ""


def hw_decoder():
    """Which GPU decodes: 'vaapi' (Intel, AMD: the render node), 'cuda'
    (NVIDIA through the container toolkit, NVDEC), or ''.
    The render node first: a box with both decodes on it, unless the node
    is the NVIDIA card's own (nvidia-drm makes one; the image has no VA
    driver for it)."""
    if os.access(RENDER_NODE, os.R_OK | os.W_OK) and not (E.gpu_vendor(RENDER_NODE) == "NVIDIA"):
        return "vaapi"
    if E.nvidia_present():
        return "cuda"
    return ""


# What a GPU failure looks like in ffmpeg's log. Only these mark a file as
# CPU-only (hw_failed); any other failure still retries on the CPU once, but
# leaves GPU decode on for the file (a QSV encoder or subtitle problem says
# nothing about GPU decode, and hw_failed lasts as long as the cached item).
_GPU_ERR = re.compile(r"vaapi|va-api|libva|hwaccel|hwdownload|hw_frames|hardware|impossible to convert|"
                      r"no va display|surface|failed to (?:initiali[sz]e|create|map|get|sync|end)|"
                      r"cuda|cuvid|nvdec|scale_cuda", re.I)


# ffmpeg died on a signal of its own (a crash), not killed from outside.
# With GPU decode on, the likely culprit is the VA-API driver (seen as exit
# -11, a segfault; a check for rc > 0 alone would miss it). A crash retries
# on the CPU and keeps the file on the CPU, like a logged GPU error.
CRASH_SIGNALS = {-signal.SIGSEGV, -signal.SIGABRT, -signal.SIGBUS, -signal.SIGILL, -signal.SIGFPE}


def crashed(rc):
    return rc in CRASH_SIGNALS


# What a hardware encoder failing looks like (encoders.py): error phrases
# only, never a bare "qsv" or "libva" (Quick Sync and libva print warnings
# and info lines on runs that fail for other reasons).
# Only these (or a crash) retry an export on the CPU encoder.
_ENC_ERR = re.compile(r"error initiali[sz]ing an internal mfx session|error (?:while )?opening encoder|"
                      r"could not open encoder|error initiali[sz]ing output stream|error during encoding|"
                      r"error (?:while )?(?:submitting|sending) .*(?:encod|frame)|"
                      r"\[(?:h264|hevc|av1)_(?:qsv|vaapi|nvenc) @ [^\]]*\][^\n]*(?:error|failed|fail\b)|"
                      r"device creation failed|failed to upload frame|cannot load lib(?:nvidia|cuda)|"
                      r"openencodesessionex failed|no capable devices found|nvenc api version", re.I)
# Lines an encoder wrote: a VA-API encoder's "[h264_vaapi @ …]" errors say
# vaapi too, but aren't GPU decode failures (gpu_error ignores them).
_ENC_LINE = re.compile(r"^\[(?:h264|hevc|av1)_(?:qsv|vaapi|nvenc) @ [^\]]*\].*$|^.*failed to upload frame.*$", re.I | re.M)


# NVENC busy, not broken: GeForce cards cap concurrent encode sessions, and
# hitting the cap reads "out of memory (10)" / "incompatible client key".
# That export still retries on the CPU, but NVENC isn't benched for it.
_BUSY_ENC = re.compile(r"out of memory \(10\)|incompatible client key|no free encoder", re.I)


def encoder_error(log_text):
    """True when an ffmpeg log reads like the hardware encoder failed."""
    return bool(_ENC_ERR.search(log_text or ""))


def gpu_error(log_text):
    """True when an ffmpeg log reads like the GPU decode path failed (the
    encoder's own lines aside)."""
    return bool(_GPU_ERR.search(_ENC_LINE.sub("", log_text or "")))


# The output couldn't be written (permissions, a full or read-only disk).
# Nothing to do with the GPU or the encoder: another run, on the CPU or
# with libx264, would fail the same way and only delay the error.
# ffmpeg also says "Error opening output files" when GPU setup fails, so
# only a file-system reason counts, never that line alone.
_OUT_ERR = re.compile(r"error opening output[^\n]*: (?:permission denied|no such file or directory)|"
                      r"no space left on device|read-only file system|disk quota exceeded", re.I)


def output_error(log_text):
    """True when an ffmpeg log says the output file couldn't be written."""
    return bool(_OUT_ERR.search(log_text or ""))


def hw_input_args():
    """Input options for GPU decode; frames stay on the GPU for hw_scale."""
    if hw_decoder() == "cuda":
        return ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"]
    return ["-hwaccel", "vaapi", "-hwaccel_device", RENDER_NODE, "-hwaccel_output_format", "vaapi"]


def hw_scale(item, w, h):
    """Filters that shrink GPU frames to w x h on the GPU and download them
    (scale_vaapi, or scale_cuda on NVIDIA). HDR frames are tagged again
    (BT.2020, PQ or HLG, limited range) so the tone-map reads them exactly as
    it reads software-decoded ones."""
    fmt = HW_PIX[item.vcodec[1]]
    scaler = "scale_cuda" if hw_decoder() == "cuda" else "scale_vaapi"
    cfmt = {"p010": "p010le"}.get(fmt, fmt) if scaler == "scale_cuda" else fmt
    chain = [f"{scaler}=w={w}:h={h}:format={cfmt}", "hwdownload", f"format={'p010le' if fmt == 'p010' else 'nv12'}"]
    if not item.hdr and not item.matrix:
        chain.insert(0, untagged_sdr(item.size))
    if item.hdr:
        chain.append(f"setparams=range=tv:color_primaries=bt2020:color_trc={item.transfer}:colorspace=bt2020nc")
    return chain


def untagged_sdr(size):
    """Colour tags for an SDR file that has none, set before the GPU scale.
    Untagged, scale_vaapi's frames come out marked with a colour matrix
    players read wrongly: the whole picture green, black bars included
    (seen on a remux; every encoder, while CPU decode was fine). These are
    what a player assumes for untagged video: BT.709 for HD, BT.601
    (smpte170m) below 720 lines."""
    sd = 0 < (size[1] if size else 0) < 720
    t = "smpte170m" if sd else "bt709"
    return f"setparams=range=tv:colorspace={t}:color_primaries={t}:color_trc={t}"


def source_info(path):
    """What the export needs to know about the file itself, beyond
    video_info: {"interlaced": bool, "start0": the first timestamp in
    seconds, "mpegts": True for MPEG-TS / M2TS and MPEG program streams}. Defaults when ffprobe
    can't say."""
    out = {"interlaced": False, "start0": 0.0, "mpegts": False, "rotated": False}
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "V:0",
                            "-show_entries", "stream=field_order:stream_side_data=rotation:stream_tags=rotate:"
                            "format=start_time,format_name",
                            "-of", "json", path], capture_output=True, text=True, errors="replace", timeout=30)
        info = json.loads(r.stdout or "{}")
    except (subprocess.SubprocessError, OSError, ValueError):
        return out
    st = (info.get("streams") or [{}])[0]
    fmt = info.get("format") or {}
    out["interlaced"] = st.get("field_order") in ("tt", "bb", "tb", "bt")
    try:
        out["start0"] = max(0.0, float(fmt.get("start_time") or 0))
    except ValueError:
        pass
    # No index to seek by: MPEG-TS / M2TS, and MPEG program streams (.mpg,
    # .vob: format "mpeg"). A seek near the end of a .mpg lands late, so a
    # clip loses its first 0.3-4 s of picture or its sound starts 0.17 s
    # late (measured on a TV episode). Both get the keyframe lead
    # (keyframe_lead).
    out["mpegts"] = bool({"mpegts", "mpeg"} & set((fmt.get("format_name") or "").split(",")))
    rot = next((d.get("rotation") for d in st.get("side_data_list", []) if "rotation" in d), None)
    try:
        out["rotated"] = bool(round(float(rot if rot is not None else (st.get("tags") or {}).get("rotate") or 0)) % 360)
    except (TypeError, ValueError):
        pass
    return out


def video_end(path, listed):
    """Where the picture really ends, in seconds, or None if ffprobe can't
    tell. Some remuxes list a container length well past the last video
    frame (a DVD episode: 43:52 listed, picture ends around 22 min), and
    Plex reports the listed length. Read the video packets of the last
    minute (the seek lands on the last keyframe before that point, so a
    short picture is still found) and take the end of the last one. Packets
    only, nothing decoded, so it's quick."""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "V:0",
             "-read_intervals", f"{max(0, listed - 60)}%",
             "-show_entries", "packet=pts_time,duration_time", "-of", "csv=p=0", path],
            capture_output=True, text=True, errors="replace", timeout=30, check=True).stdout
    except (subprocess.SubprocessError, OSError):
        return None
    end = None
    for line in out.splitlines():
        pts, _, dur = line.strip().partition(",")
        try:
            e = float(pts) + (float(dur) if dur not in ("", "N/A") else 0.0)
        except ValueError:
            continue
        end = e if end is None else max(end, e)
    return end


def sub_canvas(width, height):
    """Canvas size for image subtitles (PGS/VobSub). Discs author them on a
    standard frame; encodes crop rows (letterbox), never width, so the width
    identifies it. Stating it up front stops ffmpeg resizing the subtitle
    branch mid-stream, which crashes it (exit -11) once a filter is added."""
    standard = {3840: 2160, 1920: 1080, 1280: 720}
    if width in standard and height <= standard[width]:
        return f"{width}x{standard[width]}"
    return f"{width}x{height}"


def image_sub_scales(size, height, sar=1.0):
    """(video filters, subtitle filters) that shrink an image-sub clip to its
    output size before the tone-map and overlay. Both sizes are fixed numbers
    worked out here (never expressions), so the subtitle canvas never changes
    size mid-stream. ([], []) when there's nothing to shrink."""
    sw, sh = size or (0, 0)
    if not (sw and sh):
        return [], []
    ow, oh = out_size(size, height, sar)
    if (ow, oh) == (sw, sh):
        return [], []
    cw, ch = map(int, sub_canvas(sw, sh).split("x"))
    # Non-square sources: the subs stretch with the picture, so across and
    # down shrink by different factors. Square: one factor (oh/sh
    # drifts from ow/sw by the even rounding on letterboxed sizes).
    kx = ow / sw
    ky = oh / sh if sar != 1.0 else kx
    even = lambda v: max(2, int(round(v / 2)) * 2)
    return [f"scale={ow}:{oh}"], [f"scale={even(cw * kx)}:{even(ch * ky)}"]


PGS_PRE_ROLL_MAX = 10
PGS_PICTURE_BYTES = 200     # a display set this big carries a bitmap (see pgs_pre_roll)


def pgs_pre_roll(src, pos, t, start0=0.0):
    """Seconds to start early so an image subtitle already on screen at t is
    drawn (input seeking skips subtitle packets before the seek point).
    Reads only the packet times of subtitle track pos in the last
    PGS_PRE_ROLL_MAX seconds (ffprobe, no decode): the latest one at or
    before t is where the current picture began, so starting just before it
    is enough. Always starting the full 10 s early would decode up to ~240
    4K frames for nothing on every image-sub still and export.
    Probe trouble: the full pre-roll. start0: the file's first timestamp;
    ffprobe's window and packet times are in the file's own clock, t is
    from the file's start (without it, on a file starting at 30 s the probe
    looks in the wrong 10 s and misses the line)."""
    full = min(PGS_PRE_ROLL_MAX, t)
    if full <= 0:
        return 0
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-read_intervals",
                            f"{ff_secs(t - full + start0)}%{ff_secs(t + 0.05 + start0)}",
                            "-select_streams", f"s:{pos}", "-show_entries", "packet=pts_time,size",
                            "-of", "csv=p=0", src], capture_output=True, text=True, errors="replace", timeout=15)
        if r.returncode != 0:
            return full
        pkts = []
        for row in r.stdout.split():
            a, _, b = row.partition(",")
            if a.strip() not in ("", "N/A"):
                pkts.append((float(a) - start0, int(b) if b.strip().isdigit() else 0))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return full
    pkts = [p for p in pkts if t - full <= p[0] <= t]
    # A display set that carries a picture holds its bitmap (KBs); a clear
    # or a palette-only update (a fade) is tens of bytes and needs the
    # picture from an earlier set. So reach back to the latest big one;
    # stepping back past a clear only costs a little extra pre-roll.
    big = [x for x, size in pkts if size >= PGS_PICTURE_BYTES]
    before = big or [x for x, _ in pkts]
    if not before:
        # Nothing began in the window (a full pre-roll would miss earlier
        # ones too). 0 when t is whole seconds; otherwise 1 s keeps the frame
        # alignment rule below.
        return 0 if full < 1 or float(t).is_integer() else 1
    # Whole seconds: the seek point keeps the same alignment to the frame
    # grid, so the clip's first frame is the same one as without a pre-roll
    # (a fractional pre-roll shifts it by a frame).
    return min(full, math.ceil(t - max(before) + 0.1))


VFR_CODECS = {"h264", "hevc", "av1", "vp9"}
VFR_PROBE_MAX = 60.0    # seconds of an export's packets read to find a faster stretch
_RATES = ((24000, 1001), (24, 1), (25, 1), (30000, 1001), (30, 1), (48, 1), (50, 1), (60000, 1001), (60, 1))


def clip_rate(item, start, end):
    """The frame rate an export of start-end is written at: the file's
    stated rate, or a faster one its frames really run at in that stretch.
    A mixed-rate file (hybrid anime with 59.94 openings, VFR web rips,
    phone recordings) states one rate, and a 60 fps stretch would lose 60%
    of its frames to fps=. Read from the stretch's video packet times (no
    decode; at most VFR_PROBE_MAX seconds): when a third or more of the
    frame gaps are well under the stated rate's, the faster rate (snapped
    to a standard one, at most 60) is used. Those exports are bigger; the
    rest keep the stated rate. Exports only, not previews, and
    not for interlaced, TS, MPEG-2 or VC-1 sources, where uneven gaps are
    pulldown, not a faster picture."""
    stated = item.fps
    got = frame_gaps(item, start, end)
    if not got:
        return stated
    base, gaps = got
    fast = sorted(g for g in gaps if g < 0.8 / base)
    if len(gaps) < 10 or len(fast) < 0.3 * len(gaps):
        return stated
    rate = 1 / fast[len(fast) // 2]
    n, d = min(_RATES, key=lambda nd: abs(nd[0] / nd[1] - rate))
    if n / d <= base * 1.05 or abs(n / d - rate) > 0.06 * rate:
        return stated
    logging.getLogger("uvicorn.error").info("clip: %s runs at %.3f fps in %s-%s (stated %s): exported at %d/%d",
                                            os.path.basename(item.src), rate, short_time(start), short_time(end),
                                            stated, n, d)
    return f"{n}/{d}"


def frame_gaps(item, start, end):
    """(stated frames a second, [seconds between frames]) in start-end,
    from the video packet times (no decode; at most VFR_PROBE_MAX seconds),
    or None where a mixed rate isn't looked for (clip_rate's exclusions)
    or the probe fails. clip_rate and the GIF's frame pick (gif.mixed_slop)
    read the stretch the same way."""
    if (item.vcodec or ("",))[0] not in VFR_CODECS or getattr(item, "interlaced", False) \
            or getattr(item, "mpegts", False):
        return None
    try:
        num, _, den = str(item.fps).partition("/")
        base = float(num) / float(den or 1)
    except (ValueError, ZeroDivisionError):
        return None
    if not (math.isfinite(base) and base > 0):
        return None
    s0 = getattr(item, "start0", 0.0)
    b = min(end, start + VFR_PROBE_MAX)
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-read_intervals", f"{ff_secs(start + s0)}%{ff_secs(b + s0)}",
                            "-select_streams", "V:0", "-show_entries", "packet=pts_time", "-of", "csv=p=0", item.src],
                           capture_output=True, text=True, errors="replace", timeout=60)
        # -read_intervals starts at the keyframe before start: packets
        # before it would judge a stretch the clip doesn't use.
        ts = sorted(t for t in (float(x) for x in r.stdout.split() if x.strip() not in ("", "N/A"))
                    if t >= start + s0 - 0.001)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return base, [y - x for x, y in zip(ts, ts[1:]) if y - x > 0.001]


TS_LOOKBACK = 12.0      # seconds a TS read may start early to reach the keyframe before Start


# A TS seek isn't packet-exact, and on the odd start point it lands inside
# an AAC frame, which the decoder then reads as garbage ("41 channels" on a
# TV episode at 1.5 s, 1 of 41 points tried): ffmpeg can't mix that down,
# the sound stops and the export fails ("Could not open encoder before
# EOF"). Neither -fflags +discardcorrupt nor -err_detect explode stops it.
# The neighbouring points read fine, so the export is tried once more
# reading TS_REREAD earlier.
TS_REREAD = 0.2
_BAD_AUDIO_START = re.compile(r"Rematrix is needed between \d+ channels|Error reinitializing filters"
                              r"|Could not open encoder before EOF")


def keyframe_lead(item, t):
    """Seconds to start reading early on an MPEG-TS / M2TS / MPEG-PS source so the
    keyframe before t is decoded.
    TS has no index: a plain seek lands on the next keyframe *after* the
    asked time, so clips would start late (up to a whole keyframe gap), with
    the sound up to 1.4 s ahead of the picture, GIFs would lose their first
    frames (or couldn't be made) and cut scans would miss cuts. The keyframe
    is found from the packets before t (ffprobe, no decode); the read starts
    half a second before it, which a TS seek lands on or before, and the
    frames before t are trimmed after the filters. 0 for any other container
    (MKV and MP4 seek exactly). A probe that finds no keyframe: the whole
    TS_LOOKBACK."""
    if not getattr(item, "mpegts", False) or t <= 0:
        return 0.0
    s0 = getattr(item, "start0", 0.0)
    lo = max(0.0, t - TS_LOOKBACK)
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-read_intervals", f"{ff_secs(lo + s0)}%{ff_secs(t + s0 + 0.05)}",
                            "-select_streams", "V:0", "-show_entries", "packet=pts_time,flags", "-of", "csv=p=0",
                            item.src], capture_output=True, text=True, errors="replace", timeout=15)
        kfs = []
        for row in r.stdout.split():
            pts, _, flags = row.partition(",")
            if "K" in flags and pts not in ("", "N/A") and float(pts) - s0 <= t + 0.001:
                kfs.append(float(pts) - s0)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        kfs = []
    lead = t - max(kfs) + 0.5 if kfs else TS_LOOKBACK
    return round(min(t, TS_LOOKBACK, max(0.0, lead)), 3)


def out_size(size, height, sar=1.0):
    """The picture's size after scale_filter, to the even pixel, in
    square pixels. Non-square sources (DVDs) are sized by their display
    shape: 720x576 at 16:15 is 768x576 on screen, so 480x360 for a preview.
    Output keeps a stretch flag otherwise, which some players ignore
    (squashed in Immich) and Windows' hardware decoder sometimes fails on
    (seen in Firefox)."""
    sw, sh = size
    if not (sw and sh):
        return _BOX[height], height
    dw = sw * (sar or 1.0)
    k = min(1, _BOX[height] / dw, height / sh)
    return max(2, int(dw * k / 2) * 2), max(2, int(sh * k / 2) * 2)


def deinterlace(item):
    """[the deinterlace filter] for an interlaced source, else []."""
    return ["bwdif=mode=send_frame:deint=all"] if getattr(item, "interlaced", False) else []


def scale_filter(height, size=None, sar=1.0):
    """Fit inside the 16:9 box for this cap, never upscale, even sizes.
    With the source's size known, scaled to out_size's exact numbers with
    square pixels, so the file is the size the page was told (the general
    expression makes a 720x1280 phone video 406x720 with a 405:406 stretch
    flag, where out_size says 404x720)."""
    if size and size[0] and size[1]:
        w, h = out_size(size, height, sar)
        return f"scale={w}:{h},setsar=1"
    w = _BOX[height]
    return (f"scale='min(iw,{w})':'min(ih,{height})'"
            ":force_original_aspect_ratio=decrease:force_divisible_by=2")


@dataclass
class Item:
    """One play, resolved to a file and probed. No encode decisions yet."""
    row_id: str
    rating_key: str
    sd: dict              # get_stream_data (what the play recorded)
    md: dict              # get_metadata
    kind: str             # "episode" | "movie"
    show: str
    year: object
    top: str              # "Shows" | "Movies"
    ep: str               # "S01E005" or ""
    tag_title: str
    duration: int         # seconds of picture (Plex's length, or less if the video ends early)
    version: dict
    part: dict
    src: str
    dyn: str              # Plex's dynamic range label (display only)
    fps: str
    transfer: str
    dovi: dict
    size: tuple
    hdr: bool
    tm_desc: str
    unclippable: str = None    # reason, or None
    notes: list = field(default_factory=list)
    vcodec: tuple = ("", "")   # (codec, pixel format) of the video, for GPU decode
    hw_failed: bool = False    # GPU decode failed once on this file: CPU from then on (cached item)
    matrix: str = ""           # the file's colour matrix (bt709, smpte170m...), "" when untagged
    sar: float = 1.0           # sample aspect ratio: DVDs store non-square pixels (16:15, 32:27...)
    interlaced: bool = False   # fields, not frames (DVD TV rips, DVR recordings): deinterlaced on export
    start0: float = 0.0        # the file's first timestamp (TS/M2TS always > 0, the odd MKV)
    mpegts: bool = False       # MPEG-TS / M2TS / MPEG-PS (.mpg, .vob): no index, so a seek can land late
    rotated: bool = False      # stored with a rotation (phones): turned upright by ffmpeg on the CPU


def inspect(row_id, rating_key):
    """The Item for a history row: what the play recorded (get_stream_data)."""
    sd = tautulli("get_stream_data", row_id=row_id)
    return _inspect(sd, rating_key, row_id)


def find_session(session_key, user_id=None):
    """One of this account's live sessions from get_activity.
    user_id: the account (Tautulli user ID = Plex account ID); default the
    owner."""
    user_id = str(user_id or OWNER_PLEX_ID)
    for s in tautulli("get_activity").get("sessions") or []:
        if (str(s.get("session_key")) == str(session_key)
                and str(s.get("user_id")) == user_id):
            return s
    raise ClipError("that session has ended; pick it from History once it shows up there",
                    status=404)


def inspect_session(session_key, user_id=None):
    """The Item for a playing/paused session. The session reports the same
    fields as get_stream_data (audio_language_code, audio_codec, subtitles,
    video_full_resolution) but no stream IDs, so the track rules (pick_audio,
    pick_subtitle) apply as-is.
    Returns (item, session)."""
    s = find_session(session_key, user_id)
    return _inspect(s, s["rating_key"], None), s


def inspect_library(rating_key):
    """An item picked from the library, with no viewing behind it. The
    'recorded' tracks are the ones Plex has selected for the owner's account
    now (what Plex would play), so the track rules (pick_audio,
    pick_subtitle) and the Clip screen work unchanged."""
    md = tautulli("get_metadata", rating_key=rating_key)
    if not md:
        raise _not_in_library(rating_key)
    return _inspect(_library_sd(md), rating_key, None, md=md)


def _library_sd(md):
    """The 'recorded' tracks of a library pick: what Plex has selected now."""
    streams = md["media_info"][0]["parts"][0]["streams"]
    sel = lambda t: next((x for x in streams if str(x.get("type")) == t and str(x.get("selected")) == "1"), None)
    # Never start a library pick on a commentary track (Plex's remembered
    # choice can be one). A viewing keeps the track that was played.
    talk = lambda x: _COMMENTARY.search(x.get("title") or x.get("extended_display_title") or "")
    audios = [x for x in streams if str(x.get("type")) == "2"]
    audio = sel("2")
    if audio is None or talk(audio):
        audio = next((x for x in audios if not talk(x)), None) or audio or (audios[0] if audios else {})
    sub = sel("3")
    return {"audio_language_code": audio.get("audio_language_code"),
            "audio_codec": audio.get("audio_codec"), "audio_channels": audio.get("audio_channels"),
            "subtitles": "1" if sub else "",
            "subtitle_codec": (sub or {}).get("subtitle_codec") or "",
            "subtitle_language_code": (sub or {}).get("subtitle_language_code") or "",
            "video_full_resolution": None, "library": True}


def index_item(rating_key):
    """What the dialogue indexer needs of a library item (worker.py), as
    inspect_library sees it but without probing the video: no ffprobe, so
    a PGS-only file costs one Tautulli call. Raises ClipError like _inspect
    when the file can't be resolved."""
    md = tautulli("get_metadata", rating_key=rating_key)
    if not md:
        raise ClipError(f"No longer in the library (item {rating_key})", status=404)
    kind = md.get("media_type")
    if kind not in ("movie", "episode"):
        raise ClipError(f"unsupported media type {kind}")
    version, _ = pick_version(md["media_info"], None)
    part = version["parts"][0]
    return SimpleNamespace(rating_key=str(rating_key), md=md, kind=kind, sd=_library_sd(md),
                           version=version, part=part, src=check_source(part["file"]),
                           duration=int(md.get("duration") or 0) // 1000)


def _inspect(sd, rating_key, row_id, md=None):
    """Everything the Clip screen needs to open. Raises ClipError when the
    play can't be resolved to a readable file; an unclippable but readable
    file comes back with .unclippable set instead."""
    md = md or tautulli("get_metadata", rating_key=rating_key)
    if not md:
        raise _not_in_library(rating_key)

    kind = md.get("media_type")
    if kind == "episode":
        show, year = md["grandparent_title"], md.get("grandparent_year")
        top = "Shows"
        ep = f"S{int(md['parent_media_index']):02d}E{int(md['media_index']):03d}"
        tag_title = f"{show} {ep} · {md['title']}"
    elif kind == "movie":
        show, year = md["title"], md.get("year")
        top = "Movies"
        ep = ""
        tag_title = f"{show} ({year})" if year else show
    else:
        raise ClipError(f"unsupported media type {kind}")

    version, note = pick_version(md["media_info"], sd.get("video_full_resolution"))
    notes = [note] if note else []
    part = version["parts"][0]
    src = check_source(part["file"])
    video = next((s for s in part["streams"] if str(s.get("type")) == "1"), {})
    dyn = video.get("video_dynamic_range") or sd.get("video_dynamic_range") or "SDR"

    # HDR is detected from the file itself (ffprobe), not Plex's label.
    fps, transfer, dovi, size, vcodec, matrix, sar = video_info(src)
    extra = source_info(src)
    hdr = transfer in HDR_TRANSFERS
    tm_desc, unclippable = "none (SDR)", None
    if hdr:
        tm_desc = f"software hable ({transfer})"
        if dovi:
            compat = str(dovi.get("dv_bl_signal_compatibility_id"))
            tm_desc += f", Dolby Vision profile {dovi.get('dv_profile')}.{compat}"
            # Profile 5 (compat 0) has no HDR10 base layer: tone-mapping it
            # gives green/purple colours. 8.1 (HDR10 base) and 8.4 (HLG) are fine.
            if compat == "0":
                unclippable = "This is Dolby Vision profile 5, which can't be clipped yet"

    # Trust the picture over the listed length, so the timeline (and every
    # check in plan()) stops where the video does.
    duration = int(md["duration"]) // 1000
    vend = video_end(src, duration)
    if vend is not None and vend < duration - 2:
        notes.append(f"The picture ends at {short_time(int(vend))}, though the file lists "
                     f"{short_time(duration)}; the timeline stops where the picture does.")
        duration = int(vend)

    return Item(row_id=None if row_id is None else str(row_id), rating_key=str(rating_key), sd=sd, md=md,
                kind=kind, show=show, year=year, top=top, ep=ep, tag_title=tag_title,
                duration=duration, version=version, part=part,
                src=src, dyn=dyn, fps=fps, transfer=transfer, dovi=dovi, size=size,
                hdr=hdr, tm_desc=tm_desc, unclippable=unclippable, notes=notes, vcodec=vcodec, matrix=matrix,
                sar=sar, **extra)


def subtitle_tracks(item):
    """All subtitle tracks, for the toggle and --list-subs. pos is the index
    among internal subtitle tracks (ffmpeg's 0:s:N); None for external."""
    out, n = [], 0
    for s in item.part["streams"]:
        if str(s.get("type")) != "3":
            continue
        ext = s.get("subtitle_location") == "external"
        # Closed captions carried inside the video (EIA-608/708, common on
        # WEB-DLs): listed by Plex as an embedded subtitle stream, but not a
        # stream to ffmpeg, so they take no 0:s:N slot (counting them gives
        # 0:s:1 where ffmpeg has only 0:s:0).
        in_video = (s.get("subtitle_codec") or "").lower() in CC_IN_VIDEO
        out.append({"pos": None if ext or in_video else n, "id": s.get("id"),
                    "lang": s.get("subtitle_language_code"),
                    "codec": (s.get("subtitle_codec") or "").lower(),
                    "forced": str(s.get("subtitle_forced")) == "1",
                    "selected": str(s.get("selected")) == "1",
                    "title": s.get("title") or "", "external": ext})
        if not ext and not in_video:
            n += 1
    return out


# ---------- track matching ----------

def audio_tracks(path):
    """Every audio track, for the Audio track picker (index = 0:a:N)."""
    return [{"index": i, "lang": t.get("tags", {}).get("language"), "codec": t.get("codec_name"),
             "channels": t.get("channels"), "title": t.get("tags", {}).get("title") or "",
             "disposition": {k: v for k, v in (t.get("disposition") or {}).items() if v}}
            for i, t in enumerate(ffprobe_audio(path))]


def audio_desc(t):
    return f"{t['lang'] or '?'} {t['codec']} {t['channels']}ch"


# Commentary tracks go by title (ingest.py's rule for subtitles too).
_COMMENTARY = re.compile(r"comment|kommentar", re.I)


def pick_audio(path, stream_data, plex_streams):
    """Language code, then codec + channels, then Plex's selected track.
    Returns the position among audio streams (for -map 0:a:N)."""
    tracks = ffprobe_audio(path)
    if not tracks:
        raise ClipError("source has no audio")
    want_lang = stream_data.get("audio_language_code") or ""
    want_codec = CODEC_ALIASES.get(stream_data.get("audio_codec"), stream_data.get("audio_codec"))
    want_ch = str(stream_data.get("audio_channels") or "")

    talk = lambda i: bool(_COMMENTARY.search(tracks[i].get("tags", {}).get("title") or ""))
    cands = [i for i, t in enumerate(tracks)
             if t.get("tags", {}).get("language") == want_lang] or list(range(len(tracks)))
    if stream_data.get("library"):
        # A library or search pick has no viewing behind it: never a commentary track.
        cands = [i for i in cands if not talk(i)] or [i for i in range(len(tracks)) if not talk(i)] or cands
    if len(cands) > 1:
        narrowed = [i for i in cands if tracks[i]["codec_name"] == want_codec
                    and str(tracks[i].get("channels")) == want_ch]
        cands = narrowed or cands
    if len(cands) > 1:
        # A tie never lands on a commentary track while a plain one is left.
        plain = [i for i in cands if not talk(i)]
        cands = plain or cands
    if len(cands) > 1:
        # Plex lists internal audio tracks in file order, same as ffprobe.
        plex_audio = [s for s in plex_streams if str(s.get("type")) == "2"]
        sel = [i for i, s in enumerate(plex_audio) if str(s.get("selected")) == "1"]
        if sel and sel[0] in cands:
            cands = [sel[0]]
    i = cands[0]
    t = tracks[i]
    return i, f"{t.get('tags', {}).get('language', '?')} {t['codec_name']} {t.get('channels')}ch"


def ffmpeg_subs(streams):
    """The subtitle streams ffmpeg numbers 0:s:0, 0:s:1, ...: embedded ones,
    without captions carried inside the video (see subtitle_tracks)."""
    return [s for s in streams if str(s.get("type")) == "3" and s.get("subtitle_location") != "external"
            and (s.get("subtitle_codec") or "").lower() not in CC_IN_VIDEO]


def pick_subtitle(plex_streams, force_on, force_index=None, force_id=None):
    """Plex's selected subtitle track; when the toggle forces subs on and
    none is selected, the first English non-forced track, text over PGS.
    force_index / force_id pick a specific track (the CLI, the UI).
    Returns (plex_stream, position among internal subtitle tracks)."""
    subs = [s for s in plex_streams if str(s.get("type")) == "3"]
    internal = ffmpeg_subs(subs)
    if force_id is not None:
        chosen = next((s for s in subs if str(s.get("id")) == str(force_id)), None)
        if chosen is None:
            raise ClipError(f"no subtitle stream with id {force_id}")
        return chosen, (internal.index(chosen) if chosen in internal else None)
    if force_index is not None:
        if not 0 <= force_index < len(internal):
            raise ClipError(f"subtitle index {force_index}: file has {len(internal)} internal subtitle tracks")
        return internal[force_index], force_index
    chosen = next((s for s in subs if str(s.get("selected")) == "1"), None)
    if chosen is None and force_on:
        eng = [s for s in subs if s.get("subtitle_language_code") == "eng"
               and str(s.get("subtitle_forced")) != "1"]
        eng.sort(key=lambda s: (s.get("subtitle_codec") or "").lower() not in TEXT_SUBS)
        chosen = eng[0] if eng else None
    if chosen is None:
        raise ClipError("subtitles are on but no track is selected and no English track was found")
    pos = internal.index(chosen) if chosen in internal else None
    return chosen, pos


SUB_CODEC_NORM = {"subrip": "srt", "hdmv_pgs_subtitle": "pgs", "ssa": "ass", "webvtt": "vtt",
                  "dvd_subtitle": "vobsub", "dvdsub": "vobsub"}


def _codec(s):
    c = (s or "").lower()
    return SUB_CODEC_NORM.get(c, c)


def default_subtitle(item):
    """The subtitle track the Clip screen starts on (dialogue list, burn-in,
    stills). Plex's 'selected' flag is today's choice, not the one from the
    viewing, so it only breaks ties:
      play had subtitles on  -> the track matching the recorded codec and
                                language (Tautulli keeps both)
      play had subtitles off -> the best English text track (not forced,
                                SRT/ASS before image formats)
    Returns the Plex stream dict, or None if the file has no subtitles."""
    subs = [s for s in item.part["streams"] if str(s.get("type")) == "3"
            and (s.get("subtitle_codec") or "").lower() not in CC_IN_VIDEO]   # not burnable
    if not subs:
        return None
    selected = next((s for s in subs if str(s.get("selected")) == "1"), None)
    if str(item.sd.get("subtitles")) == "1":
        match = _viewing_matches(item, subs)
        if len(match) == 1:
            return match[0]
        if match:
            return selected if selected in match else match[0]
        if selected:
            return selected
    pool = [s for s in subs if s.get("subtitle_language_code") == "eng"
            and str(s.get("subtitle_forced")) != "1"] or subs
    pool.sort(key=lambda s: ((s.get("subtitle_codec") or "").lower() not in TEXT_SUBS,
                             s is not selected))
    return pool[0]


def _viewing_matches(item, subs):
    """The file's subtitle tracks that fit what the play recorded: its codec
    and language (Tautulli keeps no track position, so a replaced file is
    matched by these, never by a stale number)."""
    codec = _codec(item.sd.get("subtitle_codec"))
    lang = item.sd.get("subtitle_language_code")
    return [s for s in subs if _codec(s.get("subtitle_codec")) == codec
            and (not lang or s.get("subtitle_language_code") == lang)]


def viewing_pins_subtitle(item):
    """True when a real viewing names exactly one of this file's tracks: it
    had subtitles on and its codec and language match one track. Else the
    start track is a guess (a search or library open: Plex's leftover
    selection; a replaced file with none or several matches), and the Clip
    screen starts on the text for the audio instead."""
    if item.sd.get("library") or str(item.sd.get("subtitles")) != "1":
        return False
    subs = [s for s in item.part["streams"] if str(s.get("type")) == "3"
            and (s.get("subtitle_codec") or "").lower() not in CC_IN_VIDEO]
    return len(_viewing_matches(item, subs)) == 1


# ISO 639-2 has two codes for some languages (B and T); Plex and ffprobe mix them.
LANG_ALIASES = {"fra": "fre", "deu": "ger", "zho": "chi", "nld": "dut", "ces": "cze", "ell": "gre",
                "ron": "rum", "isl": "ice", "msa": "may", "slk": "slo", "eus": "baq", "nob": "nor"}


def lang_norm(code):
    c = (code or "").lower()
    return LANG_ALIASES.get(c, c)


def dialogue_lang(item, fallback="eng"):
    """The language Dialogue mode wants: the subtitles' language when
    the play had them on (what was being read on screen), otherwise the
    Dialogue language setting (sent by the page)."""
    if str(item.sd.get("subtitles")) == "1" and item.sd.get("subtitle_language_code"):
        return lang_norm(item.sd.get("subtitle_language_code"))
    return lang_norm(fallback) or "eng"


def dialogue_track(item, want="eng"):
    """The text track the dialogue list reads, in the wanted language
    only: the default track (default_subtitle) when it's text in that
    language, forced or not; otherwise the best non-forced text track in it,
    then a forced one. A track with no language tag counts as a match, after
    the tagged ones, then one tagged with an audio language. None when nothing matches (image subtitles only, or
    text only in other languages): nothing is read until someone picks one
    by hand. Read in the background when a Clip screen opens."""
    want = lang_norm(want)
    subs = [s for s in item.part["streams"] if str(s.get("type")) == "3"]
    text = [s for s in subs if (s.get("subtitle_codec") or "").lower() in TEXT_SUBS
            and (s.get("subtitle_location") != "external"
                 or (s.get("subtitle_codec") or "").lower() in SUB_EXT)]
    known = [s for s in text if lang_norm(s.get("subtitle_language_code")) == want]
    unknown = [s for s in text if lang_norm(s.get("subtitle_language_code")) in ("", "und")]
    # Dual-audio anime tags subtitles by the audio they go with, so a track
    # tagged with one of the file's audio languages may hold the wanted
    # text (an English translation tagged jpn). Only a guess until the file
    # is read: the ingest rules (ingest.py) decide.
    audio = {lang_norm(s.get("audio_language_code")) for s in item.part["streams"]
             if str(s.get("type")) == "2"} - {"", "und", want}
    paired = [s for s in text if lang_norm(s.get("subtitle_language_code")) in audio]
    first = default_subtitle(item)
    for pool in (known, unknown, paired):
        if not pool:
            continue
        if first in pool:
            return first                 # the default track when it's text, forced or not
        plain = [s for s in pool if str(s.get("subtitle_forced")) != "1"]
        # Forced tracks last: some files carry the full dialogue as a forced track.
        return plain[0] if plain else pool[0]
    return None


_FONT_EXTS = (".ttf", ".otf", ".ttc", ".otc", ".woff", ".woff2", ".pfb", ".pfa")


def font_attachments(src, timeout=30):
    """[(stream index, extension)] of the file's font attachments. The
    file's own attachment names are never used as paths: a crafted name
    ("/config/…", "../…") would make ffmpeg write outside the work folder.
    The name only lends its extension, if it's a font one."""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "t",
                            "-show_entries", "stream=index:stream_tags=filename,mimetype",
                            "-of", "json", src], capture_output=True, text=True, errors="replace", timeout=timeout)
        streams = json.loads(r.stdout or "{}").get("streams") or []
    except (subprocess.TimeoutExpired, ValueError, OSError):
        return []
    out = []
    for st in streams:
        tags = {k.lower(): str(v) for k, v in (st.get("tags") or {}).items()}
        ext = os.path.splitext(tags.get("filename", ""))[1].lower()
        mime = tags.get("mimetype", "").lower()
        if ext not in _FONT_EXTS:
            # No font extension: kept if the type says font, or says nothing
            # useful (octet-stream, none) and the name has no other extension
            # ("Arial"); libass skips any file that isn't a font.
            vague = mime in ("", "application/octet-stream", "binary/octet-stream") and not ext
            if not ("font" in mime or "opentype" in mime or "truetype" in mime or vague):
                continue
            ext = ".otf" if "opentype" in mime or "otf" in mime else ".ttf"
        try:
            out.append((int(st["index"]), ext))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def extract_fonts(src, workdir, timeout=120):
    """Dump embedded fonts (MKV attachments) for libass, each to a name
    made here (font_<stream>.<ext>), never the file's own (font_attachments).
    libass finds fonts by the family name inside them, so the file names
    don't matter. Also keeps fonts whose names have spaces, which patched
    ffmpeg (7.1.4+) refuses to dump by their own name. Exits non-zero
    because there's no output file; that's expected and ignored. Out of
    time: burned with the fonts dumped so far, else libass's default."""
    fontdir = os.path.join(workdir, "fonts")
    os.makedirs(fontdir)
    fonts = font_attachments(src)
    if not fonts:
        return fontdir, 0
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
    for idx, ext in fonts:
        cmd += [f"-dump_attachment:{idx}", f"font_{idx}{ext}"]
    try:
        subprocess.run(cmd + ["-i", src], cwd=fontdir, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        logging.getLogger("uvicorn.error").warning("fonts: %s took over %.0f s; burning without the rest",
                                                   os.path.basename(src), timeout)
    return fontdir, len(os.listdir(fontdir))


# ---------- plan ----------

@dataclass
class Plan:
    item: Item
    start: float          # seconds, to the ms (tenths from a drag, exact from a snap point)
    end: float
    dest: str             # "vault" | "share"
    encoder: str          # h264_qsv | hevc_qsv | libx264 (encoders.py) | gif
    quality: int
    a_idx: int
    a_desc: str
    sub: dict             # Plex subtitle stream, or None
    sub_pos: int
    sub_codec: str
    image_sub: bool
    sub_desc: str
    saved: datetime
    target: str           # wanted final path; encode() makes it unique
    staging: str
    comment: str
    notes: list = field(default_factory=list)
    height: int = DEFAULT_HEIGHT    # output cap (480, 720, 1080, 2160)
    attrib: dict = None             # attribution options (attribution.py), None = off
    vault_name: str = ""            # the vault's date-first filename (Keep in vault)
    fmt: str = "mp4"                # "mp4" | "gif" (gif.py)
    caption: list = None            # GIF caption: [(start, end, text)], seconds from the clip's start
    kbps: int = 0                   # Make smaller (smaller.py): video bitrate budget, 0 = quality-based
    akbps: int = 0                  # and its audio bitrate
    size_cap: int = 0               # Make smaller: the limit the file must come in under (bytes; 0 = none)
    size_retried: bool = False      # it was encoded twice to get under it (the export-time word skips it)


def plan(item, start, end, *, subs=None, sub_index=None, sub_id=None,
         quality=None, dest="vault", saved=None, height=DEFAULT_HEIGHT, audio_index=None,
         attrib=None, check_limit=True, fmt="mp4", caption=None, kbps=0, akbps=0):
    """subs: None = as the play recorded, True/False = the toggle.
    height: output cap, one of HEIGHTS. audio_index: a specific audio
    track (the Audio track picker), else pick_audio's match. attrib: attribution
    options (attribution.py), None = none drawn. fmt "gif": a GIF (gif.py),
    at most gif.GIF_MAX_SECONDS, with caption lines ({start, end, text} in
    source seconds) instead of subtitles, sound and attribution."""
    if item.unclippable:
        raise ClipError(item.unclippable)
    start, end = msecs(start), msecs(end)
    if not 0 <= start < end <= item.duration:
        raise ClipError(f"need start < end <= {short_time(item.duration)} "
                        f"(got {short_time(start)} to {short_time(end)})")
    if fmt == "gif":
        return _gif_plan(item, start, end, dest, saved, caption)
    if fmt != "mp4":
        raise ClipError(f"unknown format {fmt!r} (mp4 or gif)")
    # Length limits are the account's (limits.check, before plan). The
    # attribution is fixed: any options given only switch it on.
    attrib = A.fixed(item) if attrib else None
    if dest not in ("vault", "share"):
        raise ClipError(f"unknown destination {dest!r}")
    height = int(height)
    if height not in HEIGHTS:
        raise ClipError(f"resolution {height}p isn't offered (use {', '.join(map(str, HEIGHTS))})")
    codec = OUTPUT_CODEC if dest == "vault" else SHARE_CODEC
    if codec not in CODECS:
        raise ClipError(f"unsupported codec {codec!r} (use h264 or hevc)")
    encoder = E.encoder_for(codec)

    sd = item.sd
    subs_on = (subs is True or sub_index is not None or sub_id is not None
               or (subs is None and str(sd.get("subtitles")) == "1"))
    sub, sub_pos, sub_codec, sub_desc, image_sub = None, None, "", "off", False
    if subs_on:
        if sub_index is not None or sub_id is not None:
            # A specific track (the page always sends the one it shows).
            sub, sub_pos = pick_subtitle(item.part["streams"], force_on=True,
                                         force_index=sub_index, force_id=sub_id)
        else:
            sub = default_subtitle(item)
            if sub is None:
                raise ClipError("subtitles are on but this file has no subtitle track")
            internal = ffmpeg_subs(item.part["streams"])
            sub_pos = internal.index(sub) if sub in internal else None
        sub_codec = (sub.get("subtitle_codec") or "").lower()
        if sub_codec in CC_IN_VIDEO:
            # No stream for the subtitles filter (si=None); the page doesn't
            # offer these, but an old draft or a hand-built request may.
            raise ClipError("captions carried inside the video can't be burned in")
        sub_desc = f"{sub.get('subtitle_language_code') or '?'} {sub_codec}"
        external = sub.get("subtitle_location") == "external"
        image_sub = sub_codec in IMAGE_SUBS
        if external and sub_codec not in SUB_EXT:
            raise ClipError(f"external subtitle format {sub_codec!r} isn't supported (text only: srt, ass, vtt)",
                            public="This subtitle track can't be burned in. Pick another or turn subtitles off.")
        if sub_codec not in TEXT_SUBS and not image_sub:
            raise ClipError(f"unsupported subtitle format {sub_codec!r}",
                            public="This subtitle track can't be burned in. Pick another or turn subtitles off.")
        if external:
            sub_desc += f", external (Plex stream {sub.get('id')})"
        else:
            sub_desc += f", subtitle track {sub_pos}" + (
                f" (image, overlay on {sub_canvas(*item.size)} canvas)" if image_sub else "")

    if audio_index is None:
        a_idx, a_desc = pick_audio(item.src, sd, item.part["streams"])
    else:
        tracks = audio_tracks(item.src)
        if not 0 <= int(audio_index) < len(tracks):
            raise ClipError(f"audio track {audio_index}: file has {len(tracks)} audio tracks")
        a_idx = int(audio_index)
        a_desc = audio_desc(tracks[a_idx])

    notes = []
    folder = title_folder(item.show, item.year)
    if not str(item.year or "").isdigit():
        notes.append(f"no year for {item.show!r}; folder has no suffix")
    saved = saved or datetime.now().astimezone()
    # Vault: date-first, so a show's folder sorts by when clips were made.
    vault_name = "_".join(x for x in [
        saved.strftime("%Y-%m-%d_%H-%M-%S"), title_slug(item.show), item.ep,
        hms(start, "-")] if x) + ".mp4"
    if dest == "vault":
        target, staging = os.path.join(CLIPS, item.top, folder, vault_name), VAULT_STAGING
    else:
        # Temporary clips: the admin's filename template, title first by
        # default. The save date is in creation_time.
        md = item.md or {}
        is_ep = item.kind == "episode"
        try:
            share_name = clip_filename(
                DEFAULT_TEMPLATE, title=item.show, year=item.year,
                season=md.get("parent_media_index") if is_ep else None,
                episode=md.get("media_index") if is_ep else None,
                episode_title=md.get("title", "") if is_ep else "", start=start, saved=saved)
        except (ValueError, TypeError, KeyError):
            share_name = vault_name
        target, staging = os.path.join(SHARE, share_name), SHARE_STAGING
    # Times only: no Plex GUID or other server traces in exported files.
    comment = f"{short_time(start)}–{short_time(end)}"

    return Plan(item=item, start=start, end=end, dest=dest, encoder=encoder,
                quality=S.get("quality") if quality is None else int(quality),
                a_idx=a_idx, a_desc=a_desc, sub=sub, sub_pos=sub_pos, sub_codec=sub_codec,
                image_sub=image_sub, sub_desc=sub_desc, saved=saved, target=target,
                staging=staging, comment=comment, notes=notes, height=height, attrib=attrib,
                vault_name=vault_name, kbps=int(kbps or 0), akbps=int(akbps or 0))


def _gif_plan(item, start, end, dest, saved, caption):
    import gif as G
    too_long = G.check_length(end - start)
    if too_long:
        raise ClipError(too_long)
    if dest not in ("vault", "share"):
        raise ClipError(f"unknown destination {dest!r}")
    try:
        lines = G.clean_caption(caption, start, end)
    except (ValueError, TypeError, KeyError) as e:
        raise ClipError(f"caption: {e}") from e
    saved = saved or datetime.now().astimezone()
    vault_name = "_".join(x for x in [
        saved.strftime("%Y-%m-%d_%H-%M-%S"), title_slug(item.show), item.ep, hms(start, "-")] if x) + ".gif"
    if dest == "vault":
        target, staging = os.path.join(CLIPS, item.top, title_folder(item.show, item.year), vault_name), VAULT_STAGING
    else:
        md = item.md or {}
        is_ep = item.kind == "episode"
        try:
            name = clip_filename(
                DEFAULT_TEMPLATE, title=item.show, year=item.year,
                season=md.get("parent_media_index") if is_ep else None,
                episode=md.get("media_index") if is_ep else None,
                episode_title=md.get("title", "") if is_ep else "", start=start, saved=saved)
            name = os.path.splitext(name)[0] + ".gif"
        except (ValueError, TypeError, KeyError):
            name = vault_name
        target, staging = os.path.join(SHARE, name), SHARE_STAGING
    return Plan(item=item, start=start, end=end, dest=dest, encoder="gif", quality=0,
                a_idx=None, a_desc="none (GIF)", sub=None, sub_pos=None, sub_codec="", image_sub=False,
                sub_desc="caption" if lines else "off", saved=saved, target=target, staging=staging,
                comment=f"{short_time(start)}–{short_time(end)}", height=G.GIF_WIDTH, attrib=None,
                vault_name=vault_name, fmt="gif", caption=lines)


# ---------- keep in vault ----------

def keep_copy(share_path, target, staging=VAULT_STAGING):
    """Copy a finished share clip into the vault without re-cutting it.
    target is the wanted vault path (a Plan is also accepted, for older
    callers). No item or probe needed, so it works for a clip restored from
    its record after a restart (Recent clips).
    /share and /clips are different filesystems, so copy into the vault's
    staging folder first, then rename into place (atomic, like encode()).
    Returns the final path."""
    if isinstance(target, Plan):
        staging, target = target.staging, target.target
    final = unique_path(target)
    staged = os.path.join(staging, os.path.basename(final))
    os.makedirs(staging, exist_ok=True)
    os.makedirs(os.path.dirname(final), exist_ok=True)
    try:
        shutil.copyfile(share_path, staged)
        os.replace(staged, final)
    except OSError as e:
        if os.path.exists(staged):
            os.remove(staged)
        raise ClipError(f"couldn't copy the clip into the vault: {e}", status=500) from e
    return final


# ---------- encode ----------

def gif_rate(fps):
    import gif as G
    return G.gif_fps(fps)


def preview_codec_args(encoder, fps):
    """Video codec options for a preview: small, quick, a keyframe about
    every half second so the page can seek (scrub) without waiting, no
    B-frames. libx264 is the fallback when Quick Sync can't open. libx264
    runs at CRF 23, not 30: its 30 comes out at about half NVENC's bitrate at
    cq 30, with visible compression artefacts. ipratio=1.0 gives the
    keyframes the same quality as the frames between them: x264's default
    (1.4) makes the picture sharpen at each half-second keyframe, a visible
    pulse that a lower CRF alone doesn't reduce (2.1 dB jump at CRF 30, 25
    and 23; 1.0 dB with ipratio=1.0). Keyframe placement is unaffected."""
    try:
        num, _, den = str(fps).partition("/")
        g = max(1, round(float(num) / float(den or 1) * 0.5))
    except (ValueError, ZeroDivisionError):
        g = 12
    if encoder == "libvpx-vp9":     # test setups only: Playwright's Chromium can't play H.264
        return ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8", "-crf", "40", "-b:v", "0",
                "-g", str(g), "-pix_fmt", "yuv420p"]
    if encoder == "libx264":
        return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-x264-params", "ipratio=1.0",
                "-g", str(g), "-keyint_min", str(g), "-sc_threshold", "0", "-bf", "0", "-pix_fmt", "yuv420p"]
    # Quick Sync and VA-API: constant QP with keyframes at the same QP as the
    # frames between them (ffmpeg's default i_qfactor of 0.8 gives keyframes
    # a lower QP, the same half-second pulse as x264's ipratio). Not ICQ on
    # Quick Sync: at 30 it shows artefacts and pulses (393 kbps on a DVD rip),
    # and it has no keyframe offset to set. QP 24 by measurement: it
    # spends about libx264's bitrate on a film and NVENC's on the DVD rip,
    # with the least pulse.
    same_qp = ["-i_qfactor", "1", "-i_qoffset", "0"]
    if E.is_vaapi(encoder):
        return ["-c:v", encoder, "-rc_mode", "CQP", "-qp", str(PREVIEW_QP["vaapi"]), *same_qp,
                *E.low_power_args(encoder), "-g", str(g), "-bf", "0"]
    if E.is_nvenc(encoder):
        return ["-c:v", encoder, "-preset", "p2", "-rc", "vbr", "-cq", "30", "-b:v", "0", "-g", str(g), "-bf", "0"]
    # -q:v puts h264_qsv in CQP (-global_quality alone is ICQ).
    return ["-c:v", encoder, "-preset", "veryfast", "-q:v", str(PREVIEW_QP["qsv"]), *same_qp,
            "-g", str(g), "-bf", "0"]


def build_cmd(p, work, out_path, sub_text=None, audio_af=None, preview=None, hw=False):
    """The ffmpeg command for plan p. Creates the source symlink in work
    (text subs); returns (cmd, path the external sub must be downloaded to).
    sub_text: a small file already holding the chosen embedded text track
    (the dialogue index's stored copy, stored_sub_track); burned from that
    instead of the source file, so libass doesn't read the whole MKV.
    preview: an encoder name for a video preview (preview_codec_args):
    quick settings, AAC 128k audio (through audio_af), no title tags.
    hw: decode on the GPU and shrink there to the output size (hw_scale);
    the caller checks hw_decode_why_not first and retries without on failure."""
    item = p.item
    # Order: tone-map first (pixels only), then subtitles, so burned-in text
    # is drawn in SDR and not dimmed by the tone-map.
    # Shrink to the output size before tone-mapping: the float tone-map is
    # most of the CPU, and at 4K -> 720p it would do ~9x the pixels it needs.
    # The later scale in tail is then a no-op. Image subs shrink too, with
    # their canvas scaled by the same factor to a size fixed up front (a
    # mid-stream canvas resize crashes ffmpeg, exit -11). At full 4K the
    # float tone-map plus the overlay's wait on the sparse PGS track held
    # ~6.8 GB until the container's memory limit killed it (a 4K film,
    # 3840x1744, English PGS, a 4 s clip).
    # Image subs are seeked with the input, so a line already on screen at
    # START would be skipped. Start PRE seconds early and drop those seconds
    # after filtering (output -ss), so it is caught.
    # Only as far back as the picture on screen at Start began (pgs_pre_roll).
    pre_roll = pgs_pre_roll(item.src, p.sub_pos, p.start, getattr(item, "start0", 0.0)) if p.image_sub else 0
    # A TS source reads from the keyframe before Start (keyframe_lead) and
    # trims after the filters, the same way. A GIF preview reads early too
    # but picks its frames by time (gif.grid_chain), so it has no trim.
    gif_pv = bool(getattr(p, "gif_preview", False))
    ts_lead = keyframe_lead(item, p.start)
    if not gif_pv:
        pre_roll = max(pre_roll, ts_lead)
        # A retry after a TS read that landed on a broken sound frame
        # (TS_REREAD, _encode): the same clip, read a little earlier.
        if ts_lead and getattr(p, "ts_read_early", 0.0):
            pre_roll = min(p.start, pre_roll + p.ts_read_early)
    read_from = p.start - (ts_lead if gif_pv else pre_roll)
    img_scale, sub_scale = image_sub_scales(item.size, p.height, item.sar) if p.image_sub else ([], [])
    # GPU decode: the GPU does the shrink (to the same out_size numbers), so
    # the frames reach the tone-map and the overlay at the size they did.
    dl = hw_scale(item, *out_size(item.size, p.height, item.sar)) if hw else []
    if dl:
        vf = [TONEMAP] if item.hdr else []
    else:
        vf = ((img_scale + [TONEMAP]) if p.image_sub else [scale_filter(p.height, item.size, item.sar), TONEMAP]) if item.hdr else img_scale
    # Interlaced sources: DVD TV rips and DVR recordings would come out
    # combed and tagged progressive. One frame out per frame in (bwdif's
    # send_frame: the frame rate stays), every frame of a file whose
    # container says interlaced (DVDs often don't mark their frames: 0 of
    # 182 on one combed anime ending), before anything scales the two fields
    # together. Never with GPU decode (hw_decode_why_not keeps these on the CPU).
    vf = deinterlace(item) + vf
    sub_file = None
    if p.sub is not None and not p.image_sub:
        # Work folder with simple names, so filter arguments need no escaping
        # (real paths have spaces, apostrophes, colons, commas).
        fontdir = os.path.join(work, "fonts")
        if p.sub.get("subtitle_location") == "external":
            sub_file = os.path.join(work, "ext" + SUB_EXT[p.sub_codec])
            sub_src = f"filename={sub_file}"
        elif sub_text:
            sub_src = f"filename={sub_text}"
        else:
            link = os.path.join(work, "src" + os.path.splitext(item.src)[1])
            if not os.path.lexists(link):      # a preview retried with another encoder
                os.symlink(item.src, link)
            sub_src = f"filename={link}:si={p.sub_pos}"
        # Input seeking restarts timestamps at 0; shift them back to source
        # time so the subtitle filter (which reads the whole track) lines up,
        # then restart at 0 for the output. Source time is the clock of the
        # file the lines come from: a sidecar and the index's stored copy
        # count from the file's start; the stretch read (range.ass, -copyts)
        # and libass reading the source itself use the file's own clock,
        # which on a TS/M2TS (or the odd MKV) starts at start0, not 0 (else
        # the lines land start0 seconds late, or never).
        own_clock = p.sub.get("subtitle_location") != "external" and (
            not sub_text or os.path.basename(sub_text) == "range.ass")
        sub_shift = read_from + (getattr(item, "start0", 0.0) if own_clock else 0.0)
        # Back to the read's own clock after: with a TS lead the output's
        # -ss trims the early seconds, so the first frame mustn't be rebased.
        vf += [f"setpts=PTS+{ff_secs(sub_shift)}/TB",
               f"subtitles={sub_src}:fontsdir={fontdir}",
               f"setpts=PTS-{ff_secs(sub_shift)}/TB" if pre_roll else "setpts=PTS-STARTPTS"]
    # A GIF's preview moves at the GIF's frame rate, so it looks like the GIF.
    out_fps = gif_rate(item.fps) if getattr(p, "gif_preview", False) else (getattr(p, "out_fps", None) or item.fps)
    # A GIF preview's pick (gif.grid_chain keep) drops every frame past the
    # stretch, so the output's -t is never reached and ffmpeg would decode
    # the rest of the film: "Rendering preview · 96%" until the watchdog
    # calls it stalled. So the read stops a little past the stretch too.
    read_cap = (["-t", ff_secs(p.end - p.start + 0.5 + ts_lead)]     # no subtitles in a GIF preview: no pre-roll
                if getattr(p, "gif_preview", False) else [])
    # GPU decode has already shrunk to the output size (hw_scale), so the CPU
    # scale would only copy the frames. On AMD (VA-API, radeonsi) that copy
    # of a GPU-scaled SD frame loses all colour: a DVD rip came out solid
    # green on every encoder, while the same frames straight to the encoder
    # were fine and Intel never showed it. Only the square-pixel flag is left
    # to set.
    tail = ["setsar=1" if dl else scale_filter(p.height, item.size, item.sar),
            f"fps={out_fps}"]   # format=nv12 last, after the attribution
    # Input seeking leaves the first kept frame a few ms after 0, and the
    # plain chain would then show it twice (frames 2074, 2074, 2075 … where
    # the burned-in chain, which rebases after the subtitles, gives 2074,
    # 2075, 2076). Rebased here too. Not with an early start trimmed after
    # the filters (pre-roll), where 0 is that earlier point, nor for a GIF
    # preview, whose pick works in source times.
    if not (p.sub is not None and not p.image_sub) and not pre_roll and not getattr(p, "gif_preview", False):
        tail.insert(0, "setpts=PTS-STARTPTS")
    if getattr(p, "gif_preview", False):
        # The GIF's own frame grid (gif.grid_chain), so the preview shows the
        # frames the GIF will have wherever Start lands in the rendered
        # stretch. Each frame's time goes to the page (render_preview's
        # on_frames), which loops on exactly the GIF's frames; the stretch's
        # end is picked here too, so the list and the video agree.
        import gif as G
        # The GIF's black bars off too (gif.detect_bars, render_preview), at
        # the preview's scale, so the pane shows the GIF's shape.
        pv_crop = G.scaled_crop_filter(getattr(p, "gif_crop", None), item.size)
        tail = [tail[0], *([pv_crop] if pv_crop else []),
                *G.grid_chain(item.src, read_from, item.fps, frames=os.path.join(work, "frames.txt"),
                              keep=(p.start, p.end), slop=G.mixed_slop(item, p.start, p.end)),
                f"fps={out_fps}"]     # an MP4 at a steady rate; one in, one out after the pick (tested)
    # The encoder's own needs (encoders.py): VA-API takes frames uploaded to
    # its device at the very end, after everything the CPU draws.
    venc = preview or p.encoder
    nv12 = "format=nv12" + E.upload_filter(venc)
    label_in, label = [], None
    if p.attrib:
        ow, oh = out_size(item.size, p.height, item.sar)
        png, margin, _ = A.render(item, p.start, p.attrib, ow, oh, os.path.join(work, "label.png"))
        # A looped still, as long as the clip; its own input options, so it
        # goes right after the source's -i and before the output's -ss/-t.
        label_in = ["-loop", "1", "-framerate", item.fps, "-t", ff_secs(p.end - p.start), "-i", png]
        label = (margin,)

    def finish(base):
        """base: the graph so far, ending in [base]. Lays the label over it."""
        if not label:
            return base.replace("[base]", f",{nv12}[out]") if base.endswith("[base]") else base
        lc = A.label_chain(p.attrib, p.end - p.start, pre_roll)
        return (f"{base};[1:v]{lc}[lab];"
                f"[base][lab]overlay={A.overlay_xy(p.attrib, label[0])}:eof_action=pass,{nv12}[out]")
    if p.image_sub:
        # Image subs (PGS) come from the same input, so input seeking moves
        # them in step with the video: no timestamp shift needed. The sub
        # canvas is the disc's frame (e.g. 1920x1080) while the video may be
        # cropped (1920x1038, say), so centre the canvas on the frame.
        # Only the subtitle branch needs the early seconds: the video drops
        # them before the tone-map (select), so they aren't filtered just to
        # be thrown away. Same frames out as dropping them at the end (checked
        # frame by frame), about 2.7x faster on PGS + HDR.
        pre = ",".join(dl + ([f"select='gte(t,{ff_secs(pre_roll)})'"] if pre_roll else []) + vf) or "null"
        # HDR discs author subtitle "white" dim (around 75%) so it doesn't
        # glare on an HDR TV; on SDR output that reads as grey. Lift it.
        sub_fx = ",".join(sub_scale + (["lutrgb=r=clipval*1.35:g=clipval*1.35:b=clipval*1.35"]
                                       if item.hdr else [])) or "null"
        graph = finish(f"[0:V:0]{pre}[v];[0:s:{p.sub_pos}]{sub_fx}[s];"
                       f"[v][s]overlay=(W-w)/2:(H-h)/2:eof_action=pass,"
                       + ",".join(tail) + "[base]")
        video_args = ["-filter_complex", graph, "-map", "[out]"]
    elif label:
        video_args = ["-filter_complex", finish("[0:V:0]" + ",".join(dl + vf + tail) + "[base]"), "-map", "[out]"]
    else:
        video_args = ["-map", "0:V:0", "-vf", ",".join(dl + vf + tail + [nv12])]
    # PGS tracks often need a deeper probe to learn their canvas size.
    probe_args = ["-canvas_size", sub_canvas(*item.size)] if p.image_sub else []
    # Tag tone-mapped output as SDR BT.709 so players don't guess.
    color_tags = (["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709"]
                  if item.hdr else [])

    # Dolby Vision profile 7 carries a 1080p enhancement layer (NAL type 63)
    # and its RPUs (62) in the same track. After some seeks the decoder hands
    # those 1080p frames to the 4K graph, which buffers them until ffmpeg is
    # OOM-killed (54 GB on one 4K film). Drop both before
    # decoding; the HDR10 base layer tone-maps like any other HDR file.
    dv_strip = (["-bsf:v", "filter_units=remove_types=62|63"]
                if item.dovi and str(item.dovi.get("dv_profile")) == "7" else [])

    # A GIF's preview has no sound: the page plays it muted, and reading the
    # audio would make a GIF preview fail on a track that can't be decoded
    # ("This audio track can't be read" on a GIF, whose export never touches
    # the audio).
    silent = bool(getattr(p, "gif_preview", False))
    # Image subs with sound: the audio comes from a second read of the same
    # file. ffmpeg 5.1 turns an image subtitle track into video frames and
    # makes a new full-size frame each time any packet of that input is
    # read. TrueHD sends a packet about every 0.8 ms, so with one input the
    # subtitle branch makes ~1000 canvas frames a second (25,008 for 25 s of
    # a TV episode): the overlay falls behind, frames pile up and an 8 GB
    # container limit kills ffmpeg ("ran out of memory"). The second input is
    # seeked to the same point so it stays in step, and nothing maps the
    # first input's audio, so ffmpeg never reads its packets (4 subtitle
    # frames for 10 s). -discard:a all is a guard: a later -map 0:a errors
    # instead of quietly bringing the flood back. The clip's stretch is read
    # twice; still small.
    split_audio = bool(p.image_sub) and not silent
    seek_in = ["-ss", ff_secs(read_from)]
    audio_in = [*seek_in, "-i", item.src] if split_audio else []
    a_map = f"{2 if label_in else 1}:a:{p.a_idx}" if split_audio else f"0:a:{p.a_idx}"
    cmd = [
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "warning",
        "-nostats", "-progress", "pipe:1", "-y",
        *probe_args, *dv_strip, *(hw_input_args() if dl else []), *E.device_args(venc),
        *(["-discard:a", "all"] if split_audio else []),
        # A GIF preview maps only the picture: on TS it keeps the file's
        # clock (cuts.read_args), which gif.grid_chain's shift converts from.
        *(G.CU.read_args(item.src) if gif_pv else []),
        *seek_in, *read_cap, "-i", item.src, *label_in, *audio_in,
        *(["-ss", ff_secs(pre_roll)] if pre_roll else []), "-t", ff_secs(p.end - p.start),
        *video_args, *([] if silent else ["-map", a_map]),
        *(preview_codec_args(preview, out_fps) if preview else
          E.export_args(p.encoder, p.quality, getattr(p, "kbps", 0))),
        *color_tags,
        *(["-an"] if silent else [
            # (Opus only with the VP9 test encoder: Playwright's Chromium has no AAC either.)
            "-c:a", "libopus" if preview == "libvpx-vp9" else "aac",
            "-b:a", "128k" if preview else f"{p.akbps}k" if getattr(p, "akbps", 0) else "192k",
            *(["-af", audio_af] if audio_af else ["-ac", "2"])]),
        "-map_metadata", "-1", "-map_chapters", "-1",
        *([] if preview else ["-metadata", f"title={item.tag_title}", "-metadata", f"comment={p.comment}"]),
        "-metadata", "creation_time=" + p.saved.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "-movflags", "+faststart", out_path,
    ]
    return cmd, sub_file


_ASS_JUNK = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def clean_ass_text(text):
    """An ASS track's text without control characters (tabs and line ends
    stay). A Matroska track's header can end in a NUL byte, which ffmpeg
    copies into the .ass it writes; ffmpeg then reads no lines at all from
    that file, so a burn-in from it draws nothing and says nothing."""
    return _ASS_JUNK.sub("", text)


def stored_sub_track(p, work):
    """Write the plan's embedded text subtitle track from the dialogue
    index's stored raw copy (indexer.load_raw, keyed by path + modified
    time, so it's this exact file) into work as sub.ass. Returns its path,
    or None (image or external track, no stored copy, unreadable)."""
    if p.sub is None or p.image_sub or p.sub.get("subtitle_location") == "external":
        return None
    try:
        import indexer   # imports clipper itself: import here, not at the top
        rec = indexer.load_raw(indexer.file_key(p.item.src)[0])
        text = ((rec or {}).get("tracks") or {}).get(str(p.sub.get("id")))
        if not text or "[Events]" not in text:
            return None
        path = os.path.join(work, "sub.ass")
        with open(path, "w", encoding="utf-8") as f:
            f.write(clean_ass_text(text))
        return path
    except Exception:   # any trouble: burn from the source
        return None


SUB_LOOKBACK = 10.0     # seconds before Start a stretch read starts (a line already on screen)


def _sub_track_name(p):
    """The track for the subtitle log lines: the media server's stream ID,
    or its position in the file when there is none (hwtest.py)."""
    sid = (p.sub or {}).get("id")
    return sid if sid is not None else f"at position {p.sub_pos}"


def range_sub_track(p, work, timeout=120, on_proc=None, cancelled=None, prio=("nice", "-n", "5")):
    """No stored copy of the plan's embedded text track (stored_sub_track):
    read just the clip's stretch of it into work as range.ass, in source
    time, so the subtitles filter never reads the whole file (the stored
    copy can be missing, e.g. a file changed since it was indexed, and a 4K
    remux would then read tens of GB before the first frame).
    The lines sit beside the video in the file, so a seek to just before
    Start reaches them. The video is copied alongside to a frame list
    (framecrc: each packet's time, nothing decoded) only to see where the
    read has got to: ffmpeg's own progress counts from where the read
    began, not in source time, and a subtitle track alone says nothing
    through a quiet stretch. Once a video packet is past End, ffmpeg is told
    to finish. Matroska's seek also steps back to the line on screen at the
    seek point. A line held from more than SUB_LOOKBACK before Start
    elsewhere can be missed. Returns its path, or
    None (image or sidecar track, no lines, trouble, cancelled or out of time)."""
    if p.sub is None or p.image_sub or p.sub.get("subtitle_location") == "external" or p.sub_pos is None:
        return None
    path = os.path.join(work, "range.ass")
    ss = max(0.0, p.start - SUB_LOOKBACK)
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-copyts", "-ss", ff_secs(ss), "-i", p.item.src,
           "-map", f"0:s:{int(p.sub_pos)}", "-c:s", "ass", path,
           "-map", "0:V:0", "-c", "copy", "-f", "framecrc", "-"]
    t0, late, reached = time.monotonic(), False, None
    log = logging.getLogger("uvicorn.error")
    err_path = os.path.join(work, "range.log")
    try:
        with open(err_path, "w") as err_f:
            proc = subprocess.Popen([*prio, *cmd], stdout=subprocess.PIPE, stderr=err_f,
                                    text=True, errors="replace", start_new_session=True)
    except OSError as e:
        log.warning("subtitles: stretch read of %s failed to start: %s", os.path.basename(p.item.src), e)
        return None
    if on_proc:
        on_proc(proc)

    def out_of_time():
        nonlocal late
        late = True
        stop(proc)
    timer = threading.Timer(timeout, out_of_time)
    timer.daemon = True
    timer.start()
    tb = 1 / 1000
    try:
        for line in proc.stdout:
            if line.startswith("#tb 0:"):
                num, _, den = line.split(":", 1)[1].strip().partition("/")
                try:
                    tb = int(num) / int(den)
                except (ValueError, ZeroDivisionError):
                    pass
            elif line.startswith("0,"):
                f = line.split(",")
                try:
                    reached = int(f[2]) * tb
                except (IndexError, ValueError):
                    continue
                if reached >= p.end + getattr(p.item, "start0", 0.0) + 1:     # the file's clock (-copyts)
                    proc.send_signal(signal.SIGINT)     # past End: finish the file and stop reading
                    break
        try:
            proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            stop(proc)
            proc.communicate()
    finally:
        timer.cancel()
    if cancelled and cancelled():
        return None
    took = time.monotonic() - t0
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
        ok = "[Events]" in text
        if ok and _ASS_JUNK.search(text):       # a NUL from the track's header: unreadable as written
            with open(path, "w", encoding="utf-8") as f:
                f.write(clean_ass_text(text))
    except OSError:
        ok = False
    name = os.path.basename(p.item.src)
    if late or not ok:
        try:
            with open(err_path, errors="replace") as f:
                err = f.read().strip()[-200:]
        except OSError:
            err = ""
        log.warning("subtitles: no stored copy of track %s in %s, and the stretch read %s after %.1f s%s",
                    _sub_track_name(p), name, "ran out of time" if late else "failed", took,
                    "" if late else f": {err}")
        return None
    log.info("subtitles: no stored copy of track %s in %s; read %s-%s of it in %.1f s",
             _sub_track_name(p), name, short_time(ss),
             short_time(reached - getattr(p.item, "start0", 0.0) if reached is not None else p.end), took)
    return path


# Preview watchdog: without it a stuck preview sits at "Rendering preview ·
# 0%" until a setting is changed. A render run that makes no progress for
# PREVIEW_STALL seconds is stopped and tried again once (on the CPU); a
# second stall fails the preview ("Preview stalled") instead of spinning
# forever. The steps before the video (the subtitle stretch, loudness,
# fonts, a sidecar's download) each have their own limit of the same
# length, so none can hold it at 0% for minutes either.
PREVIEW_STALL = 10.0


# An export with no progress this long is stopped (one hung ffmpeg would
# hold the only encode worker for every user). Generous: a 4K tone-map at
# nice 19 on a busy CPU can go a long time between frames, and the first
# frame can wait on a subtitle read.
EXPORT_STALL = 180.0


class _Stall:
    def __init__(self, limit=None, name="preview-watch"):
        self.limit = limit
        self.t0 = self.last = time.monotonic()
        self.proc = None
        self.hit = False
        self.first = None           # seconds from the start to the first progress
        self.done = threading.Event()
        threading.Thread(target=self._watch, daemon=True, name=name).start()

    def kick(self):
        now = time.monotonic()
        if self.first is None:
            self.first = now - self.t0
        self.last = now

    def run(self, proc):
        """A render run starts: the whole window from now."""
        self.last = time.monotonic()
        self.hit = False
        self.proc = proc

    def _watch(self):
        while not self.done.wait(0.25):
            pr = self.proc
            limit = PREVIEW_STALL if self.limit is None else self.limit
            if pr is not None and pr.poll() is None and time.monotonic() - self.last > limit:
                self.hit = True
                stop(pr)


def _first_pts(path, stream):
    """The time of a stream's first packet (seconds), or None."""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", stream, "-show_entries", "packet=pts_time",
                            "-read_intervals", "%+#1", "-of", "csv=p=0", path],
                           capture_output=True, text=True, timeout=20)
        return float(r.stdout.strip().split("\n")[0].strip(","))
    except (ValueError, IndexError, OSError, subprocess.SubprocessError):
        return None


def preview_parts(path):
    """A finished preview repacked as two files, picture and sound, each in
    pieces (fragmented MP4), next to it: path + ".v.mp4" and ".a.mp4".
    Nothing is re-encoded. The page feeds them to one player and gives it
    the sound only up to End, so no sound past End exists for an output's
    delay to play (with one file, Bluetooth runs the preview past End
    whatever is muted or timed). Answers {"video", "audio", "v_off",
    "a_off"}: the paths and what to add to each file's times to get the
    preview's own (ffmpeg starts each file at 0, and a sound track's first
    packet sits a little before 0 in the original). None when the preview
    has no sound or the repack fails: the page then plays the one file."""
    v0, a0 = _first_pts(path, "v:0"), _first_pts(path, "a:0")
    if v0 is None or a0 is None:
        return None
    out = {"video": path + ".v.mp4", "audio": path + ".a.mp4"}
    jobs = ((out["video"], "0:v:0", ["-movflags", "+frag_keyframe+empty_moov+default_base_moof"]),
            # Sound has no keyframes to split on: a piece each half second.
            (out["audio"], "0:a:0", ["-movflags", "+empty_moov+default_base_moof", "-frag_duration", "500000"]))
    try:
        for dst, m, flags in jobs:
            r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", path,
                                "-map", m, "-c", "copy", "-map_metadata", "-1", *flags, "-f", "mp4", dst + ".part"],
                               capture_output=True, text=True, timeout=60)
            if r.returncode != 0:
                raise OSError(r.stderr.strip()[-300:])
            os.replace(dst + ".part", dst)
        v1, a1 = _first_pts(out["video"], "v:0"), _first_pts(out["audio"], "a:0")
        if v1 is None or a1 is None:
            raise OSError("no packets in a part")
    except (OSError, subprocess.SubprocessError) as e:
        logging.getLogger("uvicorn.error").warning("preview parts failed (the page plays the one file): %s", e)
        for dst in out.values():
            for f in (dst, dst + ".part"):
                try:
                    os.remove(f)
                except OSError:
                    pass
        return None
    return {**out, "v_off": round(v0 - v1, 6), "a_off": round(a0 - a1, 6)}


def render_preview(p, out_path, on_progress=None, on_proc=None, cancelled=None, on_retry=None, on_frames=None):
    """A video preview of plan p (height PREVIEW_HEIGHT) into out_path:
    the export's picture (tone-map, subtitles burned in as set) and sound
    (the same downmix and loudness), no attribution (the page draws that
    over it). Tries the export encoder's H.264 (or PREVIEW_ENCODER), then libx264. Raises ClipError /
    Cancelled like encode(). A GIF preview also hands on_frames the source
    time of each frame it holds (seconds; the first is the video's 0)."""
    work = tempfile.mkdtemp(prefix="pv-")
    watch = _Stall()
    try:
        sub_text = stored_sub_track(p, work)
        if sub_text is None and p.sub is not None and not p.image_sub \
                and p.sub.get("subtitle_location") != "external":
            sub_text = range_sub_track(p, work, timeout=PREVIEW_STALL, on_proc=on_proc, cancelled=cancelled)
            if cancelled and cancelled():
                raise Cancelled()
            if sub_text is None:
                # Never the whole-file read in a preview: with no progress
                # until the whole track is read, it could only stall.
                raise ClipError("Couldn't read the subtitles for this stretch.", status=500)
        audio_af = None
        if getattr(p, "gif_preview", False):
            # Bars over the stretch the page asked for (the clip and its 2 s
            # either side): the export reads the same window (gif.crop_window).
            import gif as G
            p.gif_crop = G.detect_bars(p.item, p.start, p.end, on_proc=on_proc, cancelled=cancelled)
            if cancelled and cancelled():
                raise Cancelled()
        if not getattr(p, "gif_preview", False):      # a GIF's preview is silent: its audio is never read
            check_audio(p)          # an undecodable track would only stall
            try:
                audio_af, _ = audio_chain(p.item.src, p.a_idx, p.start, p.end, S.LOUDNESS_TARGET,
                                          timeout=PREVIEW_STALL)
            except Exception:
                audio_af = None
        why = hw_decode_why_not(p.item)
        # GPU decode first when it applies; a failure retries on the CPU with
        # the same encoder, then libx264 is the last resort.
        pv_enc = PREVIEW_ENCODER or E.preview_encoder()
        attempts = ([(True, pv_enc)] if not why else []) + [(False, pv_enc)]
        if pv_enc != "libx264":
            attempts.append((False, "libx264"))
        total, err, stalls, stalled = max(.1, p.end - p.start), None, 0, False
        prog = lambda f: (watch.kick(), on_progress and on_progress(f))
        n = -1
        while n + 1 < len(attempts):
            n += 1
            hw, enc = attempts[n]
            t0 = time.monotonic()
            cmd, sub_file = build_cmd(p, work, out_path, sub_text=sub_text, audio_af=audio_af, preview=enc, hw=hw)
            if n == 0:
                if sub_file:
                    fetch_plex_stream(p.sub.get("id"), sub_file, timeout=PREVIEW_STALL, lang=p.sub.get("subtitle_language_code"))
                    os.makedirs(os.path.join(work, "fonts"))
                elif p.sub is not None and not p.image_sub:
                    extract_fonts(p.item.src, work, timeout=PREVIEW_STALL)
            if cancelled and cancelled():
                raise Cancelled()
            log_path = os.path.join(work, f"ffmpeg-{n}.log")
            seen = 0
            with open(log_path, "w") as log:
                # Someone is waiting on it: below normal, above exports (nice 19).
                proc = subprocess.Popen(["nice", "-n", "5", *cmd], stdout=subprocess.PIPE, stderr=log,
                                        text=True, errors="replace", start_new_session=True)
                watch.run(proc)
                if on_proc:
                    on_proc(proc)
                for line in proc.stdout:
                    key, _, val = line.strip().partition("=")
                    # Progress is the time moving on, not a report arriving
                    # (ffmpeg reports twice a second even with no frame out).
                    if key == "out_time_us" and val.isdigit() and int(val) > seen:
                        seen = int(val)
                        prog(min(1.0, seen / 1e6 / total))
                rc = proc.wait()
                proc.stdout.close()
            watch.proc = None
            if cancelled and cancelled():
                raise Cancelled()
            if rc == 0:
                _decode_log("preview", p, hw, why, time.monotonic() - t0, first=watch.first, enc=enc)
                if on_frames and getattr(p, "gif_preview", False):
                    import gif as G
                    try:
                        with open(os.path.join(work, "frames.txt")) as f:
                            on_frames(G.parse_frames(f.read()))
                    except OSError:
                        on_frames([])
                if on_progress:
                    on_progress(1.0)
                return out_path
            with open(log_path, errors="replace") as f:
                err = "\n".join(f.read().strip().splitlines()[-4:])
            stalled = watch.hit
            if stalled:
                stalls += 1
                logging.getLogger("uvicorn.error").warning(
                    "video preview: no progress for %.0f s on %s (%s, %s)%s", PREVIEW_STALL,
                    os.path.basename(p.item.src), "GPU" if hw else "CPU", enc,
                    "; trying again on the CPU" if stalls == 1 else "; giving up")
                if stalls > 1:
                    break
                if n + 1 >= len(attempts):              # no other way left: the same, once more
                    attempts.append((False, enc))
                why = f"no progress for {PREVIEW_STALL:.0f} s"
                watch.first = None
                if on_progress:
                    on_progress(0.0)                    # before the retry flag, so the page sees both together
                if on_retry:
                    on_retry()
                continue
            if rc < 0 and not (crashed(rc) and (hw or E.is_hardware(enc))):
                break                       # killed (a newer preview, or memory): don't retry
            if rc > 0 and output_error(err):
                break                       # couldn't write the file: another run won't either
            # A crash on CPU decode can only be the hardware encoder's (a GPU
            # driver fault): libx264 next, as for a logged encoder error. A
            # crash with GPU decode on retries on the CPU with the same encoder
            # first, below.
            if E.is_hardware(enc) and ((encoder_error(err) and not gpu_error(err)) or (crashed(rc) and not hw)):
                # The hardware encoder failed, not decoding: skip the other
                # runs with that encoder, straight to libx264 (decode as it was).
                logging.getLogger("uvicorn.error").warning("video encode: %s failed on a preview of %s, using libx264: %s",
                                                           enc, os.path.basename(p.item.src), err.replace("\n", " | "))
                attempts[n + 1:] = [(hw, "libx264")]
                continue
            if hw:
                why = "GPU run failed: " + ((err.splitlines() or [""])[-1][:120] or f"ffmpeg crashed ({rc})")
                if gpu_error(err) or crashed(rc):
                    p.item.hw_failed = True
                logging.getLogger("uvicorn.error").warning("video decode: GPU run failed on %s, retrying on the CPU: %s",
                                                           os.path.basename(p.item.src), err.replace("\n", " | "))
        if stalled:
            e = ClipError("Preview stalled", status=504)
            e.diag = {"stalls": stalls, "ffmpeg": err}
            raise e
        raise ClipError(f"preview render failed: {err or rc}", status=500)
    finally:
        watch.done.set()
        shutil.rmtree(work, ignore_errors=True)


def _decode_log(kind, p, hw, why, secs, first=None, enc=None):
    """One line per finished preview or export: how the video was decoded and
    how long the ffmpeg run took, to compare GPU and CPU on the server; for
    a preview also how long until it first moved (to tune PREVIEW_STALL)."""
    logging.getLogger("uvicorn.error").info(
        "video decode: %s, %s %.1f s of %s%s in %.1f s%s%s", "GPU" if hw else "CPU", kind, p.end - p.start,
        f"{p.item.size[0]}x{p.item.size[1]}" + (" HDR" if p.item.hdr else ""),
        "" if hw else f" ({why})" if why else "", secs,
        f", first progress after {first:.1f} s" if first is not None else "",
        f", encoded with {enc}" if enc else "")


def stop(proc):
    """Kill a running encode (Cancel export) and its process group."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


class Cancelled(ClipError):
    """The encode was stopped on purpose (Cancel export)."""
    def __init__(self):
        super().__init__("export cancelled", status=409)


def encode(p, on_progress=None, on_proc=None, cancelled=None):
    """_encode, and for Make smaller (p.size_cap) a check of the real size:
    an encoder may run over its average bitrate by its buffer, which on a
    clip of a few seconds is more than the margin (a 3 s clip
    came out 1.09x the text-message limit on Quick Sync, 1.08x on the CPU).
    Over the limit, it's encoded once more at a bitrate scaled down by how
    far over it came, with 4% more room. Returns (final path, warnings)."""
    final, warnings = _encode(p, on_progress, on_proc, cancelled)
    if p.size_cap and p.kbps and p.fmt != "gif":
        size = os.path.getsize(final)
        if size > p.size_cap:
            was = p.kbps
            p.kbps = max(100, int(p.kbps * p.size_cap / size * 0.96))
            logging.getLogger("uvicorn.error").info("make smaller: %d bytes over the %d limit at %d kbps; once more at %d kbps",
                     size - p.size_cap, p.size_cap, was, p.kbps)
            # The too-big copy goes first: the second encode takes its name
            # (unique_path would otherwise give it _2 and leave this one in
            # the share folder), and nothing over the limit is left if it fails.
            try:
                os.remove(final)
            except OSError:
                pass
            p.size_retried = True
            final, warnings = _encode(p, None, on_proc, cancelled)
    return final, warnings


def _encode(p, on_progress=None, on_proc=None, cancelled=None):
    """Run the encode into the staging folder, then rename into place
    (same filesystem: atomic, Immich never sees a partial file).
    on_progress(fraction 0..1) is called as ffmpeg reports.
    on_proc(Popen) hands the running ffmpeg to the caller, so Cancel export
    can kill it; cancelled() is asked before and after ffmpeg runs, and a
    true answer raises Cancelled (the staging file and work folder are
    removed either way).
    Returns (final path, ffmpeg warnings text)."""
    if p.fmt == "gif":
        import gif as G
        return G.encode(p, sys.modules[__name__], on_progress, on_proc, cancelled)
    work = tempfile.mkdtemp(prefix="clip-")
    staged = None
    watch = None
    try:
        final = unique_path(p.target)
        staged = os.path.join(p.staging, os.path.basename(final))
        # An embedded text track the dialogue index already holds is burned
        # from that copy: the subtitles filter reads its whole input, so
        # pointing it at a 4K remux reads tens of GB before the first frame.
        # No copy: just the clip's stretch of it (range_sub_track); only if
        # that fails, the source.
        sub_text = stored_sub_track(p, work)
        if sub_text is None:
            sub_text = range_sub_track(p, work, on_proc=on_proc, cancelled=cancelled, prio=LOW_PRIORITY)
            if cancelled and cancelled():
                raise Cancelled()
        check_audio(p)          # an undecodable track would hang the encode at 0%
        # Downmix and loudness (audio_chain): one quick audio-only pass to
        # measure first. Any trouble: the plain -ac 2 downmix.
        try:
            audio_af, audio_note = audio_chain(p.item.src, p.a_idx, p.start, p.end, S.LOUDNESS_TARGET)
        except Exception:
            audio_af, audio_note = None, None
        if audio_note:
            logging.getLogger("uvicorn.error").info("clip audio: %s", audio_note)
        if cancelled and cancelled():      # Cancel export during the measure pass
            raise Cancelled()
        why = hw_decode_why_not(p.item)
        p.out_fps = clip_rate(p.item, p.start, p.end)      # a faster stretch in a mixed-rate file
        cmd, sub_file = build_cmd(p, work, staged, sub_text=sub_text, audio_af=audio_af, hw=not why)
        if sub_file:
            fetch_plex_stream(p.sub.get("id"), sub_file, lang=p.sub.get("subtitle_language_code"))
            os.makedirs(os.path.join(work, "fonts"))
        elif p.sub is not None and not p.image_sub:
            extract_fonts(p.item.src, work)

        os.makedirs(p.staging, exist_ok=True)
        os.makedirs(os.path.dirname(final), exist_ok=True)
        total = p.end - p.start
        log_path = os.path.join(work, "ffmpeg.log")
        hw = not why
        enc_retried = False
        watch = _Stall(EXPORT_STALL, name="export-watch")
        stalled = False
        while True:
            t0 = time.monotonic()
            with open(log_path, "w") as log:
                # nice only the ffmpeg child, never the API process: lowest
                # priority, so a Plex/Jellyfin transcode always wins the CPU.
                if cancelled and cancelled():
                    raise Cancelled()
                # Its own process group, so stop() takes anything it started too.
                proc = subprocess.Popen([*LOW_PRIORITY, *cmd],
                                        stdout=subprocess.PIPE, stderr=log, text=True, errors="replace",
                                        start_new_session=True)
                watch.run(proc)
                if on_proc:
                    on_proc(proc)
                seen = 0
                for line in proc.stdout:
                    key, _, val = line.strip().partition("=")
                    # Progress is the time moving on, not a report arriving.
                    if key == "out_time_us" and val.isdigit() and int(val) > seen:
                        seen = int(val)
                        watch.kick()
                        if on_progress:
                            on_progress(min(1.0, seen / 1e6 / total))
                    elif key == "progress" and val == "end":
                        # Every frame written: +faststart's rewrite can take a
                        # while on a slow staging disk with no progress lines.
                        # No stall limit from here.
                        watch.limit = float("inf")
                rc = proc.wait()
                proc.stdout.close()
            watch.proc = None
            if cancelled and cancelled():
                raise Cancelled()
            with open(log_path, errors="replace") as f:
                warnings = f.read().strip()
            if watch.hit:
                stalled = True
                logging.getLogger("uvicorn.error").warning(
                    "video export: no progress for %.0f s on %s (%s decode, %s); stopped", EXPORT_STALL,
                    os.path.basename(p.item.src), "GPU" if hw else "CPU", p.encoder)
                break
            if rc > 0 and output_error(warnings):
                break                   # couldn't write the file: no GPU or encoder retry
            if (rc > 0 and not getattr(p, "ts_read_early", 0.0) and getattr(p.item, "mpegts", False)
                    and _BAD_AUDIO_START.search(warnings) and 0 < keyframe_lead(p.item, p.start) < p.start - .05):
                # A TS read that landed on a broken sound frame (TS_REREAD):
                # once more, reading a little earlier.
                logging.getLogger("uvicorn.error").warning(
                    "video export: the TS read at %.2f s hit a broken sound frame on %s; reading %.1f s earlier",
                    p.start, os.path.basename(p.item.src), TS_REREAD)
                p.ts_read_early = TS_REREAD
                if on_progress:
                    on_progress(0.0)
                cmd, _ = build_cmd(p, work, staged, sub_text=sub_text, audio_af=audio_af, hw=hw)
                continue
            enc_fault = rc > 0 and E.is_hardware(p.encoder) and encoder_error(warnings) and not gpu_error(warnings)
            if hw and (rc > 0 or crashed(rc)) and not (enc_fault and not enc_retried):
                # Once more on the CPU. (An encoder's own error skips this and
                # goes straight to the CPU encoder below, decode kept on the GPU.) A GPU failure (gpu_error) or a crash
                # also keeps this file on the CPU from now on (the item is cached).
                logging.getLogger("uvicorn.error").warning(
                    "video decode: GPU run failed on %s (exit %d), retrying on the CPU: %s",
                    os.path.basename(p.item.src), rc, " | ".join(warnings.splitlines()[-4:]))
                if gpu_error(warnings) or crashed(rc):
                    p.item.hw_failed = True
                hw = False
                why = "GPU run failed: " + ((warnings.splitlines() or [""])[-1][:120] or f"ffmpeg crashed ({rc})")
                if on_progress:
                    on_progress(0.0)
                cmd, _ = build_cmd(p, work, staged, sub_text=sub_text, audio_af=audio_af)
                continue
            if (rc != 0 and not enc_retried and E.is_hardware(p.encoder)
                    and ((rc > 0 and encoder_error(warnings)) or crashed(rc))):
                # The hardware encoder failed: once more on the CPU encoder.
                # If that works, the encoder was the cause, and the next
                # exports go to the CPU for a while (encoders.fail, below).
                failed_enc = (p.encoder, (warnings.splitlines() or [""])[-1][:160] or f"ffmpeg exit {rc}")
                failed_log = warnings
                logging.getLogger("uvicorn.error").warning(
                    "video encode: %s failed on %s (exit %d), retrying with %s: %s", p.encoder,
                    os.path.basename(p.item.src), rc, E.CPU_ENCODER, " | ".join(warnings.splitlines()[-4:]))
                enc_retried = True
                p.encoder = E.CPU_ENCODER
                if on_progress:
                    on_progress(0.0)
                cmd, _ = build_cmd(p, work, staged, sub_text=sub_text, audio_af=audio_af, hw=hw)
                continue
            if rc == 0:
                if enc_retried and not _BUSY_ENC.search(failed_log):
                    E.fail(*failed_enc)
                _decode_log("export", p, hw, why, time.monotonic() - t0, enc=p.encoder)
            break
        if rc != 0:
            if stalled:
                err = ClipError(f"The export stopped making progress for {EXPORT_STALL / 60:.0f} minutes "
                                "and was stopped.", status=504)
            elif rc == -signal.SIGKILL:
                # Not Cancel export (handled above): the kernel or the container's
                # memory limit killed it.
                err = ClipError("The encode ran out of memory on this file. Try a shorter clip "
                                "or a different start point.", status=500)
            else:
                tail = "\n".join(warnings.splitlines()[-5:])
                err = ClipError(f"ffmpeg exited {rc}" + (f":\n{tail}" if tail else ""))
            # For the error report on /admin (telemetry.py): the work folder
            # and its log are deleted below, so this is the only copy.
            err.diag = {"exit_code": rc, "ffmpeg_log": "\n".join(warnings.splitlines()[-40:]),
                        "ffmpeg_cmd": " ".join(shlex.quote(a) for a in cmd)}
            raise err
        os.replace(staged, final)
        staged = None
        if on_progress:
            on_progress(1.0)   # ffmpeg's last report lands a frame short of the end
        return final, warnings
    finally:
        if watch is not None:
            watch.done.set()
        if staged and os.path.exists(staged):
            os.remove(staged)
        shutil.rmtree(work, ignore_errors=True)
