"""Dev-only: the wide layout with a mouse, against tools/mock_server.py.

    python3 tools/mock_server.py &
    python3 tools/wide_desktop_check.py

1. Nothing picked: the screen doesn't scroll (the page's bottom padding
   can leave it a few px taller than the window).
2. A Refine grip dragged off the bar's side and brought back to the bar's
   middle: the grip is under the pointer again (as at the grab), on a short
   clip and on a long one (which pans past the bar's end).
3. Frames showing: a Refine drag moves the frames' band and End tab while
   dragging, and the tab is blue (picked).
"""
from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8765"
ST = "(async () => { const c = await import('/js/clip/clip.js'); return %s; })()"


def main():
    fails, errs = [], []

    def ok(cond, what):
        print(("PASS " if cond else "FAIL ") + what)
        if not cond:
            fails.append(what)

    with sync_playwright() as p:
        b = p.chromium.launch()

        def page(path, w=1400, h=900):
            pg = b.new_page(viewport={"width": w, "height": h})
            pg.on("pageerror", lambda e: errs.append(str(e)))
            pg.goto(f"{URL}/{path}")
            pg.wait_for_timeout(7000)
            return pg

        # 1
        for w, h in ((1920, 1380), (1280, 900)):
            pg = page("#/clip/lib/700", w, h)
            over = pg.evaluate("(() => { const m = document.querySelector('main'); return m.scrollHeight - m.clientHeight; })()")
            ok(pg.evaluate("!!document.querySelector('#clip.both')") and over == 0, f"1 nothing picked, {w}x{h}: no scroll ({over} px)")
            pg.close()

        # 2
        for path in ("#/clip/lib/700?range=57-61.5", "#/clip/lib/700?range=300-500"):
            for which, out_x in (("start", 30), ("end", 1390)):
                pg = page(path)
                h = f"#h{'Start' if which == 'start' else 'End'}"
                box = pg.locator(h + " .tab").bounding_box()
                tr = pg.evaluate(ST % "(r => [r.left, r.right])(c.el.track.getBoundingClientRect())")
                x0, y0 = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
                stick = lambda: pg.evaluate(f"document.querySelector('{h} .stick').getBoundingClientRect().left")
                pg.mouse.move(x0, y0)
                pg.mouse.down()
                off = x0 - stick()
                step = 8 if out_x > x0 else -8
                for x in range(int(x0), int(out_x), step):
                    pg.mouse.move(x, y0)
                    pg.wait_for_timeout(10)
                pg.wait_for_timeout(1500)
                mid = (tr[0] + tr[1]) / 2
                for x in range(int(out_x), int(mid), -step):
                    pg.mouse.move(x, y0)
                    pg.wait_for_timeout(10)
                pg.mouse.move(mid, y0)
                pg.wait_for_timeout(300)
                now = mid - stick()
                pg.mouse.up()
                ok(abs(now - off) < 3, f"2 {path.split('=')[1]} {which}: back under the pointer (grab {off:.1f}, now {now:.1f})")
                pg.close()

        # 3
        pg = page("#/clip/lib/700?range=57-71.5")
        if pg.evaluate(ST % "c.st.fview") != "frames":
            pg.click("#dframesBtn")
            pg.wait_for_timeout(1200)
        q = "(() => { const e = document.getElementById('ftabE'); return [e.style.transform, e.classList.contains('picked')]; })()"
        before = pg.evaluate(q)
        box = pg.locator("#hEnd .tab").bounding_box()
        x0, y0 = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        pg.mouse.move(x0, y0)
        pg.mouse.down()
        for i in range(1, 16):
            pg.mouse.move(x0 + i * 8, y0)
            pg.wait_for_timeout(30)
        during = pg.evaluate(q)
        pg.mouse.up()
        ok(during[0] != before[0], f"3 the frames' End tab moves during a Refine drag ({before[0]} → {during[0]})")
        ok(during[1], "3 and it's blue")
        pg.close()

    print(f"\n{len(fails)} failed, {len(errs)} page errors")
    for e in errs:
        print("  page error:", e)


if __name__ == "__main__":
    main()
