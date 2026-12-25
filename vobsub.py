"""vobsub.py - DVD image subtitles (VobSub, dvd_subtitle) read as text with OCR.

    tracks = read_mks(open("subs.mks", "rb").read())  # {track no: Track}: header (.idx text) and packets
    bitmaps = to_bitmaps(track)                         # [pgs.Bitmap]: start, end, x, y, image
    ass = read_tracks(src, [pos])[pos]                  # both, from VobSub tracks inside a media file
    ass = read_idx("Movie.en.idx")                      # a sidecar .idx/.sub pair

The same idea as pgs.py: no video frame is decoded. ffmpeg copies the
subtitle packets into a small Matroska file (one pass over the media for
every track wanted, as for PGS); each packet is a DVD sub-picture unit
(SPU) that this module decodes itself, then pgs.ocr reads it and
pgs.to_ass writes the ASS the ingest rules clean like any other track.

DVD subtitles differ from Blu-ray's in what makes them hard to read:
- 2 bits a pixel: four colours per subtitle (background, text, outline,
  anti-alias), chosen from the track's 16-colour palette. Which one is the
  text varies by disc (white text in a black outline is common; yellow
  text, grey text, or a light outline round dark text all occur), and
  some rips carry a wrong palette. So the text colour is found from the
  picture, not the palette: the outline is what touches the transparent
  background, the text is the colour that touches it least
  (`ink_colour`). The palette is only used to decide whether the
  anti-alias colour belongs to the text or to the outline.
- 720x480 (NTSC) or 720x576 (PAL), interlaced (rows alternate between two
  fields) and small: a line of text is 20-30 px tall, so the text is
  scaled up DVD_SCALE times before OCR (pgs.prepare then makes it black on
  white as for PGS).
Anamorphic (16:9) discs store the text squeezed horizontally; Tesseract
reads it without un-squeezing (not measured on a real disc).
"""
import os
import re

from PIL import Image, ImageChops, ImageFilter

import pgs

CODECS = {"vobsub", "dvd_subtitle", "dvdsub"}
DVD_SCALE = 3
OCR_VERSION = 1                    # bump when the decoding or ink choice changes enough to read again
MAX_PACKET = 65536                 # an SPU's size field is 16 bits
DEFAULT_SIZE = (720, 480)
MAX_CANVAS = (1920, 1088)          # DVDs are 720x576 at most; anything bigger in a header is ignored
END_GUESS_MS = 5000                # no stop command and no next packet


class VobSubError(ValueError):
    pass


# ---------- Matroska (just enough to read what ffmpeg writes) ----------

SEGMENT, CLUSTER, TRACKS, TRACK_ENTRY, INFO = 0x18538067, 0x1F43B675, 0x1654AE6B, 0xAE, 0x1549A966
TIMESTAMP_SCALE, TRACK_NUMBER, CODEC_ID, CODEC_PRIVATE, LANGUAGE = 0x2AD7B1, 0xD7, 0x86, 0x63A2, 0x22B59C
LANGUAGE_BCP47, CLUSTER_TS, SIMPLE_BLOCK, BLOCK_GROUP, BLOCK, BLOCK_DURATION = 0x22B59D, 0xE7, 0xA3, 0xA0, 0xA1, 0x9B
_MASTERS = {SEGMENT, CLUSTER, TRACKS, TRACK_ENTRY, INFO, BLOCK_GROUP}


def _vint(data, i, keep_marker):
    """(value, next index) of an EBML variable-length integer."""
    if i >= len(data):
        raise VobSubError("truncated Matroska")
    b = data[i]
    n = 1
    mask = 0x80
    while n <= 8 and not (b & mask):
        n += 1
        mask >>= 1
    if n > 8 or i + n > len(data):
        raise VobSubError("bad Matroska element")
    v = b if keep_marker else b & (mask - 1)
    for k in range(1, n):
        v = (v << 8) | data[i + k]
    unknown = not keep_marker and v == (1 << (7 * n)) - 1
    return (None if unknown else v), i + n


def _elements(data, start, end):
    """(id, payload start, payload end) of the elements in data[start:end]."""
    i = start
    while i < end:
        try:
            eid, i = _vint(data, i, True)
            size, i = _vint(data, i, False)
        except VobSubError:
            return
        stop = end if size is None else min(end, i + size)
        yield eid, i, stop
        i = stop


def _uint(b):
    return int.from_bytes(b, "big") if b else 0


class Track:
    def __init__(self):
        self.codec = ""
        self.lang = ""
        self.header = ""                # the .idx text (size, palette) from CodecPrivate
        self.packets = []               # [(ms, duration ms or None, SPU bytes)]


def read_mks(data):
    """{track number: Track} of a Matroska file's subtitle tracks and packets."""
    tracks, scale = {}, 1_000_000

    def walk(start, end, depth=0):
        nonlocal scale
        for eid, a, b in _elements(data, start, end):
            if (eid == SEGMENT and depth == 0) or (eid == TRACKS and depth == 1):
                walk(a, b, depth + 1)
            elif eid == INFO:
                for e2, a2, b2 in _elements(data, a, b):
                    if e2 == TIMESTAMP_SCALE:
                        scale = _uint(data[a2:b2]) or scale
            elif eid == TRACK_ENTRY:
                t, num = Track(), None
                for e2, a2, b2 in _elements(data, a, b):
                    if e2 == TRACK_NUMBER:
                        num = _uint(data[a2:b2])
                    elif e2 == CODEC_ID:
                        t.codec = data[a2:b2].decode("ascii", "replace").rstrip("\0")
                    elif e2 == CODEC_PRIVATE:
                        t.header = data[a2:b2].decode("latin-1")
                    elif e2 in (LANGUAGE, LANGUAGE_BCP47) and not t.lang:
                        t.lang = data[a2:b2].decode("ascii", "replace").rstrip("\0")
                if num is not None:
                    tracks[num] = t
            elif eid == CLUSTER:
                ts = 0
                for e2, a2, b2 in _elements(data, a, b):
                    if e2 == CLUSTER_TS:
                        ts = _uint(data[a2:b2])
                    elif e2 == SIMPLE_BLOCK:
                        _block(data, a2, b2, ts, None)
                    elif e2 == BLOCK_GROUP:
                        dur, blk = None, None
                        for e3, a3, b3 in _elements(data, a2, b2):
                            if e3 == BLOCK:
                                blk = (a3, b3)
                            elif e3 == BLOCK_DURATION:
                                dur = _uint(data[a3:b3])
                        if blk:
                            _block(data, blk[0], blk[1], ts, dur)

    def _block(d, a, b, cluster_ts, dur):
        try:
            num, i = _vint(d, a, False)
        except VobSubError:
            return
        if i + 3 > b or num not in tracks:
            return
        rel = int.from_bytes(d[i:i + 2], "big", signed=True)
        if d[i + 2] & 0x06:              # laced: ffmpeg never laces subtitles
            return
        ms = (cluster_ts + rel) * scale // 1_000_000
        tracks[num].packets.append((ms, None if dur is None else dur * scale // 1_000_000, bytes(d[i + 3:b])))

    walk(0, len(data))
    return tracks


# ---------- the .idx header ----------

def parse_header(text):
    """((width, height), [16 (r, g, b)] or None) from .idx / CodecPrivate text."""
    size, pal = DEFAULT_SIZE, None
    m = re.search(r"^\s*size:\s*(\d+)\s*x\s*(\d+)", text or "", re.M | re.I)
    if m and 0 < int(m[1]) <= MAX_CANVAS[0] and 0 < int(m[2]) <= MAX_CANVAS[1]:
        size = (int(m[1]), int(m[2]))
    m = re.search(r"^\s*palette:\s*(.+)$", text or "", re.M | re.I)
    if m:
        cols = [c.strip() for c in m[1].split(",")]
        try:
            pal = [(int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)) for c in cols[:16]]
        except (ValueError, IndexError):
            pal = None
        if pal and len(pal) < 16:
            pal += [(0, 0, 0)] * (16 - len(pal))
    return size, pal


# ---------- sub-picture units ----------

class SPU:
    def __init__(self):
        self.start_ms = 0               # from the packet's own time
        self.stop_ms = None
        self.colors = (0, 1, 2, 3)      # palette entry of each 2-bit value
        self.alpha = (0, 15, 15, 15)
        self.box = None                 # (x1, y1, x2, y2), inclusive
        self.offsets = None             # RLE start of the top and bottom field


def _delay_ms(d):
    return d * 1024 // 90               # 90 kHz units of 1024


def parse_spu(pkt):
    """The display commands of one SPU packet. Raises VobSubError."""
    if len(pkt) < 4:
        raise VobSubError("short SPU")
    size = int.from_bytes(pkt[0:2], "big")
    ctrl = int.from_bytes(pkt[2:4], "big")
    if size > len(pkt) or ctrl < 4 or ctrl >= size:
        raise VobSubError("bad SPU header")
    s = SPU()
    seen, start_set = set(), False
    while ctrl not in seen and ctrl + 4 <= size:
        seen.add(ctrl)
        delay = _delay_ms(int.from_bytes(pkt[ctrl:ctrl + 2], "big"))
        nxt = int.from_bytes(pkt[ctrl + 2:ctrl + 4], "big")
        i = ctrl + 4
        while i < size:
            cmd = pkt[i]
            i += 1
            if cmd == 0xFF:
                break
            if cmd in (0x00, 0x01):     # (forced) start display
                if not start_set:
                    s.start_ms, start_set = delay, True
            elif cmd == 0x02:           # stop display
                if s.stop_ms is None and (start_set or delay > 0):
                    s.stop_ms = delay
            elif cmd == 0x03:           # palette entries for values 3, 2, 1, 0
                if i + 2 > size:
                    break
                v = int.from_bytes(pkt[i:i + 2], "big")
                s.colors = (v & 0xF, (v >> 4) & 0xF, (v >> 8) & 0xF, (v >> 12) & 0xF)
                i += 2
            elif cmd == 0x04:           # alpha of values 3, 2, 1, 0
                if i + 2 > size:
                    break
                v = int.from_bytes(pkt[i:i + 2], "big")
                s.alpha = (v & 0xF, (v >> 4) & 0xF, (v >> 8) & 0xF, (v >> 12) & 0xF)
                i += 2
            elif cmd == 0x05:           # coordinates, 12 bits each
                if i + 6 > size:
                    break
                c = pkt[i:i + 6]
                x1 = (c[0] << 4) | (c[1] >> 4)
                x2 = ((c[1] & 0xF) << 8) | c[2]
                y1 = (c[3] << 4) | (c[4] >> 4)
                y2 = ((c[4] & 0xF) << 8) | c[5]
                s.box = (x1, y1, x2, y2)
                i += 6
            elif cmd == 0x06:           # RLE offsets
                if i + 4 > size:
                    break
                s.offsets = (int.from_bytes(pkt[i:i + 2], "big"), int.from_bytes(pkt[i + 2:i + 4], "big"))
                i += 4
            else:                       # 0x07 (colour/contrast change) and unknown: can't skip safely
                break
        if nxt == ctrl:
            break
        ctrl = nxt
    if s.box is None or s.offsets is None:
        raise VobSubError("SPU without picture")
    return s


def rle_decode(pkt, offsets, width, height):
    """2-bit values, width*height, from the two interlaced fields."""
    out = bytearray(width * height)
    for field, start in enumerate(offsets):
        pos = start * 2                 # in nibbles
        end = len(pkt) * 2
        y = field
        x = 0

        def nib():
            nonlocal pos
            if pos >= end:
                raise IndexError
            b = pkt[pos >> 1]
            v = (b >> 4) if not (pos & 1) else (b & 0xF)
            pos += 1
            return v

        try:
            while y < height:
                v = nib()
                if v < 0x4:
                    v = (v << 4) | nib()
                    if v < 0x10:
                        v = (v << 4) | nib()
                        if v < 0x40:
                            v = (v << 4) | nib()
                run, color = v >> 2, v & 3
                if run == 0:            # to the end of the line
                    run = width - x
                end_x = min(width, x + run)
                if color:
                    out[y * width + x:y * width + end_x] = bytes([color]) * (end_x - x)
                x = end_x
                if x >= width:
                    x = 0
                    y += 2
                    if pos & 1:         # lines start on a byte
                        pos += 1
        except IndexError:
            pass
    return bytes(out)


# ---------- which colour is the text ----------

def _lum(rgb):
    r, g, b = rgb
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def ink_values(values, width, height, alpha, colors=None, palette=None):
    """The 2-bit values that are the text's own pixels (fill, and its
    anti-alias when the palette says it's closer to the fill than to the
    outline). The fill is the visible value touching the background least:
    an outline surrounds the text, so it always borders the background."""
    img = Image.frombytes("L", (width, height), values)
    hist = img.histogram()[:4]
    used = [v for v in range(4) if hist[v]]
    clear = {v for v in used if alpha[v] == 0}
    if not clear and used:
        # Every value opaque (a boxed subtitle): the background is what fills the edges.
        edge = [0] * 4
        for k, n in enumerate(Image.frombytes("L", (width, height), values).crop((0, 0, width, 1)).histogram()[:4]):
            edge[k] += n
        for k, n in enumerate(img.crop((0, height - 1, width, height)).histogram()[:4]):
            edge[k] += n
        clear = {max(range(4), key=lambda k: edge[k])}
    visible = [v for v in used if v not in clear]
    if len(visible) <= 1:
        return set(visible)
    bg = img.point([255 if v in clear else 0 for v in range(4)] + [0] * 252)
    near = Image.new("L", (width + 2, height + 2), 255)       # outside the box counts as background
    near.paste(bg, (1, 1))
    near = near.filter(ImageFilter.MaxFilter(3)).crop((1, 1, width + 1, height + 1))
    total = sum(hist[v] for v in visible)
    ratio = {}
    for v in visible:
        mask = img.point([255 if k == v else 0 for k in range(4)] + [0] * 252)
        touching = ImageChops.darker(mask, near).histogram()[255]
        ratio[v] = touching / hist[v]
    big = [v for v in visible if hist[v] >= 0.05 * total] or visible
    fill = min(big, key=lambda v: ratio[v])
    outline = max(visible, key=lambda v: ratio[v])
    ink = {fill}
    if palette and colors and outline != fill:
        lf, lo = _lum(palette[colors[fill]]), _lum(palette[colors[outline]])
        if abs(lf - lo) >= 40:          # a palette that tells them apart
            for v in visible:
                if v not in (fill, outline) and abs(_lum(palette[colors[v]]) - lf) < abs(_lum(palette[colors[v]]) - lo):
                    ink.add(v)
    return ink


def bitmap(spu, pkt, palette, canvas, start_ms, end_ms):
    """A pgs.Bitmap (LA: text white and opaque, the rest black and clear) or None."""
    x1, y1, x2, y2 = spu.box
    w, h = x2 - x1 + 1, y2 - y1 + 1
    # A real subtitle fits the picture; a box past it is corrupt (and could
    # ask for gigabytes once scaled up for OCR).
    if w <= 0 or h <= 0 or x2 >= canvas[0] or y2 >= canvas[1]:
        return None
    vals = rle_decode(pkt, spu.offsets, w, h)
    ink = ink_values(vals, w, h, spu.alpha, spu.colors, palette)
    if not ink:
        return None
    img = Image.frombytes("L", (w, h), vals).point([255 if v in ink else 0 for v in range(4)] + [0] * 252)
    box = img.getbbox()
    if box is None:
        return None
    img = img.crop(box)
    return pgs.Bitmap(start_ms, end_ms, x1 + box[0], y1 + box[1], Image.merge("LA", (img, img)), canvas)


def to_bitmaps(track):
    """Every subtitle shown on a track, with its start and end."""
    canvas, palette = parse_header(track.header)
    pkts = sorted(track.packets, key=lambda p: p[0])
    out = []
    for k, (ms, dur, pkt) in enumerate(pkts):
        if len(pkt) > MAX_PACKET:
            continue
        try:
            spu = parse_spu(pkt)
        except VobSubError:
            continue
        start = ms + spu.start_ms
        if spu.stop_ms is not None and spu.stop_ms > spu.start_ms:
            end = ms + spu.stop_ms
        elif dur:
            end = ms + dur
        else:
            end = start + END_GUESS_MS
        if k + 1 < len(pkts):
            end = min(end, pkts[k + 1][0])      # the next subtitle replaces this one
        if end <= start:
            continue
        b = bitmap(spu, pkt, palette, canvas, start, end)
        if b is not None:
            out.append(b)
    return out


# ---------- OCR ----------

def prepare(img):
    """DVD text scaled up before pgs.prepare: smoothed, so the 2-bit stair
    steps don't read as broken strokes."""
    big = img.resize((img.width * DVD_SCALE, img.height * DVD_SCALE), Image.LANCZOS)
    return pgs.prepare(big)


# DVD-only misreads, seen on real discs and never on Blu-ray: a capital I
# read as { or [ ("{sland", "[vy's", "{ am"), and a question mark read as a
# closing quote before it ("does”?").
_BRACE_I = re.compile(r"(?<![^\s\"'(\-])\{(?=[A-Za-z\s']|$)")
_BRACKET_I = re.compile(r"(?<![^\s\"'(\-])\[(?=[A-Za-z\s']|$)")
_ROMAN = re.compile(r"(?<!\S)[\[{|Il]*[\[{][\[{|Il]*(?=[\s.,!?]|$)")
_QUOTE_Q = re.compile(r"”(?=[?!])")


def tidy_dvd(text):
    """pgs.tidy's line with the VobSub-only confusions fixed. A [ stays when
    the line has a ] (an SDH tag like [SIGHS]); a trailing ” is dropped only
    when nothing opens it."""
    if not text:
        return text
    rows = []
    for row in text.split("\\N"):
        row = _ROMAN.sub(lambda m: "I" * len(m.group()) if len(m.group()) > 1 else m.group(), row)
        row = _BRACE_I.sub("I", row)
        if "]" not in text:
            row = _BRACKET_I.sub("I", row)
        row = _QUOTE_Q.sub("", row)
        rows.append(row)
    out = "\\N".join(rows)
    if out.endswith("”") and not any(c in out[:-1] for c in "\"“”"):
        out = out[:-1]
    return out


def ocr_track(track, lang="eng", progress=None, bitmaps=None):
    bitmaps = to_bitmaps(track) if bitmaps is None else bitmaps
    if not bitmaps:
        return ""
    texts = [tidy_dvd(t) for t in pgs.ocr(bitmaps, lang, progress, prep=prepare)]
    return pgs.to_ass(bitmaps, texts)


# ---------- from a media file or a sidecar ----------

def _extract(cmd, timeout, duration=None, on_copy=None):
    rc, err = pgs.copy_out(cmd, timeout, duration, on_copy)
    if rc != 0:
        raise VobSubError(f"couldn't extract the VobSub track: {err}")


def read_tracks(src, positions, lang="eng", progress=None, timeout=900, duration=None, on_copy=None, on_count=None):
    """{pos: ASS text} for VobSub tracks of a media file (0-based among its
    subtitle streams): one ffmpeg pass copies them all into a Matroska
    file, then each is decoded and OCR'd."""
    out = {}
    with pgs.work_dir("vobsub-") as work:   # on disk, not /tmp (pgs.work_root)
        dst = os.path.join(work, "subs.mks")
        cmd = ["nice", "-n", "10", "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", src]
        for p in positions:
            cmd += ["-map", f"0:s:{p}"]
        _extract(cmd + ["-c:s", "copy", "-f", "matroska", dst], timeout, duration, on_copy)
        with open(dst, "rb") as f:
            tracks = read_mks(f.read())
    nums = sorted(tracks)                      # output tracks in -map order: 1, 2, ...
    bms = {p: (to_bitmaps(tracks[nums[k]]) if k < len(nums) and tracks.get(nums[k]) else [])
           for k, p in enumerate(positions)}
    if on_count:
        on_count(sum(len(b) for b in bms.values()))
    if progress:
        progress(0.0)                          # the OCR has started (the time-left clock's second step)
    for k, p in enumerate(positions):
        step = (lambda f, k=k: progress((k + f) / len(positions))) if progress else None
        out[p] = ocr_track(None, lang, step, bitmaps=bms[p]) if bms[p] else ""
    return out


def read_idx(path, lang="eng", want=None, progress=None, timeout=300):
    """ASS text of a sidecar .idx/.sub pair, by OCR. An .idx can hold several
    languages: the one tagged want (ISO 639-1 or -2), else the first."""
    with pgs.work_dir("vobsub-") as work:   # on disk, not /tmp (pgs.work_root)
        dst = os.path.join(work, "subs.mks")
        _extract(["nice", "-n", "10", "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                  "-i", path, "-map", "0:s", "-c:s", "copy", "-f", "matroska", dst], timeout)
        with open(dst, "rb") as f:
            tracks = read_mks(f.read())
    if not tracks:
        return ""
    pick = None
    if want:
        import ingest as I
        pick = next((t for _, t in sorted(tracks.items()) if I.lang_norm(t.lang) == I.lang_norm(want)), None)
    pick = pick or tracks[sorted(tracks)[0]]
    return ocr_track(pick, lang, progress)


__all__ = ["CODECS", "VobSubError", "read_mks", "parse_header", "parse_spu", "rle_decode", "ink_values",
           "to_bitmaps", "prepare", "ocr_track", "read_tracks", "read_idx"]
