"""tools/vobsub_make.py - synthetic DVD subtitles (VobSub .idx/.sub) for testing the OCR.

    python3 tools/vobsub_make.py lines.srt out.idx [--style white|yellow|inverted|badpalette] [--swap] [--pal]
    python3 tools/vobsub_make.py --mkv lines.srt out.mkv     # also mux into a black-video MKV with the .srt

Renders each SRT cue as a DVD would (720x480, or 720x576 with --pal; 2 bits
a pixel: background, text, outline, anti-alias; bottom centre, {\\an8}
lines at the top) and writes an .idx/.sub pair (MPEG-PS, private stream 1).
--style picks the palette (white text in black; yellow text; dark text in
a light outline; or a palette that lies: all one grey). --swap stores the
text and outline under different 2-bit values than usual. Used by
tests/test_vobsub.py. Synthetic text is cleaner than a disc:
accuracy measured on it is an upper bound.
"""
import argparse
import os
import subprocess
import sys
import tempfile


sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pgs_make as P  # noqa: E402

# 16-colour palettes; values 1-3 point at entries 1-3 (fill, outline, anti-alias).
STYLES = {
    "white": [(0, 0, 0), (235, 235, 235), (16, 16, 16), (128, 128, 128)],
    "yellow": [(0, 0, 0), (235, 220, 40), (16, 16, 16), (120, 110, 30)],
    "inverted": [(0, 0, 0), (20, 20, 20), (235, 235, 235), (128, 128, 128)],
    "badpalette": [(128, 128, 128)] * 4,
}


def quantize(img, swap=False):
    """2-bit values: 0 clear, fill, outline, anti-alias (fill/outline swapped with swap)."""
    fill, outline, aa = (2, 1, 3) if swap else (1, 2, 3)
    rgba = img.convert("RGBA")
    a = rgba.getchannel("A").tobytes()
    lum = rgba.convert("L").tobytes()
    out = bytearray(len(a))
    for i, (al, lu) in enumerate(zip(a, lum)):
        if al < 64:
            continue
        out[i] = fill if lu >= 170 else outline if lu <= 80 else aa
    return bytes(out)


def _codes(c, n):
    """Nibbles for a run of n (1..255) of value c."""
    v = (n << 2) | c
    if n < 4:
        return [v]
    if n < 16:
        return [v >> 4, v & 0xF]
    if n < 64:
        return [v >> 8, (v >> 4) & 0xF, v & 0xF]
    return [v >> 12, (v >> 8) & 0xF, (v >> 4) & 0xF, v & 0xF]


def rle_field(vals, w, h, field):
    nib = []
    for y in range(field, h, 2):
        row = vals[y * w:(y + 1) * w]
        x = 0
        while x < w:
            c = row[x]
            n = 1
            while x + n < w and row[x + n] == c:
                n += 1
            if x + n == w and n > 3:
                nib += [0, 0, 0, c]              # to the end of the line
            else:
                left = n
                while left:
                    k = min(left, 255)
                    nib += _codes(c, k)
                    left -= k
            x += n
        if len(nib) % 2:
            nib.append(0)
    return bytes((nib[i] << 4) | nib[i + 1] for i in range(0, len(nib), 2))


def make_spu(vals, x, y, w, h, dur_ms, alpha=(0, 15, 15, 15)):
    top, bottom = rle_field(vals, w, h, 0), rle_field(vals, w, h, 1)
    o_top = 4
    o_bot = o_top + len(top)
    c1 = o_bot + len(bottom)
    x2, y2 = x + w - 1, y + h - 1
    seq1 = bytes([0x03, 0x32, 0x10,                 # values 3,2,1,0 -> palette 3,2,1,0
                  0x04, (alpha[3] << 4) | alpha[2], (alpha[1] << 4) | alpha[0],
                  0x05, x >> 4, ((x & 0xF) << 4) | (x2 >> 8), x2 & 0xFF,
                  y >> 4, ((y & 0xF) << 4) | (y2 >> 8), y2 & 0xFF,
                  0x06, o_top >> 8, o_top & 0xFF, o_bot >> 8, o_bot & 0xFF,
                  0x01, 0xFF])
    c2 = c1 + 4 + len(seq1)
    delay = dur_ms * 90 // 1024
    ctrl = (b"\x00\x00" + c2.to_bytes(2, "big") + seq1
            + delay.to_bytes(2, "big") + c2.to_bytes(2, "big") + b"\x02\xff")
    body = top + bottom + ctrl
    size = 4 + len(body)
    return size.to_bytes(2, "big") + c1.to_bytes(2, "big") + body


def _ts(v, prefix):
    return bytes([(prefix << 4) | (((v >> 30) & 7) << 1) | 1, (v >> 22) & 0xFF, (((v >> 15) & 0x7F) << 1) | 1,
                  (v >> 7) & 0xFF, ((v & 0x7F) << 1) | 1])


def _pack(scr):
    b = bytes([0x44 | ((scr >> 27) & 0x38) | ((scr >> 28) & 3), (scr >> 20) & 0xFF,
               0x04 | ((scr >> 12) & 0xF8) | ((scr >> 13) & 3), (scr >> 5) & 0xFF, ((scr & 0x1F) << 3) | 4, 1,
               0x01, 0x89, 0xC3, 0xF8])
    return b"\x00\x00\x01\xba" + b


def ps_packets(spu, pts_ms, stream=0x20):
    pts = pts_ms * 90
    out, first = b"", True
    for i in range(0, len(spu), 2000):
        chunk = spu[i:i + 2000]
        hdr = (b"\x81\x80\x05" + _ts(pts, 2)) if first else b"\x81\x00\x00"
        pes = hdr + bytes([stream]) + chunk
        out += _pack(pts) + b"\x00\x00\x01\xbd" + len(pes).to_bytes(2, "big") + pes
        first = False
    return out


def wrap(row, limit=38):
    """Two lines, as DVDs break a long one (tags kept on both halves)."""
    if len(row) <= limit or " " not in row:
        return row
    mid = len(row) // 2
    cut = min((i for i, ch in enumerate(row) if ch == " "), key=lambda i: abs(i - mid))
    a, b = row[:cut], row[cut + 1:]
    if a.startswith("<i>") and b.endswith("</i>"):
        a, b = a + "</i>", "<i>" + b
    return a + "\n" + b


def make_idx_sub(cues, idx_path, style="white", swap=False, pal=False, font=None, lang="en"):
    width, height = (720, 576) if pal else (720, 480)
    font = font or P._first(P.FONTS)
    ital = P._first(P.ITALIC_FONTS)
    sub, lines = bytearray(), []
    for start, end, text in cues:
        text = "\n".join(wrap(r) for r in text.split("\n"))
        x, y, img = P.render(text, width, height, font, ital, round(height / 18))
        if x < 0:
            raise SystemExit(f"cue too wide for {width}px even wrapped: {text!r}")
        vals = quantize(img, swap)
        spu = make_spu(vals, x, y, img.width, img.height, end - start)
        h, rem = divmod(start, 3_600_000)
        m, rem = divmod(rem, 60_000)
        s, ms = divmod(rem, 1000)
        lines.append(f"timestamp: {h:02d}:{m:02d}:{s:02d}:{ms:03d}, filepos: {len(sub):09x}")
        sub += ps_packets(spu, start)
    colours = STYLES[style]
    if swap and style != "badpalette":
        colours = [colours[0], colours[2], colours[1], colours[3]]
    palette = (colours + [(0, 0, 0)] * 16)[:16]
    with open(idx_path, "w") as f:
        f.write("# VobSub index file, v7 (do not modify this line!)\n")
        f.write(f"size: {width}x{height}\norg: 0, 0\nscale: 100%, 100%\nalpha: 100%\nsmooth: OFF\n")
        f.write("palette: " + ", ".join(f"{r:02x}{g:02x}{b:02x}" for r, g, b in palette) + "\n")
        f.write(f"langidx: 0\nid: {lang}, index: 0\n" + "\n".join(lines) + "\n")
    with open(os.path.splitext(idx_path)[0] + ".sub", "wb") as f:
        f.write(sub)


def make_mkv(srt, idx_path, out, pal=False, seconds=None):
    """A black-video MKV with the VobSub track (s:0) and the source SRT (s:1)."""
    size = "720x576" if pal else "720x480"
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
           "-f", "lavfi", "-i", f"color=black:s={size}:r=10" + (f":d={seconds}" if seconds else ""),
           "-i", idx_path, "-i", srt, "-map", "0:v", "-map", "1:s", "-map", "2:s",
           "-c:v", "libx264", "-preset", "ultrafast", "-c:s:0", "copy", "-c:s:1", "srt",
           "-metadata:s:s:0", "language=eng", "-metadata:s:s:1", "language=eng"]
    if not seconds:
        cmd += ["-shortest"]
    subprocess.run(cmd + [out], check=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("srt")
    ap.add_argument("out")
    ap.add_argument("--style", choices=sorted(STYLES), default="white")
    ap.add_argument("--swap", action="store_true")
    ap.add_argument("--pal", action="store_true")
    ap.add_argument("--font")
    ap.add_argument("--mkv", action="store_true", help="write an MKV (VobSub s:0 + the SRT s:1)")
    a = ap.parse_args(argv)
    cues = P.parse_srt(open(a.srt, encoding="utf-8").read())
    if a.mkv:
        with tempfile.TemporaryDirectory() as work:
            idx = os.path.join(work, "t.idx")
            make_idx_sub(cues, idx, a.style, a.swap, a.pal, a.font)
            make_mkv(a.srt, idx, a.out, a.pal, seconds=cues[-1][1] / 1000 + 2 if cues else 5)
    else:
        make_idx_sub(cues, a.out, a.style, a.swap, a.pal, a.font)
    print(f"{len(cues)} cues -> {a.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
