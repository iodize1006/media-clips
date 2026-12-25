"""Dev-only: Quick clip one tap, the big Now playing card, History's
auto-load, and Refine's release onto a nearby cut, against
tools/mock_server.py.

    python3 tools/mock_server.py &
    python3 tools/quick_one_tap_check.py

The mock pauses at 3:04 with a line every 3 s from 0:06.

1. Lines: one tap on 2:51 picks just that line (as Find's first tap);
   no hint after; a second tap opens the bubble and changes nothing.
2. With a 1-minute max (the Dev panel's test limits): a tap on a line well
   back is just that line too.
3. Frames: one tap on 2:55 picks that frame's 5 s.
4. History: Now playing is the big card with the paused frame; a frame
   that 404s leaves the blurred poster.
5. History: the next page loads by itself near the bottom.
6. Refine: an edge let go 0.1 s off a cut lands on it; further off, it
   stays; after a hold-to-zoom, it stays; the magnet off, it stays.
7. Quick clip: one selection in both views, copied as it changes: a line
   pick shows in frames, a frames change shows in the lines, a pick further
   back than the frames go loads them, a frames pick in a silence reads
   `No dialogue in clip` in the lines.
"""
import re
import json
from urllib.parse import urlparse, parse_qs
from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8765"
SUM = "() => document.getElementById('qSum').textContent"
FULL = "() => document.getElementById('qFull').getAttribute('href')"


def cut_route(cuts):
    def h(route):
        q = parse_qs(urlparse(route.request.url).query)
        a, b = float(q["start"][0]), float(q["end"][0])
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"start": a, "end": b, "fps": 24, "cuts": [[c, c] for c in cuts if a <= c <= b]}))
    return h


def main():
    errs = []
    with sync_playwright() as p:
        b = p.chromium.launch()

        def page(w=412, h=915):
            pg = b.new_page(viewport={"width": w, "height": h}, device_scale_factor=2, color_scheme="dark")
            pg.on("pageerror", lambda e: errs.append(str(e)))
            return pg

        # 1. Lines: one tap
        pg = page()
        pg.goto(f"{URL}/#/quick/55")
        pg.wait_for_selector("#qList li.stop", timeout=15000)
        pg.wait_for_timeout(600)
        pg.evaluate("document.getElementById('qScroll').scrollTop = 1e6")
        pg.wait_for_timeout(300)
        k = pg.evaluate("""() => [...document.querySelectorAll('#qList li[data-k]:not(.stop)')].filter(l => l.querySelector('time').textContent === '2:51').pop().dataset.k""")
        pg.click(f'#qList li[data-k="{k}"]')
        pg.wait_for_timeout(500)
        s, full = pg.evaluate(SUM), pg.evaluate(FULL)
        print("1 one tap:", s, full)
        assert s.startswith("2:50–2:5"), s
        end = float(full.split("-")[-1].split("&")[0])
        assert 171 < end < 175, f"End isn't on the tapped line: {end}"
        assert pg.evaluate("document.getElementById('qHint').textContent") == "", "hint after the pick"
        box = pg.evaluate("""() => { const b = document.querySelector('#qBox path').getBBox(), st = document.querySelector('#qList li.stop');
          return {boxB: b.y + b.height, stopT: st.offsetTop}; }""")
        assert box["boxB"] <= box["stopT"] + 3, f"the box takes in the Paused row: {box}"
        k2 = pg.evaluate("""() => [...document.querySelectorAll('#qList li[data-k]:not(.stop)')].filter(l => l.querySelector('time').textContent === '2:57').pop().dataset.k""")
        pg.click(f'#qList li[data-k="{k2}"]')
        pg.wait_for_timeout(400)
        assert pg.evaluate(SUM) == s, "a second tap changed the clip"
        assert pg.evaluate("[...document.querySelectorAll('button')].some(b => b.offsetParent && /End here/.test(b.textContent))"), "no End here bubble on the second tap"
        print("1 ok")
        pg.close()

        # 2. The cap: 1-minute max via the Dev panel's test limits
        pg = page()
        pg.goto(URL)
        pg.evaluate("t => localStorage.setItem('motionTuning', t)",
                    json.dumps({"panel": True, "panelOpen": False, "dock": "top", "test": {"max": 1, "conf": 0}}))
        pg.goto(f"{URL}/#/quick/55")
        pg.reload()
        pg.wait_for_selector("#qList li.stop", timeout=15000)
        pg.wait_for_timeout(600)
        for _ in range(12):                       # scroll back for older lines
            pg.evaluate("document.getElementById('qScroll').scrollTop = 0")
            pg.wait_for_timeout(150)
        k = pg.evaluate("""() => [...document.querySelectorAll('#qList li[data-k]:not(.stop)')].filter(l => l.querySelector('time').textContent === '1:30').pop().dataset.k""")
        pg.click(f'#qList li[data-k="{k}"]')
        pg.wait_for_timeout(500)
        full = pg.evaluate(FULL)
        a, z = [float(x) for x in re.split(r"(?:at|range)=", full)[1].split("&")[0].split("-")]
        print("2 capped:", pg.evaluate(SUM), a, z)
        assert 0 < z - a < 5, f"not just the line: {z - a}"
        # What's exported (padded, in tenths) is within the max too.
        sm = pg.evaluate(SUM).split("·")[0].strip()
        t = lambda x: int(x.split(":")[0]) * 60 + float(x.split(":")[1])
        x0, x1 = [t(v) for v in sm.split("–")]
        assert x1 - x0 <= 60, f"the padded clip is over the max: {sm}"
        print("2 ok")
        pg.evaluate("localStorage.removeItem('motionTuning')")
        pg.close()

        # 3. Frames: one tap
        pg = page()
        pg.route("**/api/cuts?**", cut_route([]))
        pg.goto(f"{URL}/#/quick/55")
        pg.wait_for_selector("#qList li.stop", timeout=15000)
        pg.click('[data-qm="frames"]')
        pg.wait_for_timeout(2500)
        pg.evaluate("document.getElementById('qScroll').scrollTop = 1e6")
        pg.wait_for_timeout(300)
        pg.click('#qFrames li[data-t="175"]')
        pg.wait_for_timeout(800)
        s, full = pg.evaluate(SUM), pg.evaluate(FULL)
        print("3 frames:", s, full)
        a, z = [float(x) for x in re.split(r"(?:at|range)=", full)[1].split("&")[0].split("-")]
        assert a == 175 and z == 180, f"frames one tap: {a}-{z}"
        assert pg.evaluate("!document.getElementById('qFTabS').hidden && !document.getElementById('qFTabE').hidden"), "no tabs"
        print("3 ok")
        pg.close()

        # 4. History: the big card
        pg = page()
        pg.goto(f"{URL}/#/")
        pg.wait_for_selector(".row.now.big", timeout=15000)
        pg.wait_for_timeout(2500)
        c = pg.evaluate("""() => { const a = document.querySelector('.row.now.big'), f = a.querySelector('img.nfr');
          return {h: a.getBoundingClientRect().height, hidden: f.hidden, src: f.getAttribute('src') || '', ok: f.complete && f.naturalWidth > 0,
                  href: a.getAttribute('href')}; }""")
        print("4 card:", c)
        assert 180 <= c["h"] <= 210 and not c["hidden"] and "/frame/184" in c["src"] and c["ok"], c
        assert c["href"] == "#/quick/55", c
        p2 = page()
        p2.route("**/frame/**", lambda r: r.fulfill(status=404, body=""))
        p2.goto(f"{URL}/#/")
        p2.wait_for_selector(".row.now.big", timeout=15000)
        p2.wait_for_timeout(2000)
        h = p2.evaluate("""() => { const a = document.querySelector('.row.now.big');
          return {fr: a.querySelector('img.nfr').hidden, bg: getComputedStyle(a.querySelector('img.nbg')).display !== 'none'}; }""")
        assert h["fr"] and h["bg"], f"no poster fallback: {h}"
        p2.close()
        print("4 ok")

        # 5. History auto-load: page 1 of 25 with a next cursor, page 2 the end
        calls = []
        def hist(route):
            q = parse_qs(urlparse(route.request.url).query)
            after = q.get("after", [None])[0]
            calls.append(after)
            base = 1000 if after is None else 2000
            n = 25 if after is None else 5
            rows = [{"row_id": base + i, "rating_key": "700", "title": f"Item {base + i}", "label": "2019",
                     "poster": "/api/poster/700", "watched": 1763900000 - i * 3600, "media_type": "movie"} for i in range(n)]
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"rows": rows, "next": "p2" if after is None else None}))
        pg.route("**/api/history?**", hist)
        pg.route("**/api/history", hist)
        pg.goto(f"{URL}/#/")
        pg.reload()
        pg.wait_for_timeout(3000)
        n0 = pg.evaluate("document.querySelectorAll('#hist .row').length")
        assert n0 == 25 and pg.evaluate("!!document.querySelector('#hist [data-act=load]')"), f"page 1: {n0}"
        pg.evaluate("document.getElementById('app').scrollTop = 1e6")
        pg.wait_for_timeout(1500)
        n1 = pg.evaluate("document.querySelectorAll('#hist .row').length")
        print("5 rows:", n0, "->", n1, "calls", calls)
        assert n1 == 30 and calls.count("p2") == 1, (n1, calls)
        assert not pg.evaluate("!!document.querySelector('#hist [data-act=load]')"), "Load more stayed at the end"
        print("5 ok")
        pg.close()

        # 7. One selection, two views
        pg = page()
        pg.route("**/api/cuts?**", cut_route([]))
        pg.goto(f"{URL}/#/quick/55")
        pg.wait_for_selector("#qList li.stop", timeout=15000)
        pg.wait_for_timeout(600)
        pg.evaluate("document.getElementById('qScroll').scrollTop = 1e6"); pg.wait_for_timeout(300)
        k = pg.evaluate("""() => [...document.querySelectorAll('#qList li[data-k]:not(.stop)')].filter(l => l.querySelector('time').textContent === '2:51').pop().dataset.k""")
        pg.click(f'#qList li[data-k="{k}"]'); pg.wait_for_timeout(500)
        s_lines = pg.evaluate(SUM)
        pg.click('[data-qm="frames"]'); pg.wait_for_timeout(2500)
        s_fr = pg.evaluate(SUM)
        band = pg.evaluate("document.querySelectorAll('#qFSel i').length")
        print("7 lines -> frames:", s_lines, "|", s_fr, "band pieces", band)
        assert s_fr == s_lines and band >= 1, (s_lines, s_fr, band)
        # frames: End here on 2:58 -> the lines follow while still in frames
        pg.evaluate("document.getElementById('qScroll').scrollTop = 1e6"); pg.wait_for_timeout(300)
        pg.click('#qFrames li[data-t="175"]'); pg.wait_for_timeout(400)
        pg.click("text=End here"); pg.wait_for_timeout(500)
        s_fr2, f_fr2 = pg.evaluate(SUM), pg.evaluate(FULL)
        pg.click('[data-qm="dialogue"]'); pg.wait_for_timeout(1200)
        s_l2, f_l2 = pg.evaluate(SUM), pg.evaluate(FULL)
        boxed = pg.evaluate("[...document.querySelectorAll('#qList li.in time')].map(t => t.textContent)")
        print("   frames End here 3:00 -> lines:", s_fr2, f_fr2, "|", s_l2, f_l2, boxed)
        assert s_l2 == s_fr2 and f_l2 == f_fr2 and boxed and boxed[-1] in ("2:57", "2:58"), (s_l2, s_fr2, boxed)
        # scrolled back in the lines: a pick at 1:30, then frames reach back to it
        for _ in range(12):
            pg.evaluate("document.getElementById('qScroll').scrollTop = 0"); pg.wait_for_timeout(150)
        k = pg.evaluate("""() => [...document.querySelectorAll('#qList li[data-k]:not(.stop)')].filter(l => l.querySelector('time').textContent === '1:30').pop().dataset.k""")
        pg.click(f'#qList li[data-k="{k}"]'); pg.wait_for_timeout(300)        # second tap: the bubble
        pg.click("text=Start here"); pg.wait_for_timeout(500)
        s_l3 = pg.evaluate(SUM)
        pg.click('[data-qm="frames"]'); pg.wait_for_timeout(2500)
        s_f3 = pg.evaluate(SUM)
        first = pg.evaluate("+document.querySelector('#qFrames li[data-t]').dataset.t")
        vis = pg.evaluate("""() => { const sc = document.getElementById('qScroll').getBoundingClientRect(), b = document.querySelector('#qFSel i');
          if (!b) return false; const r = b.getBoundingClientRect(); return r.bottom > sc.top && r.top < sc.bottom; }""")
        print("   lines Start 1:30 -> frames:", s_l3, "|", s_f3, "first frame", first, "band in view", vis)
        assert s_f3 == s_l3 and first <= 89 and vis, (s_l3, s_f3, first, vis)
        # a frames pick in a silence (0:00-0:04; the first line is at 0:06) -> the lines say so
        for _ in range(40):
            pg.evaluate("document.getElementById('qScroll').scrollTop = 0"); pg.wait_for_timeout(120)
            if pg.evaluate("document.querySelector('#qFrames li[data-t=\"0\"]') !== null"): break
        pg.click('#qFrames li[data-t="0"]'); pg.wait_for_timeout(400)            # stage 2: the bubble
        pg.click("text=Start here"); pg.wait_for_timeout(400)
        pg.click('#qFrames li[data-t="0"]'); pg.wait_for_timeout(400)
        pg.click("text=End here"); pg.wait_for_timeout(500)
        s_f4 = pg.evaluate(SUM)
        pg.click('[data-qm="dialogue"]'); pg.wait_for_timeout(1200)
        l4 = pg.evaluate("() => ({sum: document.getElementById('qSum').textContent, hint: document.getElementById('qHint').textContent,"
                         " boxed: document.querySelectorAll('#qList li.in').length, tabs: !document.getElementById('qTabS').hidden})")
        print("   frames 0:00-0:04 -> lines:", s_f4, l4)
        assert l4["sum"] == s_f4 and s_f4.startswith("0:00–0:05") and l4["hint"] == "No dialogue in clip" and not l4["boxed"] and not l4["tabs"], l4
        # a line tap from there picks normally again
        pg.evaluate("document.getElementById('qScroll').scrollTop = 0"); pg.wait_for_timeout(300)
        pg.click('#qList li[data-k="0"]'); pg.wait_for_timeout(500)
        l5 = pg.evaluate("[document.getElementById('qHint').textContent, document.querySelectorAll('#qList li.in').length]")
        assert l5[0] == "" and l5[1] >= 1, l5
        pg.close()
        print("7 ok")

        # 6. Refine: release onto a cut within 0.15 s
        CUT = 61.0
        pg = page(412, 880)
        pg.route("**/api/cuts?*", cut_route([CUT]))
        pg.goto(f"{URL}/#/clip/now/55?range=60.2-60.7")
        pg.wait_for_timeout(3500)
        if not pg.locator("#dpanel").is_hidden():
            pg.click('#modeseg [data-mode="timeline"]')
            pg.wait_for_timeout(1200)
        pg.wait_for_timeout(1500)
        endv = lambda: round(float(pg.get_attribute("#hEnd", "aria-valuenow")), 3)
        hs, he = pg.locator("#hStart").bounding_box(), pg.locator("#hEnd").bounding_box()
        pps = (he["x"] - hs["x"]) / .5
        y = he["y"] + he["height"] / 2
        print("6 px per s:", round(pps, 1), "12 px =", round(12 / pps, 3), "s")

        def flick(to):
            """Grab End and throw it to `to` in two fast steps (the flick guard: no live catch)."""
            bb = pg.locator("#hEnd").bounding_box()
            x0, v0 = bb["x"] + bb["width"] / 2, endv()
            pg.mouse.move(x0, y); pg.mouse.down()
            pg.mouse.move(x0 + (to - v0) * pps / 2, y)
            pg.mouse.move(x0 + (to - v0) * pps, y)
            pg.mouse.up()
            pg.wait_for_timeout(1200)
            return endv()

        v = flick(CUT + .1)
        print("   let go at +0.1 s:", v)
        assert abs(v - CUT) < .05, f"didn't land on the cut: {v}"
        v = flick(CUT + .8)
        print("   let go at +0.8 s:", v)
        assert abs(v - (CUT + .8)) < .06, f"moved though 0.8 s off: {v}"
        v = flick(CUT + .45)
        print("   let go at +0.45 s:", v)
        assert abs(v - (CUT + .45)) < .06, f"moved though 0.45 s off: {v}"
        def zoomed():
            """Grab End, hold still to zoom in, then creep toward the cut a pixel at a
            time and let go at the first spot within 0.15 s of it that isn't caught."""
            bb = pg.locator("#hEnd").bounding_box()
            x = bb["x"] + bb["width"] / 2
            pg.mouse.move(x, y); pg.mouse.down()
            x += 4; pg.mouse.move(x, y); pg.wait_for_timeout(900)          # held still: zoom
            path = []
            for _ in range(400):
                x -= 1; pg.mouse.move(x, y); pg.wait_for_timeout(25)
                v = endv(); path.append(v)
                if abs(v - CUT) < .03 or v <= CUT + .14:
                    break
            at = path[-1]
            pg.mouse.up(); pg.wait_for_timeout(1400)
            step = (path[0] - path[-2]) / max(1, len(path) - 2) if len(path) > 2 else 0
            return step, at, endv()

        step, at, v = zoomed()
        print(f"   zoomed ({step:.3f} s a px): creeping in, at {at}, let go -> {v}")
        if abs(at - CUT) < .03:
            print("   SKIP: caught live before 0.14 s (zoom too shallow to reach the release rule)")
        else:
            # Held still to zoom: placed on purpose, so no release snap.
            assert abs(v - at) < .02, f"let go {at - CUT:.2f} s off the cut after a hold-to-zoom, but moved: {v}"
        pg.click("#magnetBtn"); pg.wait_for_timeout(300)
        v = flick(CUT + .1)
        print("   magnet off, +0.1 s:", v)
        assert abs(v - (CUT + .1)) < .06, f"snapped with the magnet off: {v}"
        pg.click("#magnetBtn")
        pg.close()
        print("6 ok")
        b.close()
    assert not errs, errs
    print("ok")


if __name__ == "__main__":
    main()
