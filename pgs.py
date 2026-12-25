"""pgs.py - image subtitles (Blu-ray PGS) read as text with OCR.

    events = parse_sup(open("track.sup", "rb").read())   # [Bitmap]: start, end, x, y, luma+alpha image
    ass = to_ass(events, ocr(events))                     # an ASS script the ingest rules read like any other
    placed, texts = ocr_stream(iter_sup(data))            # the same a batch at a time (what read_tracks uses)
    ass = read_track(src, pos)                            # both, from a PGS track inside a media file

One of the dialogue index's sources, on by default (indexer.OCR_ENABLED). A
PGS track is a series of standalone bitmaps with start and end times, not
text drawn over the video, so no video frame is ever decoded: each bitmap
is made black-on-white from its own luma and alpha and read with Tesseract
(as pgsrip and PgsToSrt do).

The output is ASS so the ingest rules (ingest.py) clean and classify it
the same way as an embedded text track. Each bitmap becomes one event,
positioned at its bottom centre ({\\an2\\pos}) on the disc's own canvas
(PlayResX/Y from the presentation segment): a bitmap above the subtitle
band (a sign or song translation shown at the top) is then dropped as a
sign by the existing rule, and one in the band reads as dialogue.

Known OCR limits, as measured: I / l / | confusions,
italics read slightly worse, and the music note (Tesseract has no glyph
for it), so sung lines may survive as dialogue unless they're italic and
start with a stray symbol (handled in tidy()).
"""
import logging
import os
import re
import shutil
import struct
import subprocess
import tempfile
import mmap
import threading
import time
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from PIL import Image, ImageOps

TESSERACT = os.environ.get("TESSERACT", "tesseract")
OCR_LANGS = {"eng": "eng"}         # ISO 639-2 -> Tesseract model; more when their models are in the image
BATCH = 120                        # bitmaps per Tesseract run (the model loads once per run)
# Tesseract processes at once, each held to one thread (OMP_THREAD_LIMIT=1):
# unlimited, every process spawns a thread per core and four of them pin all
# 12 threads of a 12-thread CPU at 100% (measured).
# Background work, so a quarter of the CPU at most; INDEX_OCR_THREADS overrides.
OCR_THREADS = int(os.environ.get("INDEX_OCR_THREADS") or max(1, min(4, (os.cpu_count() or 2) // 4)))
MAX_PIXELS = 4096 * 2160            # largest object accepted (a UHD canvas)
MIN_TEXT_HEIGHT = 48               # bitmaps shorter than this are scaled up (DVD-sized PGS, 720p discs)
# A track is decoded and OCR'd a batch at a time (read_tracks): pictures are
# decoded as the stream is read, BATCH at a time go to Tesseract, and each
# batch is let go once read. At most OCR_THREADS + 1 batches of pictures
# exist at once, whatever the length of the track or the number of tracks.
# A batch also closes early at BATCH_BYTES of pictures, and one display set
# may not put more than SHOW_CAP on screen (a corrupt or hostile stream can
# show one large object hundreds of times): past it the track fails with a
# PGSError instead of the app being killed for memory.
BATCH_BYTES = 64 * 1024 * 1024
SHOW_CAP = 256 * 1024 * 1024
# Decoding: objects persist across display sets, and a stream
# can show one big object again and again for a few bytes each time. The
# decoded object is kept for re-showing (up to DECODE_CACHE bytes, the
# latest used), and decoding a track may cost at most DECODE_PER_BYTE work
# units per byte of the stream plus DECODE_SLACK (a unit: one byte of
# run-length data, or DECODE_PIXELS pixels allocated, each ~0.1 us). A
# disc decodes each object about once (well under 1x its size, 15x for
# full-screen objects that are nearly all transparent); past the budget
# the track fails with a PGSError instead of holding the worker for hours.
DECODE_CACHE = 64 * 1024 * 1024
DECODE_PER_BYTE = 32
DECODE_SLACK = 512 * 1024 * 1024        # about a minute of decoding whatever the size
DECODE_PIXELS = 32

OCR_VERSION = 2                    # bump when prepare()/tidy() or the model change enough to be worth re-reading (2: tessdata_best)

PCS, WDS, PDS, ODS, END = 0x16, 0x17, 0x14, 0x15, 0x80


class PGSError(ValueError):
    pass


@dataclass
class Bitmap:
    start_ms: int
    end_ms: int
    x: int                 # top-left on the canvas
    y: int
    image: Image.Image     # mode "LA": luma, alpha
    canvas: tuple          # (width, height) from the presentation segment

    @property
    def w(self):
        return self.image.width

    @property
    def h(self):
        return self.image.height


@dataclass
class Placed:
    """A bitmap once read: where and when it shows, without its picture."""
    start_ms: int
    end_ms: int
    x: int
    y: int
    w: int
    h: int
    canvas: tuple

    @classmethod
    def of(cls, b):
        return cls(b.start_ms, b.end_ms, b.x, b.y, b.w, b.h, b.canvas)


# ---------- reading the .sup stream ----------

def segments(data):
    """(pts_ms, type, payload) for each segment of a .sup stream."""
    i, n = 0, len(data)
    while i + 13 <= n:
        if data[i:i + 2] != b"PG":
            # Some muxers pad; resync on the next magic.
            j = data.find(b"PG", i + 1)
            if j < 0:
                return
            i = j
            continue
        pts, _dts, typ, size = struct.unpack(">IIBH", data[i + 2:i + 13])
        payload = data[i + 13:i + 13 + size]
        if len(payload) < size:
            return                                   # truncated at the end: drop the partial segment
        yield pts // 90, typ, payload
        i += 13 + size


def rle_decode(data, width, height):
    """PGS run-length data -> a bytes object of palette indexes, width*height."""
    out = bytearray(width * height)
    if not isinstance(data, (bytes, bytearray)):
        data = bytes(data)
    x = y = 0
    i, n = 0, len(data)
    while i < n and y < height:
        b = data[i]
        i += 1
        if b:
            # A stretch of literal pixels (every non-zero byte is one pixel):
            # copied in one slice, found by a C-level search for the next 0,
            # rather than a byte at a time (about half the decode).
            k = data.find(0, i)
            if k < 0:
                k = n
            room = width - x
            if room > 0:
                take = min(room, k - i + 1)
                start = y * width + x
                out[start:start + take] = data[i - 1:i - 1 + take]
                x += take
            i = k
            continue
        else:
            if i >= n:
                break
            f = data[i]
            i += 1
            if f == 0:                               # end of line
                x, y = 0, y + 1
                continue
            flags, run = f >> 6, f & 0x3F
            if flags & 1:                             # 14-bit length
                if i >= n:
                    break
                run = (run << 8) | data[i]
                i += 1
            if flags & 2:                             # explicit colour
                if i >= n:
                    break
                color = data[i]
                i += 1
            else:
                color = 0
        if y >= height:
            break
        end = min(width, x + run)
        if color:
            start = y * width + x
            out[start:start + end - x] = bytes([color]) * (end - x)
        x = end
    return bytes(out)


def _palette(payload):
    """{index: (luma 0-255, alpha)} from a palette segment (YCrCb, limited range)."""
    pal = {}
    for k in range(2, len(payload) - 4, 5):
        idx, y, _cr, _cb, a = payload[k:k + 5]
        pal[idx] = (max(0, min(255, round((y - 16) * 255 / 219))), a)
    return pal


def _image(obj, pal, idx=None):
    w, h = obj["w"], obj["h"]
    if idx is None:
        idx = rle_decode(bytes(obj["data"]), w, h)
    lut_l = bytes(pal.get(i, (0, 0))[0] for i in range(256))
    lut_a = bytes(pal.get(i, (0, 0))[1] for i in range(256))
    img = Image.frombytes("L", (w, h), idx)
    return Image.merge("LA", (img.point(list(lut_l)), img.point(list(lut_a))))


def parse_sup(data):
    """Every bitmap shown, with its start and end (iter_sup as a list)."""
    return list(iter_sup(data))


def iter_sup(data):
    """Each bitmap shown, with its start and end, in the order shown, as
    soon as its end is known. A bitmap ends at the next presentation
    segment that changes the screen (a clear, or new objects); a
    palette-only update (a fade) doesn't end it. Objects and palettes
    persist across display sets, as on a disc. Only the pictures on screen
    are held, so a caller that lets each one go holds a handful at a time."""
    showing, shown = [], 0
    pal_store, obj_store = {}, {}
    pcs = None
    decoded, cached = OrderedDict(), 0                # oid -> (object, palette indexes, data length)
    work, budget = 0, DECODE_PER_BYTE * len(data) + DECODE_SLACK

    def indexes(oid, obj):
        nonlocal cached, work
        hit = decoded.get(oid)
        if hit and hit[0] is obj and hit[2] == len(obj["data"]):
            decoded.move_to_end(oid)
            return hit[1]
        work += len(obj["data"]) + obj["w"] * obj["h"] // DECODE_PIXELS
        if work > budget:
            raise PGSError(f"image subtitles too slow to read (the same pictures decoded over and over, "
                           f"by {pcs['pts'] // 60000} min)")
        try:
            idx = rle_decode(bytes(obj["data"]), obj["w"], obj["h"])
        except (ValueError, MemoryError):
            return None
        if hit:
            cached -= len(hit[1])
        decoded[oid] = (obj, idx, len(obj["data"]))
        decoded.move_to_end(oid)
        cached += len(idx)
        while cached > DECODE_CACHE and len(decoded) > 1:
            cached -= len(decoded.popitem(last=False)[1][1])
        if cached > DECODE_CACHE:                     # one object larger than the whole cache
            decoded.clear()
            cached = 0
        return idx

    for pts, typ, p in segments(data):
        if typ == PCS:
            if len(p) < 11:
                continue
            w, h, _fr, _num, state, pal_only, pal_id, nobj = struct.unpack(">HHBHBBBB", p[:11])
            comps, k = [], 11
            for _ in range(nobj):
                if k + 8 > len(p):
                    break
                oid, _win, crop, ox, oy = struct.unpack(">HBBHH", p[k:k + 8])
                k += 8
                c = None
                if crop & 0x80:                       # cropped (0x40 is the forced flag: no rectangle)
                    if k + 8 <= len(p):
                        c = struct.unpack(">HHHH", p[k:k + 8])
                    k += 8
                comps.append((oid, ox, oy, c))
            if state & 0x80:                          # epoch start: nothing carries over
                obj_store.clear()
                pal_store.clear()
                decoded.clear()
                cached = 0
            pcs = {"pts": pts, "canvas": (w, h), "pal_only": bool(pal_only & 0x80),
                   "pal_id": pal_id, "comps": comps}
        elif typ == PDS and len(p) >= 2:
            # A palette update can list only the entries that change.
            pal_store[p[0]] = {**pal_store.get(p[0], {}), **_palette(p)}
        elif typ == ODS and len(p) >= 4:
            oid, _ver, seq = struct.unpack(">HBB", p[:4])
            if seq & 0x80:                            # first fragment: length, size
                if len(p) < 11:
                    continue
                w, h = struct.unpack(">HH", p[7:11])
                if w * h > MAX_PIXELS:                # corrupt or hostile: never allocate gigabytes
                    obj_store.pop(oid, None)
                    continue
                obj_store[oid] = {"w": w, "h": h, "data": bytearray(p[11:])}
            elif oid in obj_store:
                obj_store[oid]["data"] += p[4:]
        elif typ == END and pcs is not None:
            if pcs["pal_only"] and showing:
                pcs = None
                continue
            for b in showing:                         # whatever was up ends here
                b.end_ms = pcs["pts"]
                if b.end_ms > b.start_ms:
                    yield b
            showing, shown = [], 0
            pal = pal_store.get(pcs["pal_id"], {})
            for oid, ox, oy, crop in pcs["comps"]:
                obj = obj_store.get(oid)
                if not obj or not obj["w"] or not obj["h"]:
                    continue
                idx = indexes(oid, obj)                # past the budget: PGSError, the track fails
                if idx is None:
                    continue
                try:
                    img = _image(obj, pal, idx)
                except (ValueError, MemoryError):
                    continue
                if crop:
                    # Clamped to the object: a corrupt rectangle larger than the
                    # picture makes Pillow refuse a huge image, which would fail
                    # the whole file's read.
                    cx, cy, cw, ch = crop
                    cx, cy = min(cx, img.width), min(cy, img.height)
                    img = img.crop((cx, cy, min(img.width, cx + cw), min(img.height, cy + ch)))
                    if not img.width or not img.height:
                        continue
                box = img.getchannel("A").getbbox()
                if box is None:
                    continue                          # fully transparent: a clear in disguise
                # Keep only the visible part. Some discs send every line as a
                # full-screen object; held whole, one remux's track passed 8 GB
                # and the container was killed for memory. Same OCR (prepare()
                # crops to the ink anyway); the position is the visible box's.
                if box != (0, 0, img.width, img.height):
                    img = img.crop(box)
                    ox, oy = ox + box[0], oy + box[1]
                shown += img.width * img.height * 2
                if shown > SHOW_CAP:
                    raise PGSError(f"image subtitles too large to read ({shown // 2**20} MB of pictures on screen "
                                   f"at {pcs['pts'] // 60000} min)")
                showing.append(Bitmap(pcs["pts"], pcs["pts"] + 10_000, ox, oy, img, pcs["canvas"]))
            pcs = None
    # Still up at the end of the stream: keep the 10 s guess.
    for b in showing:
        if b.end_ms > b.start_ms:
            yield b


def count_sup(data):
    """Pictures a .sup stream shows, counted from its segments without
    decoding any (fast): the OCR's time-left clock needs the number before
    the first picture is read. An estimate: a picture that turns out fully
    transparent counts here but isn't read."""
    n, nobj, pal_only = 0, 0, False
    for _pts, typ, p in segments(data):
        if typ == PCS and len(p) >= 11:
            pal_only, nobj = bool(p[8] & 0x80), p[10]
        elif typ == END:
            if not pal_only:
                n += nobj
            nobj, pal_only = 0, False
    return n


# ---------- OCR ----------

log = logging.getLogger("uvicorn.error")
MAX_OCR_WIDTH = 30000            # Tesseract refuses pictures 32,767 px wide or more


def prepare(img):
    """Black text on white, as Tesseract wants it. Ink is light and opaque
    (the fill); the outline is dark, so it turns white and separates the
    letters instead of joining them."""
    lum, alpha = img.getchannel("L"), img.getchannel("A")
    ink = Image.composite(lum, Image.new("L", img.size, 0), alpha)       # transparent -> 0
    bw = ink.point(lambda v: 0 if v >= 128 else 255)
    box = ImageOps.invert(bw).getbbox()
    if box:
        bw = bw.crop(box)
    if bw.height < MIN_TEXT_HEIGHT:
        # Never past Tesseract's width limit (a stray 700x1 bar would scale to
        # 33,632 px and Tesseract would refuse its batch).
        f = min(MIN_TEXT_HEIGHT / max(1, bw.height), MAX_OCR_WIDTH / max(1, bw.width))
        bw = bw.resize((max(1, round(bw.width * f)), max(1, round(bw.height * f))), Image.LANCZOS)
        bw = bw.point(lambda v: 0 if v < 128 else 255)
    return ImageOps.expand(bw, border=16, fill=255)


def available(lang="eng"):
    """Tesseract and a model for lang are installed."""
    if lang not in OCR_LANGS or not shutil.which(TESSERACT):
        return False
    try:
        r = subprocess.run([TESSERACT, "--list-langs"], capture_output=True, text=True, errors="replace", timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return OCR_LANGS[lang] in r.stdout.split()


def _ocr_batch(images, lang):
    """Text of each image, one Tesseract run (pages separated by form feeds)."""
    with tempfile.TemporaryDirectory(prefix="ocr-") as work:
        paths = []
        for k, im in enumerate(images):
            p = os.path.join(work, f"{k:05d}.png")
            im.save(p)
            paths.append(p)
        listing = os.path.join(work, "list.txt")
        with open(listing, "w") as f:
            f.write("\n".join(paths) + "\n")
        base = os.path.join(work, "out")
        r = subprocess.run(["nice", "-n", "15", TESSERACT, listing, base, "-l", OCR_LANGS[lang], "--psm", "6",
                            "-c", "page_separator=\f"], capture_output=True, text=True, errors="replace", timeout=600,
                           env={**os.environ, "OMP_THREAD_LIMIT": "1"})
        if r.returncode != 0:
            raise PGSError(f"tesseract failed: {r.stderr.strip()[-200:]}")
        with open(base + ".txt", encoding="utf-8", errors="replace") as f:
            pages = f.read().split("\f")
    pages = pages[:len(images)]
    pages += [""] * (len(images) - len(pages))
    return pages


def _read_batch(batch, lang, prep):
    """Tesseract's text for a batch of bitmaps, in order."""
    imgs = [prep(b.image) for b in batch]
    try:
        return _ocr_batch(imgs, lang)
    except PGSError as e:
        # One picture Tesseract refuses would fail its batch, its track and
        # every image track read with it: so each picture once more on its
        # own, and only the refused ones read as blank.
        log.warning("ocr: a batch of %d failed (%s); reading them one at a time", len(imgs), str(e)[:160])
        res, bad = [], 0
        for im in imgs:
            try:
                res += _ocr_batch([im], lang)
            except PGSError:
                res.append("")
                bad += 1
        if bad == len(imgs):
            # Every picture refused alone too: Tesseract itself is broken
            # (no language data, killed, a bad binary). The file's read
            # fails, never saved with blank lines.
            raise e
        return res


def ocr(bitmaps, lang="eng", progress=None, prep=None):
    """Text for each bitmap (tidied), in order. prep: how a bitmap is made
    ready for Tesseract (prepare; vobsub.prepare scales DVD text up first)."""
    if not bitmaps:
        return []
    # Prepared a batch at a time, so only OCR_THREADS batches of scaled-up
    # pictures exist at once (a long DVD track scaled 3x is ~1 GB all at once).
    prep = prep or prepare
    batches = [bitmaps[i:i + BATCH] for i in range(0, len(bitmaps), BATCH)]
    done = [0]

    def run(batch):
        res = _read_batch(batch, lang, prep)
        done[0] += len(batch)
        if progress:
            progress(done[0] / len(bitmaps))
        return res

    with ThreadPoolExecutor(OCR_THREADS) as pool:
        pages = [t for res in pool.map(run, batches) for t in res]
    return [tidy(t) for t in pages]


def ocr_stream(bitmaps, lang="eng", progress=None, prep=None, total=None):
    """([Placed], [text]) for bitmaps given one at a time (iter_sup): decoded
    as Tesseract needs them, BATCH at a time (or BATCH_BYTES of pictures),
    and let go once read, so at most OCR_THREADS + 1 batches of pictures
    exist at once. progress(0..1)
    against total (an estimate, count_sup); it reaches 1 at the end."""
    prep = prep or prepare
    placed, texts, done = [], [], 0
    pending = deque()

    def collect():
        nonlocal done
        metas, fut = pending.popleft()
        res = fut.result()
        placed.extend(metas)
        texts.extend(tidy(t) for t in res)
        done += len(metas)
        if progress:
            progress(min(0.99, done / total) if total else 0.0)

    with ThreadPoolExecutor(OCR_THREADS) as pool:
        try:
            batch, size = [], 0
            for b in bitmaps:
                batch.append(b)
                size += b.w * b.h * 2
                if len(batch) == BATCH or size >= BATCH_BYTES:
                    pending.append(([Placed.of(x) for x in batch], pool.submit(_read_batch, batch, lang, prep)))
                    batch, size = [], 0
                    while len(pending) > OCR_THREADS:
                        collect()
            if batch:
                pending.append(([Placed.of(x) for x in batch], pool.submit(_read_batch, batch, lang, prep)))
            batch = None
            while pending:
                collect()
        except BaseException:
            for _, fut in pending:
                fut.cancel()
            raise
    if progress:
        progress(1.0)
    return placed, texts


_PIPE_I = re.compile(r"(?<![^\s\"'(\-])\|(?=[\s'.,!?]|$)|(?<=\s)\|(?=[a-z])")
_LONE_L = re.compile(r"(?<![^\s\"'(\-])l(?=[\s'.,!?]|$|'m|'ll|'d|'ve)")
_NOTE_TOKEN = r"(?:[J♪♫#£&$f]|Jf|Ji|J\\.)"
_NOTE_START = re.compile(r"^\s*" + _NOTE_TOKEN + r"[.,]?\s+(?=\S)")
_NOTE_END = re.compile(r"\s+" + _NOTE_TOKEN + r"[.,]?\s*$")


def tidy(text):
    """Tesseract's text made into a subtitle line: lines joined with \\N,
    the usual I / l / | confusions fixed, a leading music-note look-alike
    turned back into ♪ (so the ingest rules drop sung lines)."""
    rows = []
    for row in (text or "").split("\n"):
        row = " ".join(row.split())
        if not row:
            continue
        row = _PIPE_I.sub("I", row)
        row = _LONE_L.sub("I", row)
        row = row.replace("’", "'").replace("‘", "'")
        if row[0] in "♪♫" or (_NOTE_START.match(row) and _NOTE_END.search(row)):
            # A music note at both ends, read as J or # (Tesseract has no glyph for it).
            row = "♪ " + _NOTE_END.sub("", _NOTE_START.sub("", row)) + " ♪"
        rows.append(row)
    return "\\N".join(rows)


# ---------- as ASS ----------

def _ass_time(ms):
    cs = max(0, round(ms / 10))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def to_ass(bitmaps, texts):
    """An ASS script of the OCR'd lines, positioned where the disc shows them."""
    w, h = bitmaps[0].canvas if bitmaps else (1920, 1080)
    head = ("[Script Info]\nScriptType: v4.00+\n"
            f"PlayResX: {w}\nPlayResY: {h}\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
            "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, "
            "Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            "Style: Default,Arial,48,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,"
            "2,10,10,10,1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
    rows = []
    for b, t in sorted(zip(bitmaps, texts), key=lambda bt: (bt[0].start_ms, bt[0].y)):
        if not t:
            continue
        cx, by = b.x + b.w // 2, b.y + b.h
        rows.append(f"Dialogue: 0,{_ass_time(b.start_ms)},{_ass_time(b.end_ms)},Default,,0,0,0,,"
                    f"{{\\an2\\pos({cx},{by})}}{t}")
    return head + "\n".join(rows) + ("\n" if rows else "")


# ---------- from a media file ----------

# Where a read copies a file's image tracks out to, before OCR: on disk
# beside the dialogue index (/config/.ocr-work), not /tmp. /tmp is often RAM
# (the example compose's tmpfs counts against the container's memory), and a
# heavy Blu-ray's English tracks can come to 1 GB (enough to be killed for
# memory on a 2 GB machine). Each copy is read from its file (mmap), not
# loaded whole, and deleted when the read ends.
# OCR_WORK_DIR overrides; if the folder can't be made, the system's temp.
STALE_WORK = 6 * 3600              # a leftover older than this (a crash mid-read) is cleared
_work = {"root": None, "swept": False}
_work_lock = threading.Lock()


def work_root():
    """The folder image tracks are copied into (made on first use; stale
    leftovers cleared once per process), or None for the system's temp."""
    with _work_lock:
        if _work["root"] is None:
            root = os.environ.get("OCR_WORK_DIR")
            if not root:
                import index_db
                root = os.path.join(os.path.dirname(os.path.abspath(index_db.DB_PATH)), ".ocr-work")
            try:
                os.makedirs(root, exist_ok=True)
                if not os.access(root, os.W_OK):
                    raise PermissionError(root)
                _work["root"] = root
            except OSError as e:
                log.warning("image subtitles: can't use %s for copied tracks (%s): the system's temp folder", root, e)
                _work["root"] = ""
        root = _work["root"] or None
        if root and not _work["swept"]:
            _work["swept"] = True
            now = time.time()
            for name in os.listdir(root):
                path = os.path.join(root, name)
                try:
                    if now - os.lstat(path).st_mtime > STALE_WORK:
                        shutil.rmtree(path) if os.path.isdir(path) else os.remove(path)
                except OSError:
                    pass
        return root


def work_dir(prefix):
    """A temporary folder for one read's copied-out tracks (work_root)."""
    return tempfile.TemporaryDirectory(prefix=prefix, dir=work_root())


def map_file(path):
    """A copied-out track, readable like bytes without loading it (mmap);
    b"" when it's missing or empty. Close it when done (close_map)."""
    try:
        with open(path, "rb") as f:
            if os.fstat(f.fileno()).st_size == 0:
                return b""
            return mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
    except (OSError, ValueError):
        return b""


def close_map(m):
    if isinstance(m, mmap.mmap):
        m.close()


def extract_sup(src, pos, dst, timeout=900):
    """Copy subtitle stream `pos` (0-based among subtitle streams) of src to a .sup file."""
    r = subprocess.run(["nice", "-n", "10", "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                        "-i", src, "-map", f"0:s:{pos}", "-c:s", "copy", "-f", "sup", dst],
                       capture_output=True, text=True, errors="replace", timeout=timeout)
    if r.returncode != 0:
        raise PGSError(f"couldn't extract the PGS track: {r.stderr.strip()[-200:]}")


def read_track(src, pos, lang="eng", progress=None):
    """ASS text of PGS track `pos` of a media file, by OCR."""
    return read_tracks(src, [pos], lang, progress)[pos]


def copy_out(cmd, timeout, duration=None, on_copy=None):
    """Run the ffmpeg pass that copies image tracks out of a media file;
    (returncode, stderr tail). With on_copy and the file's duration, the
    video is also stream-copied to the null muxer and on_copy(0..1) follows
    the read position (-progress), so the bar moves during what is often
    the longer half of a read (otherwise it can sit at 0% for 40 s)."""
    if not (on_copy and duration):
        r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout)
        return r.returncode, r.stderr.strip()[-200:]
    cmd = cmd[:cmd.index("-i")] + ["-nostats", "-progress", "pipe:1"] + cmd[cmd.index("-i"):] \
        + ["-map", "0:V:0?", "-c", "copy", "-f", "null", "-"]
    # The limit is time without progress here: the loop below only ends when
    # ffmpeg closes its output, so a wait(timeout) after it would never fire
    # and a stalled read would hang the worker for good. A read that keeps
    # moving may take longer (a large remux on a slow share).
    with tempfile.TemporaryFile("w+", errors="replace") as err, \
            subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, text=True, errors="replace",
                             start_new_session=True) as proc:
        last, hit, done = [time.monotonic()], [False], threading.Event()

        def watch():
            while not done.wait(0.5):
                if proc.poll() is None and time.monotonic() - last[0] > timeout:
                    hit[0] = True
                    try:
                        os.killpg(proc.pid, 9)       # its whole group: nothing left holding the pipe
                    except (ProcessLookupError, PermissionError):
                        proc.kill()
                    return
        threading.Thread(target=watch, daemon=True, name="pgs-copy-watch").start()
        try:
            seen = 0
            for line in proc.stdout:
                k, _, v = line.strip().partition("=")
                if k == "out_time_us" and v.isdigit() and int(v) > seen:
                    seen = int(v)
                    last[0] = time.monotonic()
                    on_copy(min(0.99, seen / 1e6 / duration))
            rc = proc.wait()
        finally:
            done.set()
        if hit[0]:
            raise subprocess.TimeoutExpired(cmd, timeout)
        err.seek(0)
        if rc == 0:
            on_copy(1.0)
        return rc, err.read().strip()[-200:]


def read_tracks(src, positions, lang="eng", progress=None, timeout=900, duration=None, on_copy=None, on_count=None):
    """{pos: ASS text} for several PGS tracks: one ffmpeg pass for all of
    them (the packets are interleaved with the video, so each extra pass
    would read the whole file again), then OCR per track. progress(0..1):
    the OCR; on_copy(0..1): the copy pass (copy_out); on_count(n): the
    pictures to OCR, known before the OCR starts (the time-left clock)."""
    out = {}
    with work_dir("pgs-") as work:
        cmd = ["nice", "-n", "10", "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", src]
        for p in positions:
            cmd += ["-map", f"0:s:{p}", "-c:s", "copy", "-f", "sup", os.path.join(work, f"{p}.sup")]
        rc, err = copy_out(cmd, timeout, duration, on_copy)
        if rc != 0:
            raise PGSError(f"couldn't extract the PGS track: {err}")
        # Each track read from its copy on disk (map_file), not loaded: the
        # copies plus a loaded second set held 1.6 GB for one heavy Blu-ray.
        datas = {p: map_file(os.path.join(work, f"{p}.sup")) for p in positions}
        try:
            # One track at a time, each decoded and OCR'd a batch at a time
            # (ocr_stream): memory for pictures stays a few batches, whatever the
            # length of the track or the number of tracks (a long, wordy Blu-ray
            # track decoded whole held 1.5 GB of pictures).
            counts = {p: count_sup(datas[p]) for p in positions}
            if on_count:
                on_count(sum(counts.values()))         # an estimate; the exact count once read
            if progress:
                progress(0.0)                          # the OCR has started (the time-left clock's second step)
            read = 0
            for k, p in enumerate(positions):
                if p in out:                           # listed twice: read once
                    continue
                step = (lambda f, k=k: progress((k + f) / len(positions))) if progress else None
                placed, texts = ocr_stream(iter_sup(datas[p]), lang, step, total=counts[p])
                out[p] = to_ass(placed, texts) if placed else ""
                read += len(placed)
                del placed, texts
        finally:
            for m in datas.values():
                close_map(m)
    if on_count:
        on_count(read)
    return out


__all__ = ["Bitmap", "Placed", "PGSError", "parse_sup", "iter_sup", "count_sup", "ocr", "ocr_stream", "tidy",
           "to_ass", "read_track", "read_tracks", "available",
           "prepare", "extract_sup", "rle_decode"]
