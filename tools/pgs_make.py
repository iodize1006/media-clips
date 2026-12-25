"""tools/pgs_make.py - synthetic PGS (.sup) tracks for testing the OCR.

    python3 tools/pgs_make.py lines.srt out.sup [--height 1080] [--font PATH] [--italic-font PATH]
    python3 tools/pgs_make.py --mkv lines.srt out.mkv      # also mux into a black-video MKV with the .srt

Renders each SRT cue the way Blu-ray subtitles look (white fill, black
outline, anti-aliased, bottom centre; <i> lines in an italic face;
{\\an8} lines at the top) and writes a valid PGS stream. Used by
tests/test_pgs.py. Synthetic text is cleaner than a real disc (one font,
perfect edges), so accuracy measured on it is an upper bound: check real
files before deciding.
"""
import argparse
import os
import re
import struct
import subprocess
import sys
import tempfile

from PIL import Image, ImageDraw, ImageFont

FONTS = ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
         "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
         "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"]
ITALIC_FONTS = ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf",
                "/usr/share/fonts/truetype/freefont/FreeSansOblique.ttf",
                "/usr/share/fonts/truetype/liberation/LiberationSans-Italic.ttf"]


def _first(paths):
    for p in paths:
        if os.path.exists(p):
            return p
    raise SystemExit("no usable font found; pass --font")


# ---------- SRT in ----------

_TIME = re.compile(r"(\d+):(\d\d):(\d\d)[,.](\d{3})")


def parse_srt(text):
    """[(start_ms, end_ms, text)] with SRT tags kept (<i>, {\\an8})."""
    out = []
    for block in re.split(r"\n\s*\n", text.replace("\r", "").strip()):
        rows = block.split("\n")
        k = next((i for i, r in enumerate(rows) if "-->" in r), None)
        if k is None:
            continue
        a, _, b = rows[k].partition("-->")
        ma, mb = _TIME.search(a), _TIME.search(b)
        if not ma or not mb:
            continue
        ms = lambda m: ((int(m[1]) * 60 + int(m[2])) * 60 + int(m[3])) * 1000 + int(m[4])
        out.append((ms(ma), ms(mb), "\n".join(rows[k + 1:])))
    return out


# ---------- rendering ----------

def render(text, width, height, font, italic_font, size):
    """(x, y, RGBA image) for one cue."""
    top = "{\\an8}" in text
    text = text.replace("{\\an8}", "")
    italic = "<i>" in text
    text = re.sub(r"</?[a-z]+>", "", text)
    face = ImageFont.truetype(italic_font if italic else font, size)
    stroke = max(2, size // 16)
    rows = [r for r in text.split("\n") if r.strip()] or [" "]
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    boxes = [probe.textbbox((0, 0), r, font=face, stroke_width=stroke) for r in rows]
    lh = round(size * 1.25)
    w = max(b[2] - b[0] for b in boxes) + 8
    h = lh * len(rows) + 8
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for i, (r, b) in enumerate(zip(rows, boxes)):
        x = (w - (b[2] - b[0])) // 2 - b[0]
        d.text((x, 4 + i * lh), r, font=face, fill=(235, 235, 235, 255),
               stroke_width=stroke, stroke_fill=(16, 16, 16, 255))
    x = (width - w) // 2
    y = round(height * 0.06) if top else height - h - round(height * 0.06)
    return x, y, img


# ---------- PGS out ----------

def _ycc(r, g, b):
    """Limited-range BT.709 YCrCb."""
    y = 16 + (0.2126 * r + 0.7152 * g + 0.0722 * b) * 219 / 255
    cb = 128 + (-0.1146 * r - 0.3854 * g + 0.5 * b) * 224 / 255
    cr = 128 + (0.5 * r - 0.4542 * g - 0.0458 * b) * 224 / 255
    return round(y), round(cr), round(cb)


def quantize(img):
    """(palette [(Y, Cr, Cb, A)] with entry 0 transparent, index bytes)."""
    q = img.convert("RGBA")
    px = q.load()
    pal, lut, idx = [(16, 128, 128, 0)], {}, bytearray()
    for y in range(q.height):
        for x in range(q.width):
            r, g, b, a = px[x, y]
            if a < 8:
                idx.append(0)
                continue
            key = (r >> 4, g >> 4, b >> 4, a >> 4)    # 16 levels each, enough for a grey outline AA
            if key not in lut:
                if len(pal) >= 255:
                    key = min(lut, key=lambda k: sum((p - q2) ** 2 for p, q2 in zip(k, (r >> 4, g >> 4, b >> 4, a >> 4))))
                else:
                    rr, gg, bb = (key[0] << 4) + 8, (key[1] << 4) + 8, (key[2] << 4) + 8
                    lut[key] = len(pal)
                    pal.append((*_ycc(rr, gg, bb), min(255, (key[3] << 4) + 15)))
            idx.append(lut[key])
    return pal, bytes(idx)


def rle_encode(idx, w, h):
    out = bytearray()
    for y in range(h):
        row = idx[y * w:(y + 1) * w]
        x = 0
        while x < w:
            c, run = row[x], 1
            while x + run < w and row[x + run] == c and run < 16383:
                run += 1
            if c == 0:
                out += bytes([0, run]) if run < 64 else bytes([0, 0x40 | (run >> 8), run & 0xFF])
            elif run < 3:
                out += bytes([c]) * run
            elif run < 64:
                out += bytes([0, 0x80 | run, c])
            else:
                out += bytes([0, 0xC0 | (run >> 8), run & 0xFF, c])
            x += run
        out += b"\x00\x00"
    return bytes(out)


def _seg(pts_ms, typ, payload):
    return b"PG" + struct.pack(">IIBH", pts_ms * 90, 0, typ, len(payload)) + payload


def display_set(pts_ms, comp, width, height, obj=None):
    """One display set: an object shown at (x, y), or a clear when obj is None."""
    out = b""
    if obj is None:
        out += _seg(pts_ms, 0x16, struct.pack(">HHBHBBBB", width, height, 0x10, comp, 0x00, 0, 0, 0))
        out += _seg(pts_ms, 0x17, struct.pack(">BBHHHH", 1, 0, 0, 0, 1, 1))
        return out + _seg(pts_ms, 0x80, b"")
    x, y, img = obj
    pal, idx = quantize(img)
    w, h = img.size
    out += _seg(pts_ms, 0x16, struct.pack(">HHBHBBBB", width, height, 0x10, comp, 0x80, 0, 0, 1)
                + struct.pack(">HBBHH", 0, 0, 0, x, y))
    out += _seg(pts_ms, 0x17, struct.pack(">BBHHHH", 1, 0, x, y, w, h))
    out += _seg(pts_ms, 0x14, bytes([0, 0]) + b"".join(bytes([i, *p]) for i, p in enumerate(pal)))
    data = rle_encode(idx, w, h)
    body = struct.pack(">HH", w, h) + data
    first_max = 65535 - 7
    chunks = [body[:first_max]] + [body[i:i + 65535 - 4] for i in range(first_max, len(body), 65535 - 4)]
    for k, ch in enumerate(chunks):
        seq = (0x80 if k == 0 else 0) | (0x40 if k == len(chunks) - 1 else 0)
        if k == 0:
            n = len(body)
            payload = struct.pack(">HBB", 0, 0, seq) + bytes([(n >> 16) & 0xFF, (n >> 8) & 0xFF, n & 0xFF]) + ch
        else:
            payload = struct.pack(">HBB", 0, 0, seq) + ch
        out += _seg(pts_ms, 0x15, payload)
    return out + _seg(pts_ms, 0x80, b"")


def make_sup(cues, height=1080, font=None, italic_font=None):
    width = {480: 720, 576: 720, 720: 1280, 1080: 1920, 2160: 3840}.get(height, height * 16 // 9)
    font, italic_font = font or _first(FONTS), italic_font or _first(ITALIC_FONTS)
    size = round(height * 0.048)
    out = b""
    for n, (a, b, text) in enumerate(cues):
        out += display_set(a, 2 * n, width, height, render(text, width, height, font, italic_font, size))
        out += display_set(b, 2 * n + 1, width, height, None)
    return out


def make_mkv(srt_path, sup_bytes, dst, height=1080, duration_s=None):
    """A black-video MKV carrying the PGS track (s:0) and the .srt (s:1)."""
    cues = parse_srt(open(srt_path, encoding="utf-8").read())
    dur = duration_s or (cues[-1][1] / 1000 + 2 if cues else 10)
    width = {480: 720, 576: 720, 720: 1280, 1080: 1920, 2160: 3840}.get(height, height * 16 // 9)
    with tempfile.TemporaryDirectory() as work:
        sup = os.path.join(work, "t.sup")
        with open(sup, "wb") as f:
            f.write(sup_bytes)
        subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", f"color=c=black:s={width}x{height}:r=2:d={dur}",
                        "-i", sup, "-i", srt_path, "-map", "0:v", "-map", "1:s", "-map", "2:s",
                        "-c:v", "libx264", "-preset", "ultrafast", "-tune", "stillimage",
                        "-c:s:0", "copy", "-c:s:1", "srt", "-copyts",   # keep the cue times (ffmpeg rebases a .sup input to 0)
                        "-metadata:s:s:0", "language=eng", "-metadata:s:s:1", "language=eng", dst],
                       check=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("srt")
    ap.add_argument("out")
    ap.add_argument("--height", type=int, default=1080)
    ap.add_argument("--font")
    ap.add_argument("--italic-font")
    ap.add_argument("--mkv", action="store_true", help="write an MKV (PGS s:0 + the SRT s:1) instead of a .sup")
    a = ap.parse_args(argv)
    cues = parse_srt(open(a.srt, encoding="utf-8").read())
    data = make_sup(cues, a.height, a.font, a.italic_font)
    if a.mkv:
        make_mkv(a.srt, data, a.out, a.height)
    else:
        with open(a.out, "wb") as f:
            f.write(data)
    print(f"{len(cues)} cues -> {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
