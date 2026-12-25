"""Dev-only: build the app icon set.

    python3 tools/make_icons.py

A film strip: two sprocket holes of grey film each side, four of orange in
the middle (the clip), with a Start and an End stick reaching 24 px past
the film at top and bottom (512 px canvas). Writes the editable SVGs to
assets/icon/ and the PNGs the app serves to static/, plus the light and
one-colour sets in assets/icon/png/ for later (assets/icon/README.md).
Rendered with Playwright's Chromium, so the PNGs match the SVGs exactly.
"""
import os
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
