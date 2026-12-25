"""gif.py - GIF export.

    plan = clipper.plan(item, start, end, fmt="gif", caption=[...])   # checks the 10 s limit
    final, _ = clipper.encode(plan)                                    # hands GIFs to encode() here

A GIF is short and small, so the export is also its preview: render, show,
save. ffmpeg only, one pass with two branches: the frames are scaled to
the size budget's width (out_size: short GIFs sharper; square pixels, so DVD anamorphic comes out right), tone-mapped
when HDR, cut to an even step of the source's frames (gif_fps), the caption drawn by libass at that size (sharp,
not scaled down after), then palettegen picks a palette from the whole
clip and paletteuse applies it with a light ordered dither (Bayer, which
compresses far better than error diffusion in GIF's LZW). The palette counts every pixel of every frame (stats_mode=full): "diff" favours what moves and left a still caption in off colours.

No audio, no burned-in subtitle track and no attribution label: the
caption takes their place. It is plain text lines with times (seconds in
the source, as the Clip screen's dialogue lines are), drawn white in a black
outline at the bottom in Anton (SIL Open Font License, fonts/), like the
captions people put on GIFs. The UI fills it from the clip's dialogue; an
item with only image subtitles gets the OCR text from the dialogue index
(default_caption), since a shrunken PGS bitmap reads badly at 360 px.
"""
import dataclasses
import json
import logging
import math
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time

import cuts as CU
from cuts import shift

GIF_MAX_SECONDS = 10.0
GIF_WIDTH = 360                    # a 16:9 GIF's narrowest (a long one): 480 at 15 fps makes a 9 s GIF of a grainy film 8.7 MB
GIF_TOP_WIDTH = 480                # a 16:9 GIF's widest (a short one)
GIF_WIDE = 4 / 3                   # a wide crop gets the same pixels, up to this many times the 16:9 width
GIF_BUDGET = 3_000_000             # bytes a GIF aims to stay under: short GIFs get the sharper picture
GIF_BYTES_PX = 0.4                 # bytes per pixel per frame, for the budget: a film with black bars measured 0.33 (bars
                                   # and all), a grainy one ~0.52; a grainy film may come out up to ~1.3x the budget
# Over budget: the size is chosen before the encode from a guess of how
# well the picture compresses, and grainy film can run up to twice the guess
# (9.3 MB for 3 MB). A GIF that comes out over GIF_BUDGET is made again with
# a light denoise (grain is what a 128-colour palette and its dither handle
# worst), and once more with fewer pixels too, from the size measured, if
# it's still over; the smallest is kept. On the 20 worst files of a test
# library 14 came under budget and the largest
# went from 9.26 to 4.71 MB, with no visible difference.
RETRY_DENOISE = "hqdn3d=1.5:1.5:6:6"
RETRY_MIN_WIDTH = 300              # a shrunk 16:9 GIF's narrowest
GIF_FPS = 12.5                     # at most; an even step through the source's frames (24 -> 12, 30 -> 10)
MAX_COLORS = 128                   # most clips look the same at 256; 128 is ~20% smaller
FONT_DIR = os.environ.get("GIF_FONT_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")
FONT_NAME = "Anton"
MAX_LINES = 40
MAX_TEXT = 300
CAP_EDGE = 0.05    # a caption edge this close to the clip's start or end reaches it (the page's ✓ Start / ✓ End)
CAP_HOLD = 1.0     # how far past the end a caption reaching End is drawn (no frame is there)

log = logging.getLogger("uvicorn.error")


def check_length(seconds):
    """ClipError text for a clip too long for a GIF, or None."""
    if seconds > GIF_MAX_SECONDS + 1e-6:
        return f"GIF limit {GIF_MAX_SECONDS:g} s (clip {seconds:.1f} s)"
    return None


def clean_caption(lines, start, end):
    """[(start, end, text)] in seconds from the clip's start, from caption
    lines in source seconds ({start, end, text} dicts or tuples): clipped to
    the clip, empty lines dropped, at most MAX_LINES of MAX_TEXT characters.
    Raises ValueError on a malformed line."""
    out = []
    for ln in lines or []:
        if isinstance(ln, dict):
            a, b, text = ln.get("start"), ln.get("end"), ln.get("text")
        else:
            a, b, text = ln
        a, b = float(a), float(b)
        # Line breaks are newlines (the index turns ASS's \N into one): a
        # typed "C:\New" stays as typed.
        rows = str(text or "").split("\n")
        text = "\n".join(" ".join(r.split()) for r in rows if r.strip())
        if not text:
            continue
        if len(text) > MAX_TEXT:
            raise ValueError(f"caption line longer than {MAX_TEXT} characters")
        a, b = max(a, start), min(b, end)
        if b <= a:
            continue
        # An edge within CAP_EDGE of the clip's start or end reaches it
        # (the page's ✓ Start / ✓ End): otherwise a dialogue line ending a few
        # hundredths before End leaves the last frame without it.
        a = start if a - start < CAP_EDGE else a
        b = end if end - b < CAP_EDGE else b
        out.append((round(a - start, 2), round(b - start, 2), text))
    if len(out) > MAX_LINES:
        raise ValueError(f"more than {MAX_LINES} caption lines")
    return sorted(out)


def budget_px(seconds=None, src_fps=None, floor_w=None):
    """The GIF's pixels (width x height) for a GIF this long (360 px
    looks coarse where the budget has room for more): as many as keep it under
    GIF_BUDGET at GIF_BYTES_PX a pixel a frame, between a 16:9 GIF_WIDTH
    picture's (a long GIF) and a 16:9 GIF_TOP_WIDTH one's (a short one).
    The frame rate stays as frame_step makes it: fewer frames look worse
    than fewer pixels. No length: the fewest."""
    fw = floor_w or GIF_WIDTH
    lo, hi = fw * fw * 9 / 16, GIF_TOP_WIDTH * GIF_TOP_WIDTH * 9 / 16
    if not seconds or seconds <= 0:
        return lo
    fr, n = frame_step(src_fps)
    fps = fr / n if n else 12.0
    return min(hi, max(lo, GIF_BUDGET / (GIF_BYTES_PX * fps * seconds)))


def out_size(size, sar=1.0, crop=None, seconds=None, src_fps=None, shrink=None):
    """(width, height) of the GIF, even, for a source stored at `size`
    with sample aspect `sar` (DVDs: 32:27, 8:9 ...), cut to `crop`
    (w, h, x, y in stored pixels; detect_bars) when given, `seconds` long:
    square pixels, never wider than the source shows. The pixels come
    from the length (budget_px: a 2 s GIF of a 16:9 film 480 x 270, a
    10 s one 360 x 202). Any shape gets those pixels (a
    scope film with its bars off gets wider rather than a thin strip),
    at least GIF_WIDTH wide when 4:3 or wider (a pillarboxed 4:3 show in a
    long GIF stays 360 x 270; narrower shapes scale that floor down) and at
    most GIF_WIDE times the 16:9 width.
    shrink: the over-budget retry's share of those pixels (a 16:9 GIF
    never under RETRY_MIN_WIDTH wide then)."""
    sw, sh = (crop[0], crop[1]) if crop else (size or (0, 0))
    floor_w = RETRY_MIN_WIDTH if shrink else GIF_WIDTH
    px = budget_px(seconds, src_fps, floor_w)
    if shrink:
        px = max(floor_w * floor_w * 9 / 16, px * shrink)
    w169 = math.sqrt(px * 16 / 9)
    if not (sw and sh):
        w = int(w169 / 2) * 2
        return w, w * 9 // 16 // 2 * 2
    dw = sw * (sar or 1.0)
    # The width floor is for 4:3 and wider; a narrower shape (square,
    # portrait phone video) gets it scaled down with its shape, so it keeps
    # the budget's pixels instead of growing taller (a 9:16 10 s
    # GIF would be 360 x 640, three times the budget).
    floor = floor_w * min(1.0, dw / sh / (4 / 3))
    target = min(w169 * GIF_WIDE, max(floor, math.sqrt(px * dw / sh)))
    w = max(2, int(min(target, dw) / 2 + 1e-6) * 2)
    return w, max(2, int(w * sh / dw / 2) * 2)


# ---------- black bars ----------
# Bars burned into the picture (a scope film in a 16:9 frame, a 4:3 show
# pillarboxed) only shrink a GIF. cropdetect over the stretch finds the
# picture; with reset=0 it keeps the union of every frame's box, so a dark
# shot doesn't read as bars while a brighter one is in the stretch. The
# preview reads its own stretch (the clip plus the page's 2 s either side)
# and the export reads the same window (crop_window), so the two agree
# unless an edge moved inside a rendered preview into a differently boxed
# shot; even then the union never cuts picture off.

CROP_PAD = 2.0          # as the page's VP_PAD: the preview's stretch either side of the clip
CROP_PROBE_W = 640      # frames read for cropdetect at this width
CROP_FPS = 4            # frames a second looked at
CROP_LIMIT = 0.094      # cropdetect's black threshold (24 of 255), as a share so 10-bit reads the same
CROP_MIN = 0.03         # bars on an axis together under this share of it: leave that axis
CROP_SKEW = 0.02        # top and bottom (left and right) bars may differ by this share, else not bars
CROP_KEEP = 0.4         # a picture under this share of an axis is a dark shot, not bars
_crops = {}             # (src, mtime, a, b) -> crop or None, newest last
_CROPS_MAX = 64


def _r10(x):
    """Round to a tenth as the page's r10 (Math.round: halves up)."""
    return math.floor(x * 10 + 0.5) / 10


def crop_window(item, start, end):
    """The window an export reads for bars: the stretch its preview read."""
    dur = getattr(item, "duration", 0) or 0
    b = _r10(end + CROP_PAD)
    if dur:
        b = min(b, math.floor(dur * 10) / 10)
    return max(0.0, _r10(start - CROP_PAD)), b


def parse_cropdetect(text):
    """The last crop=w:h:x:y cropdetect printed, as ints, or None."""
    last = None
    for line in (text or "").splitlines():
        i = line.rfind("crop=")
        if i >= 0 and "cropdetect" in line:
            try:
                w, h, x, y = (int(v) for v in line[i + 5:].split()[0].split(":"))
                last = (w, h, x, y)
            except ValueError:
                pass
    return last


def bars_crop(found, probe_size, size):
    """The crop (w, h, x, y) in the source's stored pixels from cropdetect's
    box `found` on frames read at probe_size, or None when there are no bars
    worth taking off. Each axis on its own: a letterbox, a pillarbox or
    both. Rounded to keep picture (a sliver of bar rather than a sliver of
    picture lost), even numbers."""
    if not found:
        return None
    pw, ph = probe_size
    sw, sh = size
    fw, fh, fx, fy = found
    if fw <= 0 or fh <= 0 or not (pw and ph and sw and sh):
        return None

    def axis(lo, n, total, src):
        hi = total - lo - n                 # the bar after the picture
        if lo < 0 or hi < 0 or (lo + hi) < CROP_MIN * total or n < CROP_KEEP * total \
                or abs(lo - hi) > CROP_SKEW * total + 2:
            return 0, src
        k = src / total
        a = int(lo * k) // 2 * 2                                   # the picture's start, toward the bar
        b = min(src, int(math.ceil((lo + n) * k / 2)) * 2)        # its end, toward the bar
        return a, max(2, b - a)

    x, w = axis(fx, fw, pw, sw)
    y, h = axis(fy, fh, ph, sh)
    if (w, h) == (sw, sh):
        return None
    return w, h, x, y


def _crop_cmd(item, a, b, hw, pw, ph):
    import clipper as c
    dv_strip = (["-bsf:v", "filter_units=remove_types=62|63"]
                if item.dovi and str(item.dovi.get("dv_profile")) == "7" else [])
    if hw:
        vf = [*c.hw_scale(item, pw, ph), f"fps={CROP_FPS}"]
        hw_in = c.hw_input_args()
    else:
        vf, hw_in = [f"fps={CROP_FPS}", f"scale={pw}:{ph}"], []
    vf.append(f"cropdetect=limit={CROP_LIMIT}:round=2:reset=0:skip=0")
    return [*c.LOW_PRIORITY, "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "info", "-nostats", *dv_strip, *hw_in,
            "-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i", item.src,
            "-map", "0:V:0", "-vf", ",".join(vf), "-an", "-sn", "-f", "null", "-"]


CROP_DEADLINE = 15.0    # seconds for the whole bars check (film samples and the stretch, GPU and CPU)
CROP_SAMPLES = 16       # keyframes across the film, for its own box
_crop_lock = threading.Lock()          # the caches; one check per file at a time (_file_locks)
_file_locks = {}
_films = {}             # (src, mtime) -> the film's box at the probe size, or None


def union_box(boxes):
    """The smallest (w, h, x, y) holding every box; None if there are none."""
    boxes = [b for b in boxes if b and b[0] > 0 and b[1] > 0]
    if not boxes:
        return None
    x0, y0 = min(b[2] for b in boxes), min(b[3] for b in boxes)
    x1, y1 = max(b[2] + b[0] for b in boxes), max(b[3] + b[1] for b in boxes)
    return x1 - x0, y1 - y0, x0, y0


def _run_probe(cmd, deadline, on_proc, cancelled):
    """cropdetect's stderr, or None (failed, stopped or out of time);
    'stopped' when killed from outside."""
    import clipper as c
    left = deadline - time.monotonic()
    if left <= 0.2 or (cancelled and cancelled()):
        return None
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, errors="replace", start_new_session=True)
        if on_proc:
            on_proc(proc)
        try:
            _, err = proc.communicate(timeout=left)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise subprocess.SubprocessError("out of time")
        if proc.returncode != 0:
            if proc.returncode < 0 and not c.crashed(proc.returncode):
                return "stopped"
            raise subprocess.SubprocessError((err or "").strip()[-200:] or f"exit {proc.returncode}")
        return err
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("gif: bars check on %s failed: %s", os.path.basename(cmd[cmd.index("-i") + 1]), e)
        return None


def _film_box(item, pw, ph, deadline, on_proc, cancelled):
    """The union of the boxes on keyframes spread across the whole film: its
    real bars. A dark stretch can't take more than that off (a dark
    shot can read as bars on both axes), and a film that changes
    shape (IMAX scenes) gets nothing taken off where it's taller. None when
    it is all dark; "failed" when it couldn't be read (out of time, too few
    samples) and "stopped" when cancelled: neither is remembered or saved,
    and nothing is cropped."""
    import clipper as c
    dur = getattr(item, "duration", 0) or 0
    if dur <= 0:
        return None
    dv_strip = (["-bsf:v", "filter_units=remove_types=62|63"]
                if item.dovi and str(item.dovi.get("dv_profile")) == "7" else [])
    boxes, read = [], 0
    for k in range(CROP_SAMPLES):
        t = dur * (0.04 + 0.92 * k / (CROP_SAMPLES - 1))
        cmd = [*c.LOW_PRIORITY, "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "info", "-nostats", *dv_strip,
               "-skip_frame", "nokey", "-noaccurate_seek", "-ss", f"{t:.3f}", "-i", item.src, "-map", "0:V:0", "-frames:v", "1",
               "-vf", f"scale={pw}:{ph},cropdetect=limit={CROP_LIMIT}:round=2:reset=0:skip=0",
               "-an", "-sn", "-f", "null", "-"]
        err = _run_probe(cmd, deadline, on_proc, cancelled)
        if err == "stopped" or err is None:
            if err == "stopped" or (cancelled and cancelled()):
                return "stopped"
            if time.monotonic() >= deadline:
                return "failed"
            continue
        read += 1
        boxes.append(parse_cropdetect(err))
    if read < CROP_SAMPLES // 2:
        return "failed"             # too few read (a crash, the mount): not a film without bars
    # An all-dark sample has no box (cropdetect's is negative); a film of
    # nothing but dark samples gives none, and nothing is cropped.
    return union_box(boxes)


def _file_lock(src):
    with _crop_lock:
        return _file_locks.setdefault(src, threading.Lock())


# ---------- the film's bars, saved ----------
# The 16 film samples take 3.7 s on a 1080p remux; unsaved, that would come
# before the first GIF preview of every film after each restart. So the
# box is saved in the database per file, like the cut scans (cuts.py): one
# row per film, redone only for a new rip (size or time changed) or new
# sampling rules (BARS_VERSION). Saved only when the read finished, never
# after running out of time. Rows of files that are gone are dropped with
# the cut scans' (cuts._prune).

BARS_VERSION = f"1/{CROP_SAMPLES}/{CROP_PROBE_W}/{CROP_LIMIT}"
_bars_db = {"ready": False, "broken": False}


def _bars_connect():
    import settings as S
    if _bars_db["broken"]:
        raise sqlite3.OperationalError("saved bars off after an earlier failure")
    con = sqlite3.connect(S.DB_PATH, timeout=5)
    if not _bars_db["ready"]:
        con.execute("""CREATE TABLE IF NOT EXISTS gif_film_bars (
            path    TEXT PRIMARY KEY,
            size    INTEGER NOT NULL,
            mtime   REAL NOT NULL,
            version TEXT NOT NULL,
            probe   TEXT NOT NULL,
            box     TEXT,
            read    REAL NOT NULL)""")
        con.commit()
        _bars_db["ready"] = True
    return con


def _bars_failed(what, e):
    if not _bars_db["broken"]:
        log.warning("gif: %s failed, keeping film bars in memory only until restart: %s", what, e)
    _bars_db["broken"] = True


def _file_key(src):
    try:
        st = os.stat(src)
        return st.st_size, round(st.st_mtime, 3)
    except OSError:
        return None


def _probe_str(pw, ph):
    return f"{pw}x{ph}"


def _bars_stored(src, pw, ph):
    """The film's saved box at this probe size: a tuple, None (read, no
    box: all dark), or "unread"."""
    fk = _file_key(src)
    if not fk:
        return "unread"
    try:
        con = _bars_connect()
        try:
            row = con.execute("SELECT box FROM gif_film_bars WHERE path = ? AND size = ? AND mtime = ?"
                              " AND version = ? AND probe = ?",
                              (src, fk[0], fk[1], BARS_VERSION, _probe_str(pw, ph))).fetchone()
        finally:
            con.close()
    except sqlite3.Error as e:
        _bars_failed("reading saved bars", e)
        return "unread"
    if row is None:
        return "unread"
    if row[0] is None:
        return None
    try:
        return tuple(int(v) for v in json.loads(row[0]))
    except (ValueError, TypeError):
        return "unread"


def _bars_store(src, pw, ph, box):
    fk = _file_key(src)
    if not fk:
        return
    try:
        con = _bars_connect()
        try:
            con.execute("INSERT OR REPLACE INTO gif_film_bars VALUES (?,?,?,?,?,?,?)",
                        (src, fk[0], fk[1], BARS_VERSION, _probe_str(pw, ph),
                         None if box is None else json.dumps(list(box)), time.time()))
            con.commit()
        finally:
            con.close()
    except sqlite3.Error as e:
        _bars_failed("saving bars", e)


def _probe_size(item):
    sw, sh = item.size or (0, 0)
    if not (sw and sh):
        return None
    pw = min(CROP_PROBE_W, sw) // 2 * 2
    return pw, max(2, int(round(pw * sh / sw / 2)) * 2)


def _film(item, mtime, pw, ph, deadline, on_proc=None, cancelled=None):
    """The film's box: remembered, saved, or read now (then kept in memory
    and saved, unless the read ran out of time or was stopped). Returns
    (box or None or "stopped", seconds spent reading or None if known).
    Called with the file's lock held."""
    key = (item.src, mtime)
    with _crop_lock:
        film = _films.get(key, "unread")
    if film != "unread":
        return film, None
    film = _bars_stored(item.src, pw, ph)
    if film != "unread":
        with _crop_lock:
            _films[key] = film
        return film, None
    t0 = time.monotonic()
    film = _film_box(item, pw, ph, deadline, on_proc, cancelled)
    spent = time.monotonic() - t0
    if film not in ("stopped", "failed"):          # a finished read: keep it (all dark, None, included)
        with _crop_lock:
            _films[key] = film
        _bars_store(item.src, pw, ph, film)
    return film, spent


def warm_film(item):
    """Read the film's bars ahead of a GIF preview (the page asks when GIF
    is switched on), so the play tap doesn't wait for them. Nothing when
    they're known. Low priority like every bars read; the same lock as
    detect_bars, so a preview asked meanwhile waits for this read instead
    of starting its own."""
    ps = _probe_size(item)
    if not ps or not getattr(item, "duration", 0):
        return
    try:
        mtime = os.path.getmtime(item.src)
    except OSError:
        return
    with _file_lock(item.src):
        film, spent = _film(item, mtime, *ps, time.monotonic() + CROP_DEADLINE)
    if spent is not None:
        log.info("gif: film bars %s read ahead in %.1fs%s", os.path.basename(item.src), spent,
                 {None: ", no box", "stopped": ", stopped", "failed": ", failed (not saved)"}.get(film, ""))


def detect_bars(item, a, b, on_proc=None, cancelled=None):
    """The crop that takes the black bars off a GIF read from a to b (source
    seconds), or None (no bars, or the read failed: a GIF with bars beats no
    GIF). The box is the union of the stretch's and the whole film's
    (_film_box), so it never takes off more than the film's own bars.
    Remembered per window and per film; at most CROP_DEADLINE seconds in all."""
    try:
        mtime = os.path.getmtime(item.src)
    except OSError:
        mtime = 0
    key = (item.src, mtime, round(a, 3), round(b, 3))
    sw, sh = item.size or (0, 0)
    if not (sw and sh) or b <= a:
        return None
    # The 15 s cover the wait for the file's lock too (a read-ahead holding
    # it, warm_film), and a cancel lets go while waiting.
    t0 = time.monotonic()
    deadline = t0 + CROP_DEADLINE
    lock = _file_lock(item.src)
    while not lock.acquire(timeout=0.25):
        if (cancelled and cancelled()) or time.monotonic() >= deadline:
            return None
    try:
        with _crop_lock:
            if key in _crops:
                _crops[key] = _crops.pop(key)
                return _crops[key]
        pw, ph = _probe_size(item)
        film, film_s = _film(item, mtime, pw, ph, deadline, on_proc, cancelled)   # film_s None: remembered or saved
        if film == "stopped":
            return None
        if film == "failed":
            film = None
        t1 = time.monotonic()
        if film is None:
            crop = None
        else:
            import clipper as c
            found = None
            for hw in ([True] if not c.hw_decode_why_not(item) else []) + [False]:
                err = _run_probe(_crop_cmd(item, a, b, hw, pw, ph), deadline, on_proc, cancelled)
                if err == "stopped":
                    return None
                if err is not None:
                    found = parse_cropdetect(err) or (0, 0, 0, 0)
                    break
            # The stretch unread (out of time): the film's box alone.
            crop = bars_crop(union_box([film, found]) if found else film, (pw, ph), (sw, sh))
        if crop:
            log.info("gif: bars off %s %.1f-%.1f: %dx%d+%d+%d of %dx%d", os.path.basename(item.src), a, b,
                     *crop, sw, sh)
        t2 = time.monotonic()
        log.info("gif: bars check %s %.1f-%.1f in %.1fs (film samples %s, stretch %.1fs)%s%s",
                 os.path.basename(item.src), a, b, t2 - t0,
                 "remembered" if film_s is None else f"{film_s:.1f}s", t2 - t1,
                 "" if crop else ", no bars", ", out of time" if t2 >= deadline else "")
        with _crop_lock:
            _crops[key] = crop
            while len(_crops) > _CROPS_MAX:
                _crops.pop(next(iter(_crops)))
        return crop
    finally:
        lock.release()


def scaled_crop_filter(crop, size):
    """A crop in stored pixels (size) as a filter for frames already scaled
    (the preview's), by share of the frame, so it never depends on the exact
    scaled size; rounded the same way (keep picture), even."""
    if not crop:
        return None
    (sw, sh), (w, h, x, y) = size, crop
    fx, fy, ex, ey = x / sw, y / sh, (x + w) / sw, (y + h) / sh
    x0, y0 = f"floor(iw*{fx:.6f}/2)*2", f"floor(ih*{fy:.6f}/2)*2"
    x1, y1 = f"min(iw,ceil(iw*{ex:.6f}/2)*2)", f"min(ih,ceil(ih*{ey:.6f}/2)*2)"
    return f"crop=w='{x1}-{x0}':h='{y1}-{y0}':x='{x0}':y='{y0}'"


def crop_filter(crop):
    return f"crop={crop[0]}:{crop[1]}:{crop[2]}:{crop[3]}" if crop else None


def frame_step(src_fps):
    """(source frames a second, n): every nth source frame, n as small as
    keeps it at most GIF_FPS, so the frames come out evenly spaced
    (24 -> 12, 25 -> 12.5, 30 -> 10, 60 -> 12; 15 from 24 would take frames
    2-1-2 apart and judder). (None, None) when the rate can't be read."""
    try:
        num, _, den = str(src_fps).partition("/")
        num, den = float(num), float(den or 1)
        if not (math.isfinite(num) and math.isfinite(den) and num > 0 and den > 0):
            raise ValueError
    except (ValueError, ZeroDivisionError):
        return None, None
    return num / den, max(1, math.ceil(num / den / GIF_FPS - 1e-9))


def gif_fps(src_fps):
    """The GIF's frame rate (frame_step), as an ffmpeg rate."""
    try:
        num, _, den = str(src_fps).partition("/")
        fr, n = frame_step(src_fps)
        return f"{float(num):g}/{float(den or 1) * n:g}" if n else "12"
    except ValueError:
        return "12"


def frame_filters(out):
    """Filters that print each frame's source time to out (after the grid's
    select, before fps= retimes it): the preview's list of the frames it
    holds, for the page to loop on exactly those the GIF will."""
    return ["metadata=mode=add:key=mc.f:value=1", f"metadata=mode=print:key=mc.f:file={out}"]


def parse_frames(text):
    """Frame times from frame_filters' output."""
    out = []
    for line in (text or "").splitlines():
        if line.startswith("frame:"):
            try:
                out.append(round(float(line.rpartition("pts_time:")[2]), 4))
            except ValueError:
                pass
    return out


def mixed_slop(item, start, end):
    """None for a steady stretch; for one whose frames aren't all on the
    stated rate (a mixed-rate file: 23.976 with 29.97 parts, a phone
    video), the slop for grid_chain's pick by time: a quarter of the
    shortest usual frame gap. Read like clipper.clip_rate (frame_gaps), so
    GIFs and MP4s judge a stretch the same way; it also catches rates only
    a little faster or slower than the stated one."""
    import clipper as c
    got = c.frame_gaps(item, start, end)
    if not got:
        return None
    base, gaps = got
    tol = max(0.0015, 0.03 / base)
    off = [g for g in gaps if abs(g - 1 / base) > tol]
    if len(gaps) < 10 or len(off) < max(3, 0.05 * len(gaps)):
        return None
    short = sorted(gaps)[len(gaps) // 10]
    return round(max(0.002, min(short, 1 / base) / 4), 4)


def grid_chain(src, t0, src_fps, shifted=False, frames=None, keep=None, slop=None):
    """Filters that keep every nth source frame (frame_step) counted from
    the film's own first frame, not from the read's: input seeking restarts
    timestamps at 0, and fps= alone steps from wherever the read began, so
    a Start a tenth later (no new preview render) would give the GIF entirely
    different frames from its preview. fps= also picks 2-1-2 apart on real
    timestamps (millisecond-rounded), so frames are chosen by index here. t0: the read's -ss; shifted: the
    timestamps are already in source time (scene_filters ran first);
    frames: a file to list the kept frames' times in (frame_filters);
    keep: (start, end), the frames kept, start <= t < end, chosen here and
    not by ffmpeg's -ss/-t, which round by a few ms (a frame right on End
    gets in) and so can't match the page's loop (gifLoop) exactly.
    Times are source seconds (cuts.shift), as Start and End are.
    slop (mixed_slop): the stretch isn't all on the stated rate, so frames
    are picked by time: the first on the grid, then each one at least a
    GIF frame (n source frames at the stated rate, less slop) after the
    last one kept. By index, a stretch at another rate comes out uneven
    (40/40/80 ms) with up to twice the frames. In a stretch at
    the stated rate the pick is the same frames as by index."""
    fr, n = frame_step(src_fps)
    head = [] if shifted else [shift(src, t0)]
    span = [f"gte(t,{keep[0] - KEEP_SLOP:.4f})", f"lt(t,{keep[1] - KEEP_SLOP:.4f})"] if keep else []
    v0 = CU.video_start(src) if n and n > 1 else 0.0
    on_grid = [f"not(mod(round((t-{v0:.4f})*{fr:.6f}),{n}))"] if n and n > 1 else []
    if on_grid and slop:
        on_grid = [f"if(isnan(prev_selected_t),{on_grid[0]},gte(t-prev_selected_t,{n / fr - slop:.4f}))"]
    pick = [f"select='{'*'.join(span + on_grid)}'"] if span or on_grid else []
    # No fps= after the pick: the frames are already evenly spaced, and fps=
    # pads the GIF out to the end of the (wider) read with copies of the
    # last frame. Only a rate that can't be read falls back to fps=12.
    return (head + pick + (frame_filters(frames) if frames else [])
            + ([] if n else ["fps=12"]) + ["setpts=PTS-STARTPTS"])


# ---------- shot cuts at the edges ----------
# Start and End are tenths, a film frame is 1/24 s: an End a tenth past a
# cut keeps 1-2 frames of the next shot, a flash at the GIF's loop point.
# So the export moves an edge that close onto the cut:
# Start keeps the cut's frame, End drops it (grid_chain's keep).

EDGE_CONTEXT = 3.0      # seconds read round each edge for edge_cuts (a run of drawings, a flash)
EDGE_SNAP = 0.12        # an edge this close past a cut moves onto it (a tenth's rounding, plus slop)
KEEP_SLOP = 0.001       # a frame within 1 ms of an edge counts as on it (frame times are to the ms); as the page
READ_PAD = 0.1          # the read starts and ends this much wider; grid_chain's keep picks the frames


def snap_edges(start, end, cuts):
    """(start, end) with an edge that sits up to EDGE_SNAP past a shot cut
    moved onto it: Start forward to the cut (the old shot's frames out),
    End back to it (the next shot's out). cuts: boundaries (first, last)
    from cuts.boundaries, or bare times: Start goes after a boundary's
    last, End before its first (a flash or impact frame stays out).
    Unchanged if that would leave under half a second. Mirrored by the
    page's gifEdges (static/js/clip/preview.js)."""
    s, e = start, end
    for c in cuts:
        first, last = c if isinstance(c, (tuple, list)) else (c, c)
        if start < last <= start + EDGE_SNAP:
            s = max(s, last)
        if end - EDGE_SNAP <= first < end:
            e = min(e, first)
    if e - s < 0.5:
        return start, end
    return s, e


def edge_cuts(item, start, end, prefix=(), on_proc=None, cancelled=None):
    """The boundaries near the clip's edges, for snap_edges: from the same
    cached scan the Clip screen asked for (cuts.window), so the export and
    the page's Preview loop find the same ones; usually nothing is read
    here. A few seconds round each edge, so a flash or a run of drawings
    reads as a whole (cuts.boundaries)."""
    raw = []
    for a, b in ((start - EDGE_CONTEXT, start + EDGE_CONTEXT), (end - EDGE_CONTEXT, end + EDGE_CONTEXT)):
        raw += CU.window(item, a, b, prefix=prefix, on_proc=on_proc, cancelled=cancelled)[2]
    return CU.boundaries(sorted(set(raw)))


def probe_sar(src):
    """The video's sample aspect ratio (1.0 when unknown or square)."""
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "V:0", "-show_entries",
                            "stream=sample_aspect_ratio", "-of", "default=nw=1:nk=1", src],
                           capture_output=True, text=True, errors="replace", timeout=30)
        num, _, den = r.stdout.strip().splitlines()[0].partition(":")
        v = float(num) / float(den)
        return v if 0.25 <= v <= 4 else 1.0
    except (OSError, subprocess.SubprocessError, ValueError, IndexError, ZeroDivisionError):
        return 1.0


def _ass_time(s):
    cs = max(0, round(s * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    sec, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{sec:02d}.{cs:02d}"


def _ass_text(text):
    """Caption text as an ASS line: drawn as typed. libass has no escape for
    a backslash: doubling it draws both (C:\\Users comes out as
    C:\\\\Users), and a typed \\n after it becomes a space. So a
    backslash stays single, with a word joiner (U+2060, not drawn) after it
    when what follows would make one of libass's sequences (\\n \\N \\h \\{ \\}).
    Braces are escaped (\\{ \\} draw literal braces); a typed newline is a break."""
    t = re.sub(r"\\(?=[nNh{}])", "\\\\\u2060", text)
    t = t.replace("{", "\\{").replace("}", "\\}")
    return t.replace("\n", "\\N")


def caption_base(width, height):
    """The height the caption's size is 12% of: the GIF's own, or for a
    wide crop the height a 16:9 GIF of the same pixels would have, so the
    text doesn't shrink when the bars come off (the page's capOver mirrors it)."""
    return max(height, math.sqrt(width * height * 9 / 16))


def caption_ass(lines, width, height, length=None):
    """An ASS script drawing the caption lines at the GIF's own size.
    length: the clip's length; a line reaching it is drawn CAP_HOLD past,
    so the last frame has it whatever its exact timestamp."""
    if length is not None:
        lines = [(a, b + CAP_HOLD if b >= length - 0.01 else b, t) for a, b, t in lines]
    size = max(14, round(caption_base(width, height) * 0.12))
    outline = max(1.5, round(size / 11, 1))
    margin = max(4, round(height * 0.05))
    side = max(6, round(width * 0.04))
    head = ("[Script Info]\nScriptType: v4.00+\nWrapStyle: 0\nScaledBorderAndShadow: yes\n"
            f"PlayResX: {width}\nPlayResY: {height}\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
            "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, "
            "Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            f"Style: Caption,{FONT_NAME},{size},&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,"
            # Encoding -1: libass lays out each line by the Unicode bidi rules
            # and shapes Arabic (with 1, Hebrew and
            # Arabic are drawn backwards, Arabic letters unjoined). Latin text
            # is drawn the same either way.
            f"0.5,0,1,{outline},0,2,{side},{side},{margin},-1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
    rows = [f"Dialogue: 0,{_ass_time(a)},{_ass_time(b)},Caption,,0,0,0,,{_ass_text(t)}" for a, b, t in lines]
    return head + "\n".join(rows) + ("\n" if rows else "")


def final_delay(src_fps):
    """The last frame's delay (centiseconds) as one GIF frame: with no fps=
    (grid_chain) it would take the source frame's length (40 ms of 83), a hitch
    at the loop point."""
    fr, n = frame_step(src_fps)
    return ["-final_delay", str(max(2, round(100 * n / fr)))] if n else []


def crisp_graph(chain, sub, pal, dith):
    """The filter graph for a captioned GIF with a crisp caption
    (tools/gif_caption_variants.py's b and d): the picture keeps its
    Bayer dither, the caption's pixels are mapped straight to the nearest
    palette colour, so the dither doesn't speckle the letters' edges. The
    caption's pixels are where the captioned frame differs from the plain
    one, grown 1 px to take the outline's soft fringe. The merge is all
    palette colours already, so the last mapping changes nothing."""
    return (f"[0:V:0]{chain},split[n0][n1];"
            f"[n0]{sub},split=4[cp][cd][cf][cm];"
            f"[cp]{pal},split=3[p1][p2][p3];"
            f"[cd][p1]{dith},format=gbrp[d];"
            f"[cf][p2]paletteuse=dither=none,format=gbrp[f];"
            f"[cm]format=gbrp[cm2];[n1]format=gbrp[n2];"
            f"[cm2][n2]blend=all_mode=difference,format=gray,"
            f"lut=c0='if(gt(val,6),255,0)',dilation,format=gbrp[m];"
            f"[d][f][m]maskedmerge,format=rgb24[mm];"
            f"[mm][p3]paletteuse=dither=none[out]")


def build_cmd(p, work, out_path, tonemap=None, crop=None, denoise=False, shrink=None):
    """The ffmpeg command for a GIF plan. Writes the caption into work.
    crop: detect_bars' crop, taken off before the scale. denoise, shrink:
    the over-budget retries (RETRY_DENOISE after the scale; out_size's shrink)."""
    item = p.item
    w, h = out_size(item.size, probe_sar(item.src), crop, p.end - p.start, item.fps, shrink)
    # The pick first: only the GIF's frames are scaled and tone-mapped.
    # A TS source reads from the keyframe before Start (clipper.keyframe_lead):
    # its seek lands on the next keyframe, and the GIF would lose its
    # first frames or couldn't be made. The keep picks the frames by time.
    import clipper as c
    t0 = max(0.0, p.start - max(READ_PAD, c.keyframe_lead(item, p.start)))
    # Interlaced sources deinterlaced first, one frame per frame (as clipper.deinterlace).
    deint = c.deinterlace(item)
    slop = mixed_slop(item, p.start, p.end)
    chain = (deint + grid_chain(item.src, t0, item.fps, keep=(p.start, p.end), slop=slop)
             + ([crop_filter(crop)] if crop else [])
             + [f"scale={w}:{h}:flags=lanczos", "setsar=1"] + ([RETRY_DENOISE] if denoise else []))
    if item.hdr and tonemap:
        chain.append(tonemap)
    # Progress: each frame's time as it's read, printed to stdout. The palette
    # needs the whole clip before anything is written, so output-side progress
    # (-progress out_time) sits at 0% for the whole read and looks hung.
    chain += ["metadata=mode=add:key=mc.read:value=1", r"metadata=mode=print:key=mc.read:direct=1:file=pipe\\:1"]
    pal = f"palettegen=max_colors={MAX_COLORS}:stats_mode=full"
    dith = "paletteuse=dither=bayer:bayer_scale=3:diff_mode=rectangle"
    if p.caption:
        ass = os.path.join(work, "caption.ass")
        with open(ass, "w", encoding="utf-8") as f:
            f.write(caption_ass(p.caption, w, h, length=p.end - p.start))
        # Simple names in work, so the filter arguments need no escaping.
        graph = crisp_graph(",".join(chain), f"subtitles=filename={ass}:fontsdir={caption_fonts(work)}", pal, dith)
    else:
        graph = f"[0:V:0]{','.join(chain)},split[a][b];[a]{pal}[pal];[b][pal]{dith}[out]"
    dv_strip = (["-bsf:v", "filter_units=remove_types=62|63"]
                if item.dovi and str(item.dovi.get("dv_profile")) == "7" else [])
    # -t before -i: it must stop the read. As an output option it only cuts the
    # written GIF, and palettegen waits for its input to end, so ffmpeg decodes
    # from the start point to the end of the file (an hour of 4K mid-film).
    return ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "warning", "-nostats", "-y",
            *dv_strip, *CU.read_args(item.src), "-ss", f"{t0:.3f}", "-t", f"{p.end + READ_PAD - t0:.3f}", "-i", item.src,
            "-filter_complex", graph, "-map", "[out]", "-an", "-sn", "-map_metadata", "-1",
            "-loop", "0", *final_delay(item.fps),
            # Picked by time (mixed rate): the encoder's clock in GIF delay units,
            # not 1/stated rate, which rounds 100 ms steps to 80/130 ms.
            *(["-enc_time_base:v", "1/100"] if slop else []), "-f", "gif", out_path]


def snapped(p, cuts):
    """Plan p with its edges moved onto nearby cuts (snap_edges), the
    caption shifted to match. A copy: the history keeps the times as set."""
    s, e = snap_edges(p.start, p.end, cuts)
    if (s, e) == (p.start, p.end):
        return p
    log.info("gif: edges %.3f-%.3f moved onto shot cuts: %.3f-%.3f", p.start, p.end, s, e)
    d = s - p.start
    cap = [(max(0.0, round(a - d, 3)), round(b - d, 3), t) for a, b, t in (p.caption or []) if b - d > 0]
    return dataclasses.replace(p, start=s, end=e, caption=cap)


FONT_EXTS = (".ttf", ".otf", ".ttc", ".otc", ".woff", ".woff2", ".pfb", ".pfa")


def caption_fonts(work):
    """A fonts folder in work holding only FONT_DIR's font files (links,
    or copies where links can't be made). libass loads every file in
    fontsdir, and the licence beside the font (OFL.txt, which must ship
    with it) would log "Error opening memory font" twice per captioned GIF."""
    d = os.path.join(work, "fonts")
    os.makedirs(d, exist_ok=True)
    try:
        names = sorted(os.listdir(FONT_DIR))
    except OSError:
        return d
    for name in names:
        src = os.path.join(FONT_DIR, name)
        dst = os.path.join(d, name)
        if not name.lower().endswith(FONT_EXTS) or not os.path.isfile(src) or os.path.lexists(dst):
            continue                       # build_cmd runs again for a retry: already there
        try:
            os.symlink(src, dst)
        except OSError:
            shutil.copyfile(src, dst)
    return d


def encode(p, c, on_progress=None, on_proc=None, cancelled=None):
    """clipper.encode for a GIF plan (c: the clipper module, which calls this).
    Staging folder, then a rename into place, as for MP4s. Returns (final, warnings)."""
    work = tempfile.mkdtemp(prefix="gif-")
    staged = None
    retried = []                  # retry GIFs beside the staged one, removed at the end
    try:
        final = c.unique_path(p.target)
        staged = os.path.join(p.staging, os.path.basename(final))
        os.makedirs(p.staging, exist_ok=True)
        os.makedirs(os.path.dirname(final), exist_ok=True)
        # The bars window from the edges as set (before the cut snap), as the
        # page's preview read it (the snapped edges would miss its cache).
        window = crop_window(p.item, p.start, p.end)
        p = snapped(p, edge_cuts(p.item, p.start, p.end, prefix=c.LOW_PRIORITY, on_proc=on_proc, cancelled=cancelled))
        if cancelled and cancelled():
            raise c.Cancelled()
        crop = detect_bars(p.item, *window, on_proc=on_proc, cancelled=cancelled)
        if cancelled and cancelled():
            raise c.Cancelled()
        total = max(0.1, p.end - p.start)
        log_path = os.path.join(work, "ffmpeg.log")
        t0 = time.monotonic()

        def run(cmd, report=True):
            """One ffmpeg run; its warnings, or ClipError when it fails."""
            with open(log_path, "w") as lf:
                if cancelled and cancelled():
                    raise c.Cancelled()
                proc = subprocess.Popen([*c.LOW_PRIORITY, *cmd], stdout=subprocess.PIPE, stderr=lf, text=True,
                                        errors="replace", start_new_session=True)
                watch = c._Stall(c.EXPORT_STALL, name="gif-watch")   # a hung read
                watch.run(proc)
                try:
                    if on_proc:
                        on_proc(proc)
                    for line in proc.stdout:
                        # "frame:N  pts:N  pts_time:S" per frame read (build_cmd). Writing
                        # the GIF after the read is quick, so reading is 0-99%.
                        if line.startswith("frame:"):
                            watch.kick()
                        if report and on_progress and line.startswith("frame:"):
                            _, _, t = line.rpartition("pts_time:")
                            try:
                                on_progress(min(0.99, max(0.0, float(t)) / total))
                            except ValueError:
                                pass
                    rc = proc.wait()
                    proc.stdout.close()
                finally:
                    watch.done.set()
            if cancelled and cancelled():
                raise c.Cancelled()
            with open(log_path, errors="replace") as f:
                text = f.read().strip()
            if watch.hit:
                raise c.ClipError(f"The GIF stopped making progress for {c.EXPORT_STALL / 60:.0f} minutes "
                                  "and was stopped.", status=504)
            if rc != 0:
                tail = "\n".join(text.splitlines()[-5:])
                err = c.ClipError("The GIF couldn't be made" + (f":\n{tail}" if tail else f" (ffmpeg exited {rc})"))
                err.diag = {"exit_code": rc, "ffmpeg_log": "\n".join(text.splitlines()[-40:]),
                            "ffmpeg_cmd": " ".join(shlex.quote(a) for a in cmd)}
                raise err
            return text

        warnings = run(build_cmd(p, work, staged, c.TONEMAP, crop))
        size = os.path.getsize(staged)
        # Over budget: denoised, then denoised and smaller (RETRY_DENOISE).
        for shrinking in (False, True):
            if size <= GIF_BUDGET:
                break
            # Beside the staged GIF, not in `work`: work is in /tmp, a RAM mount in
            # the container, and a rename can't cross into staging's disk (EXDEV:
            # every over-budget GIF would fail).
            again = f"{staged}.retry{int(shrinking)}.gif"
            retried.append(again)         # removed at the end, a partial one too
            try:
                run(build_cmd(p, work, again, c.TONEMAP, crop, denoise=True,
                              shrink=GIF_BUDGET / size if shrinking else None), report=False)
            except c.ClipError as e:
                log.warning("gif: the smaller retry failed, keeping %d KB: %s", size // 1024, str(e)[:200])
                break
            got = os.path.getsize(again)
            log.info("gif: over budget at %d KB; %s: %d KB", size // 1024,
                     "denoised and smaller" if shrinking else "denoised", got // 1024)
            if got < size:
                os.replace(again, staged)
                size = got
        os.replace(staged, final)
        staged = None
        log.info("gif: %s in %.1fs, %d KB", os.path.basename(final), time.monotonic() - t0,
                 os.path.getsize(final) // 1024)
        return final, warnings
    finally:
        for left in ([staged] if staged else []) + retried:
            if os.path.exists(left):
                try:
                    os.remove(left)
                except OSError:
                    pass
        shutil.rmtree(work, ignore_errors=True)


# ---------- the caption from the dialogue index ----------

OVERLAP_SLOP = 0.1   # as the page's CUT_TOL: a smaller overlap is timing slop, a bigger one two people at once


def _trim_overlaps(lines):
    """Dialogue lines (sorted by start) with a line that runs up to OVERLAP_SLOP
    into the next one ended where the next starts. libass stacks lines that are
    on screen together, so such slop would flash both lines for a frame or two at
    the hand-off. Bigger overlaps (two people at once) stay stacked."""
    out = [dict(ln) for ln in lines]
    for cur, nxt in zip(out, out[1:]):
        if cur["start"] < nxt["start"] < cur["end"] <= nxt["start"] + OVERLAP_SLOP + 1e-9:
            cur["end"] = nxt["start"]
    return out


def default_caption(src, start, end, lang="eng", con=None):
    """The clip's dialogue as caption lines ({start, end, text}, source
    seconds), from the dialogue index (text tracks and OCR'd image
    subtitles alike): the item's dialogue track, not commentary. [] when
    the index has nothing for this file."""
    import index_db as IX
    own = con is None
    try:
        con = con or IX.open_index()
    except Exception as e:
        log.warning("gif caption: index unavailable: %s", e)
        return []
    try:
        row = con.execute("SELECT id FROM media WHERE path = ? AND language = ?"
                          " AND (script IS NULL OR script != 'commentary')"
                          " ORDER BY (script = 'original') DESC, (source = 'text') DESC, id LIMIT 1",
                          (src, lang)).fetchone()
        if not row:
            return []
        rows = con.execute("SELECT start_ms, end_ms, text FROM lines WHERE media_id = ? AND end_ms > ? AND start_ms < ?"
                           " ORDER BY start_ms", (row[0], int(start * 1000), int(end * 1000))).fetchall()
        return _trim_overlaps([{"start": a / 1000, "end": b / 1000, "text": t.replace("\\N", "\n")}
                               for a, b, t in rows])
    finally:
        if own:
            con.close()
