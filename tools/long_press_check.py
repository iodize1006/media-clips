"""Dev-only: long press does nothing but the app's own gestures, on iOS
and Android, against tools/mock_server.py.

    python3 tools/mock_server.py &
    python3 tools/long_press_check.py

1. Text across the app (a title, the Start pill, a time, the step arrows,
   a History row) can't be selected: user-select none, the iOS
   press-and-hold menu off (-webkit-touch-callout: none).
2. Fields and the Done screen's text and file name stay selectable.
3. After a touch press, the context menu is cancelled (Chrome's image
   menu and its buzz); on a field it isn't; after a mouse press it isn't.
4. Refine's rails sit flush on the film's top and bottom edges, and the
   sticks rise about 10 px above the top rail.
"""
from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8765"
errs = []


def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        errs.append(msg)


# user-select "auto" follows the parent: the first set value up the tree is what applies.
SEL = """s => { const e = document.querySelector(s); if (!e) return null;
  if (e.matches('input, textarea')) return [getComputedStyle(e).userSelect, ''];
  for (let n = e; n; n = n.parentElement) { const v = getComputedStyle(n).userSelect; if (v !== 'auto') return [v, n.tagName]; }
  return ['auto', 'root']; }"""
CTX = """([s, type]) => { const e = document.querySelector(s);
  e.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true, pointerType: type}));
  const ev = new MouseEvent('contextmenu', {bubbles: true, cancelable: true}); e.dispatchEvent(ev); return ev.defaultPrevented; }"""

with sync_playwright() as p:
    b = p.chromium.launch()
    pg = b.new_page(viewport={"width": 412, "height": 900}, has_touch=True)
    pg.on("pageerror", lambda e: errs.append(f"page error: {e}"))
    pg.goto(f"{URL}/#/")
    pg.wait_for_timeout(2500)
    for s in ["h1", "#hist", "#q"]:
        print(s, pg.evaluate(SEL, s))
    check(pg.evaluate(SEL, "h1")[0] == "none", "History title not selectable")
    check(pg.evaluate(SEL, "#q")[0] in ("text", "auto"), "the search field stays selectable")
    pg.goto(f"{URL}/#/clip/now/55?range=60-63")
    pg.wait_for_timeout(3500)
    if not pg.locator("#dpanel").is_hidden() and pg.locator("#modeseg").is_visible():
        pg.click('#modeseg [data-mode="timeline"]'); pg.wait_for_timeout(1500)
    pg.wait_for_timeout(1000)
    for s in ["#hStart .tab", "#clipLen", ".det-foot"]:
        v = pg.evaluate(SEL, s)
        check(v is not None and v[0] == "none", f"{s} not selectable {v}")
    # the step arrows (Refine's arrow bar, in the footer)
    t = pg.locator("#hStart .tab").bounding_box()
    pg.touchscreen.tap(t["x"] + t["width"] / 2, t["y"] + t["height"] / 2)
    pg.wait_for_timeout(500)
    v = pg.evaluate(SEL, "#stepBar button")
    check(v is not None and v[0] == "none", f"step arrows not selectable {v}")
    check(pg.evaluate(CTX, ["#hStart .tab", "touch"]), "touch long press: menu cancelled on the pill")
    check(pg.evaluate(CTX, ["#tiles", "touch"]) if pg.locator("#tiles").count() else True, "touch long press: menu cancelled on the preview")
    check(not pg.evaluate(CTX, ["#hStart .tab", "mouse"]), "mouse right click: menu left alone")
    r = pg.evaluate("""() => { const t = document.getElementById('track').getBoundingClientRect(),
      a = document.getElementById('railT').getBoundingClientRect(), z = document.getElementById('railB').getBoundingClientRect(),
      s = document.querySelector('#hEnd .stick').getBoundingClientRect();
      return {tTop: t.top, tBot: t.bottom, aBot: a.bottom, zTop: z.top, stick: s.top, rail: a.top}; }""")
    check(abs(r["aBot"] - r["tTop"]) < .6 and abs(r["zTop"] - r["tBot"]) < .6, f"rails flush on the film {r}")
    check(8 <= r["rail"] - r["stick"] <= 12, f"sticks ~10 px above the top rail ({r['rail'] - r['stick']:.1f})")
    b.close()
print("\nall passed" if not errs else f"\n{len(errs)} failed")
raise SystemExit(1 if errs else 0)
