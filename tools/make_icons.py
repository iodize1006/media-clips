"""Dev-only: build the app icon set.

    python3 tools/make_icons.py

A film strip: two sprocket holes of grey film each side, four of orange in
the middle (the clip), with a Start and an End stick reaching 24 px past
the film at top and bottom (512 px canvas). Writes the editable SVGs to
assets/icon/ and the PNGs the app serves to static/, plus the light and
one-colour sets in assets/icon/png/ for later (assets/icon/README.md).
The development and demo copies' icons (APP_VARIANT) go to static/variants/.
Rendered with Playwright's Chromium, so the PNGs match the SVGs exactly.
"""
import os
import random
import sys

from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "assets", "icon")
PNG = os.path.join(SRC, "png")
STATIC = os.path.join(ROOT, "static")

# Colours: the app's own (app.css :root and its dark scheme).
THEMES = {
    "dark":  {"bg": "#121417", "film": "#3d424b", "hole": "#121417", "clip": "#e5a00d", "stick": "#e5a00d"},
    # Light: the app's light page colour; the film a mid grey so it holds on
    # white; the holes are the tile showing through.
    "light": {"bg": "#f6f6f4", "film": "#b9bbb4", "hole": "#f6f6f4", "clip": "#e5a00d", "stick": "#c98a00"},
}

# Geometry (512 px canvas): 46 px sprocket pitch, 26 px holes, film 172 tall.
P, HOLE, H, GREY, CLIP = 46, 26, 172, 2, 4
STICK_W, STICK_OUT = 11, 24


def art(c, mono=False):
    """The strip, centred on 256,256. mono: one colour (white) with the grey
    film at partial alpha, for themed / tinted icons; holes are cut out."""
    gw, cw = GREY * P, CLIP * P
    W = 2 * gw + cw
    x0, y0 = 256 - W / 2, 256 - H / 2
    rx, pad = P * .25, (P - HOLE) / 2
    film = "#fff" if mono else c["film"]
    clip = "#fff" if mono else c["clip"]
    stick = "#fff" if mono else c["stick"]
    fo = ' fill-opacity=".45"' if mono else ""
    holes = []
    for i in range(2 * GREY + CLIP):
        x = x0 + i * P + pad
        for y in (y0 + H * .1, y0 + H * .9 - HOLE):
            holes.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{HOLE}" height="{HOLE}" rx="{HOLE * .22:.1f}"/>')
    hole_els = "".join(holes)
    if mono:
        # Holes cut through (a mask), so the shape is one alpha silhouette.
        defs = (f'<defs><mask id="h"><rect width="512" height="512" fill="#fff"/><g fill="#000">{hole_els}</g></mask></defs>')
        body = (f'<g mask="url(#h)"><rect x="{x0}" y="{y0}" width="{W}" height="{H}" rx="{rx}" fill="{film}"{fo}/>'
                f'<rect x="{x0 + gw}" y="{y0}" width="{cw}" height="{H}" fill="{clip}"/></g>')
    else:
        defs = ""
        body = (f'<rect x="{x0}" y="{y0}" width="{W}" height="{H}" rx="{rx}" fill="{film}"/>'
                f'<rect x="{x0 + gw}" y="{y0}" width="{cw}" height="{H}" fill="{clip}"/>'
                f'<g fill="{c["hole"]}">{hole_els}</g>')
    for xs in (x0 + gw, x0 + gw + cw):
        body += (f'<rect x="{xs - STICK_W / 2}" y="{y0 - STICK_OUT}" width="{STICK_W}" height="{H + 2 * STICK_OUT}" '
                 f'rx="{STICK_W * .3:.1f}" fill="{stick}"/>')
    return defs, body


def svg(c, kind):
    """kind: 'any' (rounded tile, for browsers and the manifest), 'full' (a
    square full-bleed tile: iOS and app stores round it themselves),
    'maskable' (full-bleed, the art shrunk into Android's 80 % safe circle),
    'mono' (white silhouette on transparent)."""
    if kind == "mono":
        defs, body = art(c, mono=True)
        return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">{defs}<g transform="translate(256 256) scale(.86) translate(-256 -256)">{body}</g></svg>'
    defs, body = art(c)
    bg = (f'<rect width="512" height="512" rx="96" fill="{c["bg"]}"/>' if kind == "any"
          else f'<rect width="512" height="512" fill="{c["bg"]}"/>')
    if kind == "maskable":
        body = f'<g transform="translate(256 256) scale(.86) translate(-256 -256)">{body}</g>'
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">{defs}{bg}{body}</svg>'


# ----- a second copy's icons (APP_VARIANT) -----
def _tile(kind, bg, over=""):
    """The background, and what's drawn on it cut to its shape."""
    rx = ' rx="96"' if kind == "any" else ""
    clip = f'<defs><clipPath id="t"><rect width="512" height="512"{rx}/></clipPath></defs>' if over else ""
    return clip + f'<rect width="512" height="512"{rx} fill="{bg}"/>' + (f'<g clip-path="url(#t)">{over}</g>' if over else "")


def _small(body):
    return f'<g transform="translate(256 256) scale(.86) translate(-256 -256)">{body}</g>'


def dev_svg(kind):
    """The strip as a chalk sketch on dark graph paper. The wobble is random
    from a fixed seed, so every run draws the same lines."""
    rnd = random.Random(7)
    c = THEMES["dark"]
    x0, y0, w = 256 - 4 * P, 256 - H / 2, 8 * P

    def wob(x1, y1, x2, y2, a=3):
        """A straight stroke as a hand draws it."""
        n = 5
        p = [(x1 + (x2 - x1) * i / n + rnd.uniform(-a, a), y1 + (y2 - y1) * i / n + rnd.uniform(-a, a)) for i in range(n + 1)]
        d = f"M{p[0][0]:.1f} {p[0][1]:.1f}"
        for (ax, ay), (bx, by) in zip(p, p[1:]):
            d += f" Q{ax:.1f} {ay:.1f} {(ax + bx) / 2:.1f} {(ay + by) / 2:.1f}"
        return d + f" L{p[-1][0]:.1f} {p[-1][1]:.1f}"

    def box(x, y, bw, bh, over, a):
        """Four strokes that run a little past the corners."""
        return (wob(x - over, y, x + bw + over, y, a) + wob(x + bw, y - over, x + bw, y + bh + over, a)
                + wob(x + bw + over, y + bh, x - over, y + bh, a) + wob(x, y + bh + over, x, y - over, a))

    grid = "".join(f'<path d="M{i} 0V512M0 {i}H512" stroke="#33424f" stroke-width="{4.5 if i % 128 == 0 else 2.5}" fill="none"/>'
                   for i in range(0, 513, 32))
    left, right = x0 + GREY * P, x0 + (GREY + CLIP) * P
    body = (f'<defs><clipPath id="c"><rect x="{left + 2}" y="{y0 + 2}" width="{CLIP * P - 4}" height="{H - 4}"/></clipPath></defs>'
            f'<g clip-path="url(#c)" stroke="{c["clip"]}" stroke-width="13" fill="none" stroke-linecap="round">'
            + "".join(f'<path d="{wob(x, y0 + H + 3, x + 120, y0 - 5)}"/>' for x in range(50, 350, 19)) + "</g>"
            f'<g stroke="#e8ebee" stroke-width="8" fill="none" stroke-linecap="round"><path d="{box(x0, y0, w, H, 8, 3)}{box(x0, y0, w, H, 8, 3)}"/>'
            + "".join(f'<path stroke-width="6.4" d="{box(x0 + i * P + 12, y, 22, 24, 1, 1.5)}"/>'
                      for i in range(2 * GREY + CLIP) for y in (y0 + 18, y0 + H - 43)) + "</g>")
    for x in (left, right):
        body += (f'<path d="{wob(x, y0 - 34, x, y0 + H + 34, 2)}{wob(x + 3, y0 - 30, x + 2, y0 + H + 30, 2)}" '
                 'stroke="#fff" stroke-width="12" fill="none" stroke-linecap="round"/>')
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">{_tile(kind, c["bg"], grid)}{_small(body)}</svg>'


def demo_svg(kind):
    """The normal icon with DEMO across the clip."""
    c = THEMES["dark"]
    _, body = art(c)
    lw, lh, gap, sw = 32, 52, 11, 12                      # a letter's box, the gap, the stroke
    x, y = 256 - (4 * lw + 3 * gap) / 2, 256 - lh / 2
    h = sw / 2
    a, b, t, m, u = h, lw - h, h, lh / 2, lh - h          # stroke centres: left, right, top, middle, bottom
    letters = (f"M{a} {t}H{b - 9}Q{b} {t} {b} {t + 11}V{u - 11}Q{b} {u} {b - 9} {u}H{a}Z",
               f"M{b + h} {t}H{a}V{u}H{b + h}M{a} {m}H{b + 2}",
               f"M{a} {lh}V{t + 2}L{lw / 2} {m + 6}L{b} {t + 2}V{lh}",
               f"M{a + 9} {t}H{b - 9}Q{b} {t} {b} {t + 11}V{u - 11}Q{b} {u} {b - 9} {u}H{a + 9}Q{a} {u} {a} {u - 11}V{t + 11}Q{a} {t} {a + 9} {t}Z")
    body += (f'<rect x="{256 - 2 * P + STICK_W / 2}" y="{256 - 39}" width="{CLIP * P - STICK_W}" height="78" fill="{c["bg"]}"/>'
             f'<g fill="none" stroke="{c["clip"]}" stroke-width="{sw}" stroke-linejoin="round">'
             + "".join(f'<path transform="translate({x + i * (lw + gap)} {y})" d="{d}"/>' for i, d in enumerate(letters)) + "</g>")
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">{_tile(kind, c["bg"])}'
            f'{_small(body) if kind == "maskable" else body}</svg>')


def main():
    os.makedirs(PNG, exist_ok=True)
    jobs = []   # (svg text, out path, size)
    for theme, c in THEMES.items():
        for kind in ("any", "full", "maskable"):
            s = svg(c, kind)
            open(os.path.join(SRC, f"icon-{theme}-{kind}.svg"), "w").write(s)
            for size in (180, 192, 512, 1024):
                jobs.append((s, os.path.join(PNG, f"icon-{theme}-{kind}-{size}.png"), size))
    mono = svg(THEMES["dark"], "mono")
    open(os.path.join(SRC, "icon-mono.svg"), "w").write(mono)
    for size in (192, 512, 1024):
        jobs.append((mono, os.path.join(PNG, f"icon-mono-{size}.png"), size))
    # What the app serves (dark): browsers and the manifest, Android's
    # mask, iOS's home screen (a square tile; iOS rounds it), and the mono shape.
    d = THEMES["dark"]
    jobs += [(svg(d, "any"), os.path.join(STATIC, "icon-192.png"), 192),
             (svg(d, "any"), os.path.join(STATIC, "icon-512.png"), 512),
             (svg(d, "maskable"), os.path.join(STATIC, "icon-maskable-512.png"), 512),
             (svg(d, "full"), os.path.join(STATIC, "apple-touch-icon.png"), 180),
             (mono, os.path.join(STATIC, "icon-mono-512.png"), 512)]
    for name, make in (("dev", dev_svg), ("demo", demo_svg)):
        out = os.path.join(STATIC, "variants", name)
        os.makedirs(out, exist_ok=True)
        for kind, files in (("any", (("icon-192.png", 192), ("icon-512.png", 512))), ("maskable", (("icon-maskable-512.png", 512),)),
                            ("full", (("apple-touch-icon.png", 180),))):
            s = make(kind)
            open(os.path.join(SRC, f"icon-{name}-{kind}.svg"), "w").write(s)
            jobs += [(s, os.path.join(out, f), size) for f, size in files]
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page()
        for s, out, size in jobs:
            pg.set_viewport_size({"width": size, "height": size})
            pg.set_content(f'<html><body style="margin:0;background:transparent">'
                           f'{s.replace("<svg ", f"<svg width=\"{size}\" height=\"{size}\" ", 1)}</body></html>')
            pg.screenshot(path=out, omit_background=True)
        b.close()
    print(f"{len(jobs)} PNGs written", file=sys.stderr)


if __name__ == "__main__":
    main()
