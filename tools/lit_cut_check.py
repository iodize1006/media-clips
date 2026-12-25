"""Dev-only: a cut lights blue only while an edge is dragged onto it, against
tools/mock_server.py:

    python3 tools/mock_server.py --port 8766 &
    python3 tools/lit_cut_check.py --port 8766

/api/cuts is faked. Start is dragged onto a cut (lit), let go (not lit),
then moved off it with the arrow bar's jump, its nudge and the keys, and
the film re-framed: no cut stays blue. The dialogue ticks must be on under
the film: with them on, a cut can stay lit at rest.
"""
import argparse
import json
import sys
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import sync_playwright

_ap = argparse.ArgumentParser()
_ap.add_argument("--port", type=int, default=8765)
A = _ap.parse_args()
CUTS = [61.0, 62.5, 70.0]
ok = True


def check(cond, msg):
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + msg)


def cuts(route):
    q = parse_qs(urlparse(route.request.url).query)
    a, b = float(q["start"][0]), float(q["end"][0])
    route.fulfill(status=200, content_type="application/json",
                  body=json.dumps({"start": a, "end": b, "fps": 24, "cuts": [[c, c] for c in CUTS if a <= c <= b]}))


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
        pg.wait_for_timeout(1200)
    pg.wait_for_timeout(1500)
    lit = lambda: pg.evaluate("[...document.querySelectorAll('#filmCuts .cut.lit')].map(c => c.dataset.at)")
    start = lambda: float(pg.get_attribute("#hStart", "aria-valuenow"))
    # The ticks are drawn with the film: one nudge there and back redraws it
    # now the lines are in (the faked cuts answer before them).
    pg.click('#stepBar [data-k="nudge"][data-d="1"]')
    pg.wait_for_timeout(400)
    pg.click('#stepBar [data-k="nudge"][data-d="-1"]')
    check(pg.evaluate("document.getElementById('snapTicks').classList.contains('on')"), "dialogue ticks on at rest")
    pg.wait_for_timeout(800)

    hs, he = pg.locator("#hStart").bounding_box(), pg.locator("#hEnd").bounding_box()
    pps = (he["x"] - hs["x"]) / 4.0
    x, y = hs["x"] + hs["width"] / 2, hs["y"] + hs["height"] / 2
    pg.mouse.move(x, y)
    pg.mouse.down()
    for i in range(1, 31):
        pg.mouse.move(x + pps * i / 30, y)
        pg.wait_for_timeout(50)
    check(lit() == ["61"], f"dragged onto the cut: lit {lit()}")
    pg.mouse.up()
    pg.wait_for_timeout(900)
    check(abs(start() - 61) < .1 and not lit(), f"let go on it ({start()}): not lit {lit()}")

    pg.click('#stepBar [data-k="snap"][data-d="1"]')
    pg.wait_for_timeout(900)
    check(start() > 61.2 and not lit(), f"jumped off it ({start()}): not lit {lit()}")
    pg.click('#stepBar [data-k="nudge"][data-d="1"]')
    pg.wait_for_timeout(700)
    check(not lit(), f"nudged ({start()}): not lit {lit()}")
    pg.focus("#hStart")
    pg.keyboard.press("ArrowLeft")
    pg.wait_for_timeout(900)
    check(not lit(), f"moved by key ({start()}): not lit {lit()}")
    check(not errs, f"no page errors {errs}")
    b.close()
sys.exit(0 if ok else 1)
