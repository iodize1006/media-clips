"""Dev-only: nothing on any screen makes the page wider than a phone.

A long title can push a screen past the phone's edge (it scrolls sideways
and the phone can zoom out). This walks every screen with titles made very
long, at 360 px, and lists anything wider than the screen.

    python3 tools/mock_server.py &
    python3 tools/overflow_check.py [--width 360] [--shots DIR]
"""
import argparse
import json
import os
import sys

from playwright.sync_api import sync_playwright

sys.path.insert(0, os.path.dirname(__file__))
from done_screen_check import CLIP, job  # noqa: E402

URL = "http://127.0.0.1:8765"
LONG = {
    "Harbor Lights": "Harbor Lights and the Remarkably Long Title That Never Seems to End",
    "The Long Quiet": "The Long Quiet: An Extraordinarily Long Subtitle Nobody Would Shorten",
    "Signal Fire": "Notes From a Very Long Winter at the Edge of the Harbour, Part Two",
}
WIDE = """() => {
  const W = document.documentElement.clientWidth, out = [];
  for (const n of document.querySelectorAll('body *')) {
    const r = n.getBoundingClientRect();
    if (r.width && r.right > W + 1) {
      // only things that widen the page: no ancestor clips them
      let a = n.parentElement, clipped = false;
      while (a && a !== document.body) {
        const cs = getComputedStyle(a);
        if (/(hidden|clip|auto|scroll)/.test(cs.overflowX) && a.getBoundingClientRect().right <= W + 1) { clipped = true; break; }
        if (cs.position === 'fixed') break;
        a = a.parentElement;
      }
      if (!clipped) out.push(`${n.tagName.toLowerCase()}${n.id ? '#' + n.id : ''}${typeof n.className === 'string' && n.className ? '.' + n.className.trim().split(/\\s+/).join('.') : ''} → ${Math.round(r.right)}`);
    }
  }
  return {W, sw: document.documentElement.scrollWidth, out: out.slice(0, 8)};
}"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--width", type=int, default=360)
    ap.add_argument("--shots", default="")
    a = ap.parse_args()
    if not os.path.exists(CLIP):
        os.system(f"ffmpeg -loglevel error -y -f lavfi -i testsrc2=s=1280x720:d=3 -c:v libvpx-vp9 -b:v 300k {CLIP}")
    clip = open(CLIP, "rb").read()
    bad = []

    def longer(r):
        try:
            resp = r.fetch()
        except Exception:
            return
        ct = resp.headers.get("content-type", "")
        if "json" not in ct:
            return r.fulfill(response=resp)
        text = resp.text()
        for k, v in LONG.items():
            text = text.replace(k, v)
        r.fulfill(response=resp, body=text, headers={**resp.headers, "content-type": "application/json"})

    def jobs(r):
        path = r.request.url.split("?")[0]
        if path.endswith("/file"):
            return r.fulfill(status=200, content_type="video/webm", body=clip)
        j = job(title=LONG["Harbor Lights"] + " S01E016 · " + LONG["Signal Fire"],
                filename=LONG["Harbor Lights"] + " - S01E016 - " + LONG["Signal Fire"] + " - 8m56s.mp4",
                share_text=LONG["Harbor Lights"] + " · S1 E16 · 8:56", size=31_000_000)
        r.fulfill(status=200, content_type="application/json", body=json.dumps(j))

    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context(viewport={"width": a.width, "height": 800}, device_scale_factor=2,
                            color_scheme="dark", has_touch=True, is_mobile=True)
        pg = ctx.new_page()
        pg.on("pageerror", lambda e: bad.append(f"page error: {e}"))
        pg.route("**/api/jobs/**", jobs)
        pg.route("**/api/**", longer)
        pg.route("**/api/jobs/**", jobs)       # last added wins

        def look(name):
            pg.wait_for_timeout(1200)
            r = pg.evaluate(WIDE)
            ok = r["sw"] <= r["W"] and not r["out"]
            print(("ok   " if ok else "FAIL ") + f"{name}: page {r['sw']} / {r['W']}" + ("" if ok else "  " + "; ".join(r["out"])))
            if not ok:
                bad.append(name)
            if a.shots:
                os.makedirs(a.shots, exist_ok=True)
                pg.screenshot(path=os.path.join(a.shots, name.replace(" ", "_").replace("/", "_") + ".png"))

        def go(h):
            pg.goto(f"{URL}/{h}")

        go("#/"); look("History")
        pg.fill("input[type=search]", "harbor"); look("History search titles")
        pg.fill("input[type=search]", "lighthouse"); look("History search dialogue")
        go("#/settings"); look("Settings")
        go("#/show/600"); look("Show screen (long season)")
        for h in ("#/clip/lib/700", "#/clip/lib/800", "#/clip/now/55", "#/clip/now/55?range=60-70"):
            go(h); look(f"Clip {h[2:]}")
        go("#/clip/now/55?range=60-70")
        pg.wait_for_timeout(1500)
        for sel, name in (("#dsearchBtn", "Clip · Find search sheet"), ("#dframesBtn", "Clip · frames view"),
                          ("#optsBtn", "Clip · Clip options"), ('#modeseg [data-mode="refine"]', "Clip · Refine")):
            if pg.locator(sel).count() and pg.locator(sel).first.is_visible():
                pg.locator(sel).first.click()
                look(name)
                pg.keyboard.press("Escape")
                pg.wait_for_timeout(300)
        go("#/quick/55"); look("Quick clip")
        go("#/done/ab12/lib/700"); look("Done screen")
        pg.goto(f"{URL}/admin"); look("/admin")
        b.close()
    print(f"\n{len(bad)} problem(s)" if bad else "\nall fit")
    raise SystemExit(1 if bad else 0)


if __name__ == "__main__":
    main()
