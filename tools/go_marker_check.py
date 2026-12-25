"""Dev-only: Find's Go to marker (docs/spec/dialogue-mode.md → Search),
against tools/mock_server.py.

    python3 tools/mock_server.py &
    python3 tools/go_marker_check.py [--shots DIR]

1. Lines: search `1:10`, Go to: a blue line with `1:10` at the top of the
   line holding 70 s (69-71.5), a tick on the rough bar at 70 s.
2. Between two lines (68.75 s, in the 68.5-69 gap): placed in the gap.
3. A tap elsewhere: it fades out.
4. Frames: Go to `1:12`: a line across the 1:10 tile, 2/5 of the way in.
5. The next change (an edge moved): it goes.
"""
import argparse
import os

from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8765"
MK = """(() => [...document.querySelectorAll('.gomark:not(.out)')].map(n => { const r = n.getBoundingClientRect();
  return {cls: n.className.replace('gomark ', ''), x: r.left, y: r.top, w: r.width, h: r.height, label: n.textContent}; }))()"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", default="")
    a = ap.parse_args()
    errs = []
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 412, "height": 915}, color_scheme="dark")
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(f"{URL}/#/clip/now/55?range=58-64")
        pg.reload()
        pg.wait_for_timeout(3500)
        pg.click('#modeseg [data-mode="dialogue"]')
        pg.wait_for_timeout(1200)
        if pg.evaluate("async () => (await import('/js/clip/clip.js')).st.fview") == "frames":
            pg.click("#dframesBtn")
            pg.wait_for_timeout(1000)

        def go(q):
            pg.click("#dsearchBtn")
            pg.wait_for_timeout(400)
            pg.keyboard.press("Control+A")
            pg.keyboard.type(q)
            pg.wait_for_timeout(400)
            pg.click(".dsheet li.go")
            pg.wait_for_timeout(1000)
            return {m["cls"]: m for m in pg.evaluate(MK)}

        row = lambda t: pg.evaluate("""t => { const li = [...document.querySelectorAll('#dlist li.line')].find(l => l.querySelector('time').textContent === t);
          return li.getBoundingClientRect().top; }""", "1:09")

        # 1: inside a line: at its top
        m = go("1:10")
        assert "glines" in m and m["glines"]["label"] == "1:10", m
        assert abs(m["glines"]["y"] - row("1:09")) < 3, f"not at the line's top: {m['glines']} vs {row('1:09')}"
        sb = pg.locator("#strip").bounding_box()
        assert "gstrip" in m and abs(m["gstrip"]["x"] + 1 - (sb["x"] + sb["width"] * 70 / 600)) < 2, f"no tick on the rough bar at 70 s: {m}"
        assert pg.evaluate("getComputedStyle(document.querySelector('.gomark.glines')).borderTopColor") == pg.evaluate(
            "getComputedStyle(document.body).getPropertyValue('--active').trim() && getComputedStyle(document.querySelector('.gomark.gstrip')).backgroundColor"), "not the app's blue"
        a.shots and pg.screenshot(path=os.path.join(a.shots, "go-lines.png"))
        # 2: in a gap between lines (Go to takes whole seconds and the mock's gaps are 0.5 s: placed directly)
        pg.evaluate("async () => (await import('/js/clip/lines.js')).goMark(68.75)")
        y = pg.evaluate("document.querySelector('.gomark.glines').getBoundingClientRect().top")
        bot = pg.evaluate("""(() => { const li = [...document.querySelectorAll('#dlist li.line')].find(l => l.querySelector('time').textContent === '1:06');
          return li.getBoundingClientRect().bottom; })()""")
        assert bot - 2 <= y <= row("1:09") + 1, f"not in the gap: {bot} {y} {row('1:09')}"
        pg.evaluate("async () => (await import('/js/clip/lines.js')).goMark(70)")
        # 3: a tap elsewhere: it fades
        pg.wait_for_timeout(400)
        pg.click("#clipLenRow", force=True)
        pg.wait_for_timeout(500)
        assert not pg.evaluate(MK), "the marker stayed after a tap elsewhere"
        # 4: frames
        pg.click("#dframesBtn")
        pg.wait_for_timeout(1500)
        m = go("1:12")
        assert "gframes" in m and m["gframes"]["label"] == "1:12", m
        tile = pg.evaluate("""(() => { const li = [...document.querySelectorAll('#dframes li')].find(l => +l.dataset.t === 70);
          const r = li.querySelector('.frs-img').getBoundingClientRect(); return {x: r.left, w: r.width, y: r.top, h: r.height}; })()""")
        g = m["gframes"]
        assert abs(g["x"] + 1 - (tile["x"] + tile["w"] * .4)) < 2 and abs(g["y"] - tile["y"]) < 2 and abs(g["h"] - tile["h"]) < 2, f"not across the 1:10 tile at 2/5: {g} {tile}"
        a.shots and pg.screenshot(path=os.path.join(a.shots, "go-frames.png"))
        # 5: the next change (an edge moved by key): it goes
        pg.evaluate("async () => { const r = await import('/js/clip/range.js'), c = await import('/js/clip/clip.js'); r.setRange(c.st.start, c.st.end + 1); }")
        pg.wait_for_timeout(500)
        assert not pg.evaluate(MK), "the marker stayed after the selection changed"
        b.close()
    assert not errs, errs
    print("go marker check: ok")


if __name__ == "__main__":
    main()
