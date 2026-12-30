"""attribution.py - the label drawn on a clip saying where it's from.

    text = label_text(item, start, parts)                     # one line, for the share title
    path, margin, lines = render(item, start, opts, out_w, out_h, dest_png)

A rounded, semi-transparent box with white text, drawn here as a PNG with
Pillow (ffmpeg's drawtext can't round corners or measure text for trimming)
and laid over the video by ffmpeg's overlay filter (clipper.build_cmd), so
the export and Render exact frames draw exactly the same thing.

opts: {"corner": "tl" | "tr", "parts": [...], "fade": 0 | 3 | 4 | 5 | 10}
parts, in drawing order: "title", "year", "code" (S2 E6), "eptitle",
"time" (the clip's start, whole seconds).

Exports use fixed(item): top left; title, year (movies only), episode
code, timestamp; shown 4 s, then a 0.5 s fade; a clip under 6 s keeps it
throughout (label_chain).

Up to two lines: everything on one line when it fits; otherwise the title
(and year) on the first line and the rest on the second. Each line is
shortened on its own with "…": the episode title first, then the title;
the episode code and timestamp are never cut.
"""
import re

from PIL import Image, ImageDraw, ImageFilter, ImageFont

FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
# Scripts FONT has no letters for: (pattern, font file).
CJK_FONT = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"
THAI_FONT = "/usr/share/fonts/opentype/tlwg/Loma-Bold.otf"
_SCRIPTS = re.compile("(?P<cjk>[\u1100-\u11ff\u2e80-\u9fff\ua960-\ua97f\uac00-\ud7ff\uf900-\ufaff"
                      "\ufe30-\ufe4f\uff00-\uffef\U00020000-\U0003ffff]+)|(?P<thai>[\u0e00-\u0e7f]+)")
SEP = " · "
PARTS = ("title", "year", "code", "eptitle", "time")
CORNERS = ("tl", "tr")
FADES = (0, 3, 4, 5, 10)
FIXED_FADE = 4    # seconds shown before the fade (fixed())
FADE_MIN_LEN = 6  # a clip shorter than this keeps the label throughout

SIZE = 0.032      # font size, share of the output height (35 px at 1080p, 23 at 720p)
MIN_PX = 14       # but never smaller than this (readable at low resolutions)
MARGIN = 0.03     # gap to the top and the side, share of the output height
MAX_W = 0.7       # a line never gets wider than this share of the output width
LINE_GAP = 0.18   # extra space between the two lines, share of the font size
BOX_ALPHA = 102   # 40% black
FADE_S = 0.5      # length of the fade-out


def check(opts):
    """Validated options, or ValueError (the API turns it into a 400)."""
    if opts is None:
        return None
    corner = opts.get("corner", "tl")
    parts = [p for p in PARTS if p in (opts.get("parts") or [])]
    fade = int(opts.get("fade") or 0)
    if corner not in CORNERS:
        raise ValueError(f"corner must be one of {', '.join(CORNERS)}")
    if fade not in FADES:
        raise ValueError(f"fade must be one of {', '.join(map(str, FADES))}")
    unknown = set(opts.get("parts") or []) - set(PARTS)
    if unknown:
        raise ValueError(f"unknown attribution part: {', '.join(sorted(unknown))}")
    return {"corner": corner, "parts": parts, "fade": fade} if parts else None


def fixed(item, fade=FIXED_FADE):
    """The one attribution every export draws."""
    parts = ["title", "code", "time"] if item.kind == "episode" else ["title", "year", "time"]
    return {"corner": "tl", "parts": parts, "fade": fade}


def _whole_time(secs):
    secs = int(secs)
    h, m, s = secs // 3600, secs % 3600 // 60, secs % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def episode_code(item):
    """'S2 E6': no padding (that's for sorting filenames), and a space so the
    two numbers read apart."""
    try:
        return f"S{int(item.md['parent_media_index'])} E{int(item.md['media_index'])}"
    except (KeyError, TypeError, ValueError):
        m = re.fullmatch(r"S0*(\d+)E0*(\d+)", item.ep or "")
        return f"S{m.group(1)} E{m.group(2)}" if m else item.ep


def segments(item, start, parts):
    """([[text, trimmable], ...] for the first line, [...] for the rest), in
    drawing order. The first holds the title (and year); everything else
    goes after it, or on the second line when one line doesn't fit."""
    head, rest = [], []
    year = str(item.year or "")
    title = item.show or ""
    if "title" in parts:
        # "Low Tide Harbor (2005)" already carries its year.
        if "year" in parts and year.isdigit() and not re.search(r"\(\d{4}\)\s*$", title):
            title = f"{title} ({year})"
        head.append([title, True])
    elif "year" in parts and year.isdigit():
        head.append([year, False])
    if item.kind == "episode":
        if "code" in parts and item.ep:
            rest.append([episode_code(item), False])
        if "eptitle" in parts and item.md.get("title"):
            rest.append([item.md["title"], True])
    if "time" in parts:
        rest.append([_whole_time(start), False])
    return head, rest


def _join(segs):
    return SEP.join(t for t, _ in segs if t)


def _fit(segs, width, max_px):
    """Shorten the trimmable parts (last first: the episode title, then the
    title) until the line fits; a part is never shortened below 6 characters."""
    segs = [list(x) for x in segs]
    for i in [k for k in range(len(segs) - 1, -1, -1) if segs[k][1]]:
        full = segs[i][0]
        n = len(full)
        while width(_join(segs)) > max_px and n > 6:
            n -= 1
            segs[i][0] = full[:n].rstrip(" ,.:;-–") + "…"
    return _join(segs)


def label_text(item, start, parts):
    """The whole label on one line, nothing shortened (the share sheet title)."""
    head, rest = segments(item, start, parts)
    return _join(head + rest)


def label_lines(item, start, parts, width, max_px):
    """One line if everything fits whole; otherwise title / the rest, each
    shortened on its own."""
    head, rest = segments(item, start, parts)
    one = _join(head + rest)
    if width(one) <= max_px or not head or not rest:
        return [_fit(head + rest, width, max_px)]
    return [_fit(head, width, max_px), _fit(rest, width, max_px)]


def _font(px, path=FONT):
    try:
        return ImageFont.truetype(path, px)
    except OSError:
        return ImageFont.load_default(px)


class _Fonts:
    """The label's font, with another one for the letters it lacks (Chinese,
    Japanese, Korean, Thai). Every run sits on the main font's baseline."""

    def __init__(self, px):
        self.px, self.main, self._other = px, _font(px), {}
        self.ascent, self.descent = self.main.getmetrics()

    def _for(self, script):
        if script not in self._other:
            self._other[script] = _font(self.px, CJK_FONT if script == "cjk" else THAI_FONT)
        return self._other[script]

    def runs(self, text):
        """[(text, font)] in order."""
        out, at = [], 0
        for m in _SCRIPTS.finditer(text):
            if m.start() > at:
                out.append((text[at:m.start()], self.main))
            out.append((m.group(), self._for(m.lastgroup)))
            at = m.end()
        if at < len(text) or not out:
            out.append((text[at:], self.main))
        return out

    def width(self, text):
        return sum(f.getlength(t) for t, f in self.runs(text))

    def draw(self, d, xy, text, fill):
        x, y = xy
        for t, f in self.runs(text):
            d.text((x, y + self.ascent), t, font=f, fill=fill, anchor="ls")
            x += f.getlength(t)


def layout(out_h):
    """Font size and margin in px for a picture this many pixels tall."""
    return max(MIN_PX, round(out_h * SIZE)), max(6, round(out_h * MARGIN))


def render(item, start, opts, out_w, out_h, dest):
    """Write the label PNG for a picture out_w x out_h. Returns (path,
    margin px, label lines). Its place is set in ffmpeg (overlay's W and w),
    so a picture a pixel or two off from out_w still gets the right gap.
    Top right: the lines are right-aligned, so they hug the corner."""
    fs, margin = layout(out_h)
    font = _Fonts(fs)
    padx, pady, radius = round(fs * .55), round(fs * .32), round(fs * .45)
    max_px = int(out_w * MAX_W) - 2 * padx
    lines = label_lines(item, start, opts["parts"], font.width, max_px)
    lh, gap = font.ascent + font.descent, round(fs * LINE_GAP)
    widths = [font.width(t) for t in lines]
    w = int(max(widths) + .999) + 2 * padx
    h = len(lines) * lh + (len(lines) - 1) * gap + 2 * pady
    right = opts["corner"] == "tr"
    pos = [((w - padx - lw) if right else padx, pady + i * (lh + gap)) for i, lw in enumerate(widths)]

    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(img).rounded_rectangle([0, 0, w - 1, h - 1], radius=radius, fill=(0, 0, 0, BOX_ALPHA))
    # A faint soft shadow under the text, for frames bright enough to show
    # through the box (snow, white walls).
    shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    for (x, y), t in zip(pos, lines):
        font.draw(sd, (x, y + max(1, fs // 18)), t, (0, 0, 0, 150))
    img = Image.alpha_composite(img, shadow.filter(ImageFilter.GaussianBlur(max(1, fs / 14))))
    d = ImageDraw.Draw(img)
    for (x, y), t in zip(pos, lines):
        font.draw(d, (x, y), t, (255, 255, 255, 255))
    img.save(dest)
    return dest, margin, lines


def overlay_xy(opts, margin):
    """overlay= position: top left or top right, the same gap from both edges."""
    x = str(margin) if opts["corner"] == "tl" else f"W-w-{margin}"
    return f"x={x}:y={margin}"


def label_chain(opts, clip_len, shift=0.0):
    """Filters for the looped label input: the fade-out (unless it shows the
    whole clip, or the clip ends first), then a time shift to match the video
    branch (the image-subtitle pre-roll)."""
    f = ["format=rgba"]
    if opts["fade"] and opts["fade"] < clip_len and clip_len >= FADE_MIN_LEN:
        f.append(f"fade=t=out:st={opts['fade']}:d={FADE_S}:alpha=1")
    if shift:
        f.append(f"setpts=PTS+{shift:g}/TB")
    return ",".join(f)
