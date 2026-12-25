"""Dev-only: Refine's snapping magnet, against tools/mock_server.py.

    python3 tools/mock_server.py &
    python3 tools/snap_bump_check.py

/api/cuts is faked with one cut at 61.0 s; Start (60.0) is dragged slowly
at it with the mouse. The zone: 12 px either side.

1. Within the zone the edge sits on the cut (bubble `Cut`, without a time),
   with a burst on the tick.
2. It stays caught until the finger is past 18 px (1.5 zones), then
   follows the finger at once (no catch-up glide).
3. No memory: straight back, it sits on the cut again; a new drag toward it
   from where it was left does too.
4. Picked up on the cut: it stays on it while the finger is in the zone.
5. A 200 s clip (zoomed out past 5 s per 12 px: snap on release): a rough
   move snaps to a cut within 1 s.
6. The magnet off (its button, "Snapping off" above it, kept after a
   reload): no snapping while dragging, nor on release; on again restores.
7. A 30 s clip in the whole-clip view snaps live.
8. A finger wobbling ±3 px round the zone's edge: one catch, no buzz, one
   flash, the bubble never flipping (it lets go only past 18 px).
9. A 40 s clip: its middle is scanned (a cut at 82 s, out of both edges'
   15 s scans, snaps live); hold-to-zoom while caught on a cut with the
   finger off it keeps the edge on the cut after the zoom.
10. A fast sweep across cuts catches none (no flash); slowing onto
   one catches it once (the flick guard).
"""
import json
from urllib.parse import urlparse, parse_qs
from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8765"
CUT = 61.0
CUTS = [CUT, 70.0, 82.0]


def cuts(route):
    q = parse_qs(urlparse(route.request.url).query)
    a, b = float(q["start"][0]), float(q["end"][0])
    route.fulfill(status=200, content_type="application/json",
                  body=json.dumps({"start": a, "end": b, "fps": 24, "cuts": [[c, c] for c in CUTS if a <= c <= b]}))


def main():
    errs = []
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 412, "height": 880})
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.route("**/api/cuts?*", cuts)
        # Short clips zoom on a still hold too; these slow drags measure the resting scale.
        pg.add_init_script("globalThis.__holdLongOnly = true")
        pg.goto(f"{URL}/#/clip/now/55?range=60-64")
        pg.wait_for_timeout(3500)
        if not pg.locator("#dpanel").is_hidden():
            pg.click('#modeseg [data-mode="timeline"]')
            pg.wait_for_timeout(1200)
        pg.wait_for_timeout(1500)            # the settle's cut scan
        hs, he = pg.locator("#hStart").bounding_box(), pg.locator("#hEnd").bounding_box()
        pps = (he["x"] - hs["x"]) / 4.0       # Start 60, End 64
        G = {}                                   # the current drag's grab: x and value
        y = hs["y"] + hs["height"] / 2
        # The bubble's text while it shows ('' when hidden: it keeps its last text while fading).
        bub = lambda: pg.evaluate("(b => b.classList.contains('on') ? b.textContent : '')(document.querySelector('#hStart .tbub'))")
        start = lambda: round(float(pg.get_attribute("#hStart", "aria-valuenow")), 3)

        def drag(v0, path, wait=60):
            """Grab Start where it is (v0) and move the finger through path (seconds)."""
            x0 = pg.locator("#hStart").bounding_box()
            x0 = x0["x"] + x0["width"] / 2
            G["x0"], G["v0"] = x0, v0          # move_px goes on from this grab
            pg.mouse.move(x0, y)
            pg.mouse.down()
            seen = []
            for t in path:
                pg.mouse.move(x0 + (t - v0) * pps, y)
                pg.wait_for_timeout(wait)
                seen.append((round(t, 2), bub()))
            return seen

        slow = lambda a, z, n: [a + (z - a) * i / n for i in range(1, n + 1)]

        P = lambda px: CUT + px / pps            # px from the cut, as a time
        cutv = lambda v: abs(v - (CUT - .3 / 24)) < .01 or abs(v - CUT) < .01

        pg.evaluate("""() => { window.__fl0 = 0; new MutationObserver(ms => ms.forEach(m => m.addedNodes.forEach(n => {
          if (n.classList && n.classList.contains('snapflash')) window.__fl0++; }))).observe(document.getElementById('tl'), {childList: true}); }""")
        bursts = lambda: pg.evaluate("window.__fl0")       # flashes made (each lasts 0.25 s)
        # 1: within the zone (12 px) it sits on the cut, with a burst on the tick.
        s = drag(60, slow(60, P(-14), 30) + slow(P(-14), P(-9), 4))
        print(s)
        assert s[-1][1]== "Cut", f"didn't snap within the zone: {s[-3:]}"
        assert bursts() >= 1, "no burst on the tick"
        # 2: on it across the zone, then free just past it, following the finger.
        def move_px(px):
            pg.mouse.move(G["x0"] + (P(px) - G["v0"]) * pps, y); pg.wait_for_timeout(60)
        for k in range(-8, 12, 2): move_px(k)
        assert bub()== "Cut" and cutv(start()), f"not on the cut at +10 px: {bub()} {start()}"
        move_px(16)
        assert bub()== "Cut" and cutv(start()), f"let go inside 18 px: {bub()} {start()}"
        move_px(21)
        assert abs(start() - P(21)) < .06 and not bub()== "Cut", f"not free past 18 px: {start()} vs {P(21)}"
        for k in range(22, 33, 2): move_px(k)
        # (the mock's next line edge is ~40 px on: stay short of it)
        # 3: no memory: straight back, it catches on entering the zone again.
        for k in range(30, 9, -2): move_px(k)
        assert bub()== "Cut" and cutv(start()), f"didn't catch coming back: {bub()} {start()}"
        for k in range(10, 31, 2): move_px(k)
        pg.mouse.up()
        pg.wait_for_timeout(1200)
        print("parked:", start())
        # a new drag from there toward the cut catches too
        s = drag(start(), slow(start(), P(3), 14), 80)
        assert s[-1][1]== "Cut", f"a new drag toward it didn't catch: {s[-3:]}"
        pg.mouse.up()
        pg.wait_for_timeout(1200)
        assert cutv(start()), start()

        # 4: picked up on the cut: it stays on it while the finger is within the zone.
        s = drag(start(), slow(start(), P(8), 6), 100)
        print(s)
        assert cutv(start()), f"left the cut inside its zone: {start()}"
        for k in range(10, 21, 2): move_px(k)
        assert start() > CUT + .1, f"didn't leave the cut past its zone: {start()}"
        pg.mouse.up()
        pg.wait_for_timeout(1200)

        # 6: the magnet off: no snapping while dragging.
        assert pg.evaluate("document.getElementById('magnetBtn').classList.contains('on')"), "the magnet isn't on by default"
        pg.click("#magnetBtn")
        pg.wait_for_timeout(200)
        note = pg.evaluate("(n => n.classList.contains('on') ? n.textContent : '')(document.getElementById('magNote'))")
        assert note == "Snapping off", f"no note: {note!r}"
        pg.wait_for_timeout(1700)
        assert not pg.evaluate("document.getElementById('magNote').classList.contains('on')"), "the note stayed"
        pg.reload()
        pg.wait_for_timeout(3500)
        if not pg.locator("#dpanel").is_hidden():
            pg.click('#modeseg [data-mode="timeline"]')
            pg.wait_for_timeout(1200)
        pg.wait_for_timeout(1500)
        assert not pg.evaluate("document.getElementById('magnetBtn').classList.contains('on')"), "off wasn't kept on this device"
        hs, he = pg.locator("#hStart").bounding_box(), pg.locator("#hEnd").bounding_box()
        v0 = start()
        pps = (he["x"] - hs["x"]) / (round(float(pg.get_attribute("#hEnd", "aria-valuenow")), 3) - v0)
        P = lambda px: CUT + px / pps
        s = drag(v0, slow(v0, P(-6), 10) + slow(P(-6), P(6), 12), 80)
        assert not any(x== "Cut" for _, x in s), f"snapped with the magnet off: {s}"
        assert abs(start() - P(6)) < .06, f"didn't follow the finger with the magnet off: {start()}"
        pg.mouse.up()
        pg.wait_for_timeout(800)
        pg.click("#magnetBtn")                     # back on, for the rest
        pg.wait_for_timeout(200)

        # 8: a wobble at the zone's edge: one catch (one flash), and never a buzz.
        pg.evaluate("""() => { window.__bz = 0; window.__fl = 0;
          Object.defineProperty(Navigator.prototype, 'vibrate', {configurable: true, value: () => { window.__bz++; return true; }});
          new MutationObserver(ms => ms.forEach(m => m.addedNodes.forEach(n => { if (n.classList && n.classList.contains('snapflash')) window.__fl++; })))
            .observe(document.getElementById('tl'), {childList: true}); }""")
        v0 = start()
        hs, he = pg.locator("#hStart").bounding_box(), pg.locator("#hEnd").bounding_box()
        pps = (he["x"] - hs["x"]) / (round(float(pg.get_attribute("#hEnd", "aria-valuenow")), 3) - v0)
        P = lambda px: CUT + px / pps
        drag(v0, slow(v0, P(-11), 12), 60)
        seen = []
        for k in range(12):
            move_px(-9 if k % 2 else -15)
            move_px(-11 if k % 2 else -14)
            seen.append(bub())
        bz, fl = pg.evaluate("[window.__bz, window.__fl]")
        pg.mouse.up()
        pg.wait_for_timeout(1200)
        print("wobble:", bz, fl, set(seen))
        assert bz == 0 and fl == 1, f"a wobble at the zone's edge buzzed {bz} times, flashed {fl}"
        assert all(x== "Cut" for x in seen), f"the bubble flipped: {seen}"

        # 7: a 30 s clip in the whole-clip view snaps live.
        pg.goto(f"{URL}/#/clip/now/55?range=60-90")
        pg.reload()
        pg.wait_for_timeout(3500)
        if not pg.locator("#dpanel").is_hidden():
            pg.click('#modeseg [data-mode="timeline"]')
            pg.wait_for_timeout(1200)
        pg.wait_for_timeout(2500)
        hs, he = pg.locator("#hStart").bounding_box(), pg.locator("#hEnd").bounding_box()
        pps = (he["x"] - hs["x"]) / 30.0
        y = hs["y"] + hs["height"] / 2
        s = drag(60, slow(60, 69.85, 25), 60)
        pg.mouse.up()
        pg.wait_for_timeout(1200)
        print("30 s clip:", s[-3:])
        assert s[-1][1]== "Cut", f"no live snapping on a 30 s clip: {s[-4:]}"

        # 9: a 40 s clip: the middle's cut snaps live; hold-to-zoom while caught keeps the cut.
        pg.goto(f"{URL}/#/clip/now/55?range=60-100")
        pg.reload()
        pg.wait_for_timeout(3500)
        if not pg.locator("#dpanel").is_hidden():
            pg.click('#modeseg [data-mode="timeline"]')
            pg.wait_for_timeout(1200)
        pg.wait_for_timeout(4000)                  # the settle's scans, the window's middle too
        hs, he = pg.locator("#hStart").bounding_box(), pg.locator("#hEnd").bounding_box()
        pps = (he["x"] - hs["x"]) / 40.0
        y = hs["y"] + hs["height"] / 2
        # Hold-to-zoom while caught on the 70 s cut with the finger 15 px off it.
        s = drag(60, slow(60, 70, 20), 40)
        assert s[-1][1]== "Cut", f"not on the 70 s cut: {s[-3:]}"
        x70 = G["x0"] + (70 - 60) * pps
        for k in range(1, 16):                    # off the cut by 15 px, still caught (< 18)
            pg.mouse.move(x70 - k, y)
            pg.wait_for_timeout(30)
        v = start()
        assert abs(v - (70 - .3 / 24)) < .01, f"let go inside 18 px: {v}"
        pg.wait_for_timeout(900)                   # held still: zooms in
        hz = pg.evaluate("async () => !!(await import('/js/clip/clip.js')).st.hz")
        pg.mouse.move(x70 - 16, y)
        pg.wait_for_timeout(100)
        print("hold-to-zoom while caught:", hz, start())
        assert hz and abs(start() - v) < .01, f"the edge jumped off the cut after the zoom: hz={hz} {start()}"
        pg.mouse.up()
        pg.wait_for_timeout(2500)
        # The cut in the middle (82 s, outside both edges' scans) snaps live.
        v = start()
        hs, he = pg.locator("#hStart").bounding_box(), pg.locator("#hEnd").bounding_box()
        pps = (he["x"] - hs["x"]) / (100 - v)
        s = drag(v, slow(v, 82.4, 30), 40)
        pg.mouse.up()
        pg.wait_for_timeout(1500)
        print("40 s clip, the middle's cut:", start())
        assert abs(start() - (82 - .3 / 24)) < .01, f"the cut in a 40 s clip's middle didn't snap: {start()} {s[-3:]}"

        # 10: a fast sweep across cuts lights nothing; slowing onto one catches once.
        pg.goto(f"{URL}/#/clip/now/55?range=60-90")
        pg.reload()
        pg.wait_for_timeout(3500)
        if not pg.locator("#dpanel").is_hidden():
            pg.click('#modeseg [data-mode="timeline"]')
            pg.wait_for_timeout(1200)
        pg.wait_for_timeout(3000)
        hs, he = pg.locator("#hStart").bounding_box(), pg.locator("#hEnd").bounding_box()
        pps = (he["x"] - hs["x"]) / 30.0
        y = hs["y"] + hs["height"] / 2
        pg.evaluate("""() => { window.__bz = 0; window.__fl = 0;
          Object.defineProperty(Navigator.prototype, 'vibrate', {configurable: true, value: () => { window.__bz++; return true; }});
          new MutationObserver(ms => ms.forEach(m => m.addedNodes.forEach(n => { if (n.classList && n.classList.contains('snapflash')) window.__fl++; })))
            .observe(document.getElementById('tl'), {childList: true}); }""")
        ve = round(float(pg.get_attribute("#hEnd", "aria-valuenow")), 3)
        he = pg.locator("#hEnd").bounding_box()
        ex = he["x"] + he["width"] / 2
        pg.mouse.move(ex, y)
        pg.mouse.down()
        pg.mouse.move(ex - (ve - 66) * pps, y, steps=8)    # fast (~20 px a frame), across the 82 and 70 s cuts
        # (no pause: held still 0.3 s a long clip's bar would zoom)
        fast = pg.evaluate("[window.__bz, window.__fl]")
        x66 = ex - (ve - 66) * pps
        pg.mouse.move(x66 + 2.2 * pps, y)          # back to 68.2 s, between points
        bz0 = pg.evaluate("[window.__bz, window.__fl]")
        for k in range(1, 20):                    # then slowly onto the 70 s cut
            pg.mouse.move(x66 + 2.2 * pps + k * (1.8 * pps) / 19, y)
            pg.wait_for_timeout(40)
        slow_ = [a - b for a, b in zip(pg.evaluate("[window.__bz, window.__fl]"), bz0)]
        pg.mouse.up()
        pg.wait_for_timeout(1500)
        print("fast sweep:", fast, "then slow onto a cut:", slow_)
        # A flick that stops dead 3 px from the 70 s cut: held still it catches, once, and stays on lift.
        pg.mouse.up()
        pg.wait_for_timeout(1200)
        pg.focus("#hEnd")
        for _ in range(4):
            pg.keyboard.press("ArrowRight")           # off the cut, 4 s on
        pg.wait_for_timeout(1500)
        pg.evaluate("() => { window.__bz = 0; window.__fl = 0; }")
        ve = round(float(pg.get_attribute("#hEnd", "aria-valuenow")), 3)
        hs, he_ = pg.locator("#hStart").bounding_box(), pg.locator("#hEnd").bounding_box()
        pps = (he_["x"] - hs["x"]) / (ve - round(float(pg.get_attribute("#hStart", "aria-valuenow")), 3))
        he = pg.locator("#hEnd").bounding_box()
        ex = he["x"] + he["width"] / 2
        pg.mouse.move(ex, y)
        pg.mouse.down()
        pg.mouse.move(ex - (ve - 70) * pps + 3, y, steps=4)        # fast, stopping 3 px past the cut
        pg.wait_for_timeout(500)
        held = round(float(pg.get_attribute("#hEnd", "aria-valuenow")), 3)
        pg.mouse.up()
        pg.wait_for_timeout(1200)
        lifted, (bz, fl) = round(float(pg.get_attribute("#hEnd", "aria-valuenow")), 3), pg.evaluate("[window.__bz, window.__fl]")
        print("flick and stop:", held, lifted, bz, fl)
        assert abs(held - (70 - .5 / 24)) < .002 and abs(lifted - held) < .002 and bz == 0 and fl == 1, f"a flick stopped by a cut didn't catch once: {held} {lifted} buzz {bz} flash {fl}"
        assert fast == [0, 0], f"a fast sweep caught points: {fast}"
        assert slow_ == [0, 1], f"slowing onto a cut didn't catch once: {slow_}"

        # 5: a 200 s clip, the whole clip on the bar (zoomed out past 5 s per 12 px, the live cutoff).
        pg.goto(f"{URL}/#/clip/now/55?range=60-260")
        pg.reload()
        pg.wait_for_timeout(3500)
        if not pg.locator("#dpanel").is_hidden():
            pg.click('#modeseg [data-mode="timeline"]')
            pg.wait_for_timeout(1200)
        pg.wait_for_timeout(2500)
        hs, he = pg.locator("#hStart").bounding_box(), pg.locator("#hEnd").bounding_box()
        pps = (he["x"] - hs["x"]) / 200.0
        y = hs["y"] + hs["height"] / 2
        drag(60, [62, 65, 68, 69.4], 30)          # rough move, let go 0.6 s short of the cut
        pg.mouse.up()
        pg.wait_for_timeout(2500)
        print("rough move:", start())
        assert abs(start() - (70 - .3 / 24)) < .01, f"rough move didn't snap to the cut: {start()}"
        # (A small adjustment, which lands where let go, can't be checked here: at a zoom this far
        # out, a move under 1.5 s is under the 4 px that counts as a drag at all.)
        # The magnet off: no snap on release either.
        pg.click("#magnetBtn")
        pg.wait_for_timeout(200)
        v = start()
        drag(v, [v - 2, v - 5, v - 8, 61.4], 30)   # rough move back, let go 0.4 s past the 61 s cut
        pg.mouse.up()
        pg.wait_for_timeout(2500)
        print("rough move, magnet off:", start())
        assert abs(start() - 61) > .2, f"snapped on release with the magnet off: {start()}"
        pg.click("#magnetBtn")
        b.close()
    assert not errs, errs
    print("ok")


if __name__ == "__main__":
    main()
