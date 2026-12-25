"""Dev-only: Refine shows a tick for every line edge, however near a cut,
against tools/mock_server.py:

    python3 tools/mock_server.py --port 8766 &
    python3 tools/line_ticks_check.py --port 8766

/api/cuts is faked with a cut every second, so close that every line edge is
near one. The ticks must be the lines' edges in the window, at rest and while
an edge is dragged; what the drag catches on stays the cuts. On a long clip
zoomed out the ticks keep 5 px apart.
"""
import argparse
import json
import sys
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import sync_playwright

_ap = argparse.ArgumentParser()
_ap.add_argument("--port", type=int, default=8765)
A = _ap.parse_args()
ok = True


def check(cond, msg):
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + msg)


def cuts(route):
    q = parse_qs(urlparse(route.request.url).query)
    a, b = float(q["start"][0]), float(q["end"][0])
    at = [x + .5 for x in range(int(a), int(b)) if a <= x + .5 <= b]
    route.fulfill(status=200, content_type="application/json",
                  body=json.dumps({"start": a, "end": b, "fps": 24, "cuts": [[c, c] for c in at]}))


LOOK = """async () => { const c = await import('/js/clip/clip.js'), f = await import('/js/clip/find.js'), r = await import('/js/clip/refine.js'), st = c.st;
  const el = [...document.querySelectorAll('#snapTicks i.ln')], W = c.el.track.clientWidth;
  const which = st.drag ? st.drag.which : st.armed === 'start' ? 'start' : 'end';
  const want = r.snapPoints(which, null, 24, f.dlgData().lines).map(p => p.at).filter(t => t >= st.w0 && t <= st.w1);
  const got = el.map(i => +i.dataset.at).sort((a, b) => a - b);
  return {got, want, px: got.map(t => (t - st.w0) / (st.w1 - st.w0) * W), lit: el.filter(i => i.classList.contains('lit')).map(i => +i.dataset.at),
          caught: st.drag && st.drag.targets ? st.drag.targets.map(p => p.kind) : null, start: st.start, end: st.end}; }"""
SET = """async ([a, b]) => { const c = await import('/js/clip/clip.js'), r = await import('/js/clip/range.js');
  c.st.start = a; c.st.end = b; (r.rezoom || r.update)(); r.update(); }"""

with sync_playwright() as p:
    b = p.chromium.launch()
    pg = b.new_page(viewport={"width": 412, "height": 880})
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.route("**/api/cuts?*", cuts)
    pg.add_init_script("globalThis.__holdLongOnly = true")
    pg.goto(f"http://127.0.0.1:{A.port}/#/clip/now/55?range=60-64")
    pg.wait_for_timeout(3500)
    if not pg.locator("#dpanel").is_hidden():
        pg.click('#modeseg [data-mode="timeline"]')
    pg.wait_for_timeout(2500)
    s = pg.evaluate(LOOK)
    check(len(s["want"]) >= 2 and all(w in s["got"] for w in s["want"]), f"at rest: every line edge has a tick {s['got']} of {s['want']}")

    # End on a line edge (10 ms before the line, where End stops): its tick is lit, though a cut is near.
    t = next(x for x in s["want"] if x > 61)
    pt = pg.evaluate("async t => { const f = await import('/js/clip/find.js'), r = await import('/js/clip/refine.js'); return r.snapPoints('end', null, 24, f.dlgData().lines).find(p => p.at === t).t; }", t)
    pg.evaluate("async () => { (await import('/js/clip/clip.js')).st.armed = 'end'; }")
    pg.evaluate(SET, [59, pt])
    pg.wait_for_timeout(900)
    s = pg.evaluate(LOOK)
    check(s["lit"] == [t], f"on a line edge: its tick is lit {s['lit']} ({t})")

    g = pg.locator("#hEnd .tab").bounding_box()
    x, y = g["x"] + g["width"] / 2, g["y"] + g["height"] / 2
    pg.mouse.move(x, y)
    pg.mouse.down()
    pg.mouse.move(x + 12, y, steps=6)
    s = pg.evaluate(LOOK)
    check(s["want"] and all(w in s["got"] for w in s["want"]), f"dragging: every line edge has a tick {s['got']} of {s['want']}")
    check("Cut" in s["caught"], "dragging: the cuts still catch")
    pg.mouse.up()
    pg.wait_for_timeout(600)

    pg.evaluate(SET, [30, 130])
    pg.wait_for_timeout(1200)
    s = pg.evaluate(LOOK)
    gaps = [q - w for w, q in zip(s["px"], s["px"][1:])]
    check(len(gaps) > 5 and min(gaps) >= 4.9, f"a long clip: {len(s['got'])} ticks for {len(s['want'])} edges, at least {min(gaps or [0]):.1f} px apart")
    check(not errs, f"no page errors {errs}")
    b.close()
sys.exit(0 if ok else 1)
