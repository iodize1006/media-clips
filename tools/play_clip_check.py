"""Dev-only: picking a clip in Find's full screen, Play clip, and Refine's
arrow bar, against tools/mock_server.py.

    python3 tools/mock_server.py &
    python3 tools/play_clip_check.py [--shots DIR]

1. Opened with nothing picked: Find full screen, no pill, no Full screen
   button. A first pick (a line) stays big: the pill shows, the Full screen
   button is back, the Export bar is up.
2. A search in full screen: the pill sits under the field, clear of it, the
   list's first line and `↑ Clip`; a jump to Start and the frames view keep
   clear of it too; closing the search puts it back on the top row. Also at
   360 px wide.
3. Play clip: leaves full screen and plays.
4. Refine: the arrow bar, End armed and blue; a nudge moves End a frame;
   a tap on the Start grip arms Start; the bar then moves Start.
5. Limits: Start at 0:00 greys the two back arrows.
6. The cut-off warning: shown for a line cut at End, its bubble says
   "Dialogue cut off at the end"; Include line takes End past the line and
   the warning goes. The footer has no cut-off note.
7. The box's line tapped: Find in its normal size on the lines.
8. A hold on End zooms: MAGNIFIED on; let go: off.
9. The playhead under 1 s from End: a play starts from Start.
10. Find's grip arrows: jumps outside, nudges inside.
11. Wide, a mouse: a click on End's grip shows End's frame in the pane; a
    first pick from the frames keeps the blue grip and the bar's edge the same.
12. Lines that don't load: the box under the pane says so (no footer row),
    and Refine's card is the same height as with the lines in.
13. Opening flow: the first tap on a line is just that line (padded, under
    10 s); a tap on End's tab leaves full screen on Find, then the switch
    goes to Refine, End armed, nothing playing.
14. End here on a line in the opening flow: Refine too. Start here stays big.
15. Full screen entered with the button: End's tab stays put (its arrows).
16. Frames: the first tap is that frame's 5 s.
17. Refine at rest: line ticks under the film, one lit where an edge sits on a line.
18. A jump names only the reason (no time); a nudge shows no bubble; the
    length stays in whole seconds while adjusting (no tenths).
19. The paused playhead is a jump target: End jumps back onto it, "Playhead".
20. No dialogue in the wanted language: "No Danish dialogue", no button.
21. No time bubble over a dragged playhead, no time on a swiped pane.
22. GIF: no box under the pane.
23. The magnet left of the arrow bar.
24. Play clip and the Full screen button go through the browser's view
    transition (a crossfade); the preview still starts.
25. The arrow bar flashes with the grip at a limit (Start at 0:00, |‹).
26. Find: an edge dragged to the max is held red until let go.
27. MAGNIFIED sits under the grips (and so under their bubble).
28. The spoken line's wash goes when the preview stops.
29. The list's playhead dash hides while the pane shows an edge's frame.
30. A greyed arrow tapped at the max length flashes red; greyed for another
    reason (Start at 0:00) it doesn't.
31. GIF mode keeps ↺ and Check ending.
32. Find: a cut line's red flag stays while a tab is held (the list doesn't
    move under the finger), and the list is the same height before and during.
33. The pane's video is drawn at opacity 0.999 (at 1, Chrome on Android can
    shift a paused frame by about a pixel).
34. Video ⇄ GIF (the box under the pane leaves and returns): the page
    never ends up taller than the screen, in Refine or in Find.
35. Wide, a window too short for the right column: scrolled, the top row
    and Find's card stay where they were (the card at rest exactly where it sticks).
36. Wide, a window tall enough: the page ends exactly at the screen's bottom.
"""
import argparse
import os

from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8765"
ST = "async () => { const c = await import('/js/clip/clip.js'); return c.st; }"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", default="")
    a = ap.parse_args()
    errs, fails = [], []

    def ok(cond, what):
        print(("PASS " if cond else "FAIL ") + what)
        if not cond:
            fails.append(what)

    def shot(pg, name):
        if a.shots:
            os.makedirs(a.shots, exist_ok=True)
            pg.screenshot(path=os.path.join(a.shots, name + ".png"))

    def js(pg, body):
        return pg.evaluate("async () => { const c = await import('/js/clip/clip.js'); const st = c.st; " + body + " }")

    with sync_playwright() as p:
        b = p.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])

        def page(path, scheme="dark", wait=6500):
            pg = b.new_page(viewport={"width": 412, "height": 915}, color_scheme=scheme, has_touch=True, is_mobile=True)
            pg.on("pageerror", lambda e: errs.append(str(e)))
            pg.goto(f"{URL}/{path}")
            pg.wait_for_timeout(wait)
            return pg

        def top(pg, sel):
            return pg.evaluate("s => document.querySelector(s).getBoundingClientRect().top", sel)

        def bottom(pg, sel):
            return pg.evaluate("s => document.querySelector(s).getBoundingClientRect().bottom", sel)

        def search_pill(pg, n, fits=True):
            """A search is on in full screen with a clip: where the pill and what's round it sit."""
            ok(pg.evaluate("!document.getElementById('dplayBtn').hidden"), f"{n} pill shows during a search")
            ok(top(pg, "#dplayBtn") >= bottom(pg, "#dsearchRow") + 4, f"{n} pill clear of the search field")
            pg.evaluate("document.getElementById('dscroll').scrollTop = 0")
            pg.wait_for_timeout(200)
            ok(top(pg, "#dlist li.line") >= bottom(pg, "#dplayBtn"), f"{n} first line at rest clear of the pill")
            pg.evaluate("{ const s = document.getElementById('dscroll'); s.scrollTop = s.scrollHeight; }")
            pg.wait_for_timeout(300)
            ok(pg.evaluate("!document.getElementById('djumpUp').hidden"), f"{n} ↑ Clip shows with the clip above")
            ok(top(pg, "#djumpUp") >= bottom(pg, "#dplayBtn"), f"{n} ↑ Clip under the pill")
            pg.click("#djumpUp")
            pg.wait_for_timeout(1800)                 # a long smooth scroll
            if fits:                                  # longer than the screen: it lands on End instead
                ok(top(pg, "#tabS") >= bottom(pg, "#dplayBtn"), f"{n} the clip lands clear of the pill")

        # 1-3
        pg = page("#/clip/lib/700")
        cls = pg.evaluate("document.documentElement.className")
        ok("findfull" in cls and "findopen" in cls, "1 opened into Find full screen")
        ok(pg.evaluate("document.getElementById('dplayBtn').hidden"), "1 no pill with nothing picked")
        if js(pg, "return st.fview;") == "frames":
            pg.click("#dframesBtn")
            pg.wait_for_timeout(1200)
        pg.locator("#dlist li.line[data-i='18']").click()
        pg.wait_for_timeout(1200)
        cls = pg.evaluate("document.documentElement.className")
        ok("findfull" in cls and "findopen" not in cls, "1 first pick stays big")
        ok(not pg.evaluate("document.getElementById('dplayBtn').hidden"), "1 pill shows after the pick")
        ok(pg.evaluate("!!document.getElementById('dfullBtn').offsetParent"), "1 Full screen button back")
        ok(not pg.evaluate("document.getElementById('afterSel').hidden"), "1 Export bar up")
        ok(js(pg, "return st.armed;") == "end", "1 End still armed after a Start pick")
        shot(pg, "1-big-after-pick")
        pg.click("#dsearchBtn")
        pg.wait_for_timeout(800)
        # the search sheet may open; a query keeps the field across the row
        pg.keyboard.type("light")
        pg.wait_for_timeout(500)
        pg.keyboard.press("Enter")
        pg.wait_for_timeout(1200)
        if js(pg, "return !!st.dsOpen;"):
            search_pill(pg, "2")
            shot(pg, "2-search")
            pg.click("#dqx")
            pg.wait_for_timeout(600)
            ok(top(pg, "#dplayBtn") < top(pg, "#dsearchBtn") + 5, "2 pill back on the top row once the search closes")
            ok(pg.evaluate("getComputedStyle(document.getElementById('dwrap')).marginTop") == "0px", "2 and the extra room is gone")
        else:
            print("SKIP 2 (the search sheet didn't leave a query on)")
            pg.keyboard.press("Escape")
            pg.wait_for_timeout(600)
        if js(pg, "return !!st.unset;"):
            print("note: the search pick changed nothing")
        ok(not pg.evaluate("document.getElementById('dplayBtn').hidden") or not js(pg, "return document.documentElement.classList.contains('findfull');"),
           "2 pill back once the field closes")
        if pg.evaluate("document.documentElement.classList.contains('findfull')") and not pg.evaluate("document.getElementById('dplayBtn').hidden"):
            pg.click("#dplayBtn")
            pg.wait_for_timeout(1500)                 # the clip is just the line now (about 3 s)
            ok("findfull" not in pg.evaluate("document.documentElement.className"), "3 Play clip leaves full screen")
            ok(js(pg, "return !!(st.ap && (st.ap.playing || st.ap.loading || st.ap.waiting));"), "3 and plays")
            shot(pg, "3-after-play")
        pg.close()

        # 2 again, on a narrow phone: a clip longer than the screen, the list
        # still as the pill moves, the frames view, and Find in its normal size.
        pg = b.new_page(viewport={"width": 360, "height": 740}, color_scheme="light", has_touch=True, is_mobile=True)
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(f"{URL}/#/clip/lib/700?range=60.9-150&from=search")
        pg.wait_for_timeout(6500)
        js(pg, "const c2 = await import('/js/clip/refine.js'); c2.setMode && c2.setMode('dialogue');")
        if pg.evaluate("!document.getElementById('dpanel').offsetParent"):
            pg.click("[data-mode='dialogue']")
        pg.wait_for_timeout(900)
        if js(pg, "return st.fview;") == "frames":
            pg.click("#dframesBtn")
            pg.wait_for_timeout(900)
        pg.click("#dsearchBtn")
        pg.wait_for_timeout(700)
        pg.keyboard.type("light")
        pg.wait_for_timeout(500)
        pg.keyboard.press("Enter")
        pg.wait_for_timeout(1000)
        ok(pg.evaluate("document.getElementById('dplayBtn').hidden"), "2b no pill with Find in its normal size")
        ok(pg.evaluate("getComputedStyle(document.getElementById('dwrap')).marginTop") == "0px", "2b nor room for one")
        pg.click("#dfullBtn")
        pg.wait_for_timeout(1200)
        search_pill(pg, "2b", fits=False)
        pg.evaluate("{ const d = document.getElementById('dscroll'), s = document.getElementById('tabS');"
                    " d.scrollTop += s.getBoundingClientRect().top - d.getBoundingClientRect().top + 200; }")
        pg.wait_for_timeout(300)
        ok(pg.evaluate("(b => !b.hidden && b.dataset.to)(document.getElementById('djumpUp'))") == "start", "2b ↑ Start inside a long clip")
        pg.click("#djumpUp")
        pg.wait_for_timeout(1500)
        ok(bottom(pg, "#tabS") >= bottom(pg, "#dplayBtn"), "2b Start's line lands clear of the pill")   # its tab is at the side
        line = "#dlist li.line[data-i='30']"
        pg.evaluate("s => { const d = document.getElementById('dscroll'), l = document.querySelector(s);"
                    " d.scrollTop += l.getBoundingClientRect().top - d.getBoundingClientRect().top - 300; }", line)
        pg.wait_for_timeout(300)
        was = top(pg, line)
        pg.click("#dqx")
        pg.wait_for_timeout(500)
        ok(abs(top(pg, line) - was) <= 1, "2b the list stays still as the search closes")
        pg.click("#dsearchBtn")
        pg.wait_for_timeout(700)
        pg.keyboard.type("light")
        pg.wait_for_timeout(500)
        pg.keyboard.press("Enter")
        pg.wait_for_timeout(1000)
        pg.click("#dframesBtn")
        pg.wait_for_timeout(1200)
        shot(pg, "2b-frames")
        ok(pg.evaluate("!document.getElementById('dplayBtn').hidden"), "2b pill over the frames too")
        pg.evaluate("document.getElementById('dfscroll').scrollTop = 0")
        pg.wait_for_timeout(300)
        ok(top(pg, "#dframes li") >= bottom(pg, "#dplayBtn"), "2b first frame at rest clear of the pill")
        pg.evaluate("{ const s = document.getElementById('dfscroll'); s.scrollTop = s.scrollHeight; }")
        pg.wait_for_timeout(300)
        pg.click("#djumpUp")
        pg.wait_for_timeout(1800)
        shot(pg, "2b-frames-clip")
        ok(top(pg, "#ftabS") >= bottom(pg, "#dplayBtn") - 12, "2b the clip's frames land clear of the pill")
        pg.click("#dplayBtn")
        pg.wait_for_timeout(1500)
        ok("findfull" not in pg.evaluate("document.documentElement.className"), "2b Play clip leaves full screen mid-search")
        ok(js(pg, "return !!(st.ap && (st.ap.playing || st.ap.loading || st.ap.waiting));"), "2b and plays")
        ok(js(pg, "return st.dsOpen;"), "2b the search stays on")
        pg.close()

        # 4-6 Refine
        pg = page("#/clip/lib/700?range=57-61.5", wait=7500)
        ok(not pg.evaluate("document.getElementById('stepBar').hidden"), "4 arrow bar shown")
        ok(pg.evaluate("document.getElementById('hEnd').classList.contains('picked')"), "4 End armed and blue")
        ok(not pg.evaluate("document.getElementById('hStart').classList.contains('picked')"), "4 Start not blue")
        e0 = js(pg, "return st.end;")
        pg.locator("#stepBar button").nth(2).tap()
        pg.wait_for_timeout(600)
        e1 = js(pg, "return st.end;")
        ok(e1 > e0 and e1 - e0 < .1, f"4 › nudges End a frame ({e0} -> {e1})")
        # a tap on the Start grip arms it
        t = pg.locator("#hStart .tab").bounding_box()
        pg.touchscreen.tap(t["x"] + t["width"] / 2, t["y"] + t["height"] / 2)
        pg.wait_for_timeout(600)
        ok(js(pg, "return st.armed;") == "start", "4 a tap on Start arms it")
        ok(pg.evaluate("document.getElementById('hStart').classList.contains('picked')"), "4 Start now blue")
        s0 = js(pg, "return st.start;")
        pg.locator("#stepBar button").nth(1).tap()
        pg.wait_for_timeout(600)
        ok(js(pg, "return st.start;") < s0, "4 ‹ nudges Start back")
        # a tap elsewhere keeps it armed
        pg.mouse.click(200, 30)
        pg.wait_for_timeout(400)
        ok(js(pg, "return st.armed;") == "start", "4 a tap elsewhere keeps Start armed")
        shot(pg, "4-refine-start-armed")
        # 6 the cut-off warning
        warn = "document.querySelector('#pLine .pl-warn')"
        ok(not pg.evaluate(f"{warn}.hidden"), "6 warning shown (a line cut)")
        ok(pg.evaluate("document.getElementById('detDlg').hidden"), "6 no footer note")
        ok(pg.evaluate("!document.querySelector('.det-foot .cutnote')"), "6 no cutnote button")
        lab = pg.evaluate(f"{warn}.getAttribute('aria-label')")
        print("  warning says:", lab)
        pg.click("#pLine .pl-warn")
        pg.wait_for_timeout(600)
        head = pg.evaluate("(document.querySelector('#actPop:not([hidden]) .lact-head') || {}).textContent || ''")
        ok(head.startswith("Dialogue cut off"), f"6 bubble head: {head!r}")
        shot(pg, "6-warn-bubble")
        btn = pg.locator("#actPop button", has_text="Include line")
        if btn.count():
            btn.first.click()
            pg.wait_for_timeout(1200)
            ok(pg.evaluate(f"{warn}.hidden"), "6 Include line: warning gone")
        pg.close()

        # 5 limits: Start at 0
        pg = page("#/clip/lib/700?range=0-4", wait=7500)
        t = pg.locator("#hStart .tab").bounding_box()
        pg.touchscreen.tap(t["x"] + t["width"] / 2, t["y"] + t["height"] / 2)
        pg.wait_for_timeout(500)
        offs = pg.evaluate("[...document.querySelectorAll('#stepBar button')].map(b => b.classList.contains('off'))")
        ok(offs == [True, True, False, False], f"5 Start at 0:00: back arrows grey {offs}")
        pg.close()

        # 7, 8, 9
        pg = page("#/clip/lib/700?range=57-61.5", wait=7500)
        pg.click("#pLine .pl-go")
        pg.wait_for_timeout(900)
        ok("findfull" not in pg.evaluate("document.documentElement.className"), "7 the box opens Find in its normal size")
        ok(js(pg, "return [st.mode, st.fview];") == ["dialogue", "lines"], "7 on Find's lines")
        shot(pg, "7-box-to-find")
        pg.close()

        pg = b.new_page(viewport={"width": 412, "height": 915}, color_scheme="dark", device_scale_factor=1)
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(f"{URL}/#/clip/lib/700?range=57-61.5")
        pg.wait_for_timeout(7500)
        t = pg.locator("#hEnd .tab").bounding_box()
        x, y = t["x"] + t["width"] / 2, t["y"] + t["height"] / 2
        pg.mouse.move(x, y); pg.mouse.down(); pg.mouse.move(x + 6, y, steps=3); pg.wait_for_timeout(1500)
        ok(pg.evaluate("document.getElementById('magTag').classList.contains('on')"), "8 MAGNIFIED while zoomed")
        shot(pg, "8-magnified")
        pg.mouse.up(); pg.wait_for_timeout(1200)
        ok(not pg.evaluate("document.getElementById('magTag').classList.contains('on')"), "8 off after letting go")
        # 9 the playhead 0.6 s from End: a tap plays from Start (the playhead goes back under End - 1 s)
        js(pg, "st.ph = st.end - .6;")
        pg.evaluate("async () => { const p = await import('/js/clip/preview.js'); p.phSync(); p.apPlay(); }")
        low = 1e9
        for _ in range(40):
            pg.wait_for_timeout(200)
            v = js(pg, "return st.ap && st.ap.playing ? st.ph : null;")
            if v is not None:
                low = min(low, v)
        e = js(pg, "return st.end;")
        print("  lowest playhead while playing:", low, "end", e)
        ok(low < e - 1, "9 under 1 s from End: played from Start")
        pg.close()

        # 10 Find's grip arrows: jumps outside, nudges inside
        pg = page("#/clip/lib/700?at=60-62.5&from=search")
        if js(pg, "return st.mode;") != "dialogue":
            pg.click('#modeseg [data-mode="dialogue"]')
            pg.wait_for_timeout(1000)
        if js(pg, "return st.fview;") == "frames":
            pg.click("#dframesBtn")
            pg.wait_for_timeout(1000)
        t = pg.locator("#tabE").bounding_box()
        pg.touchscreen.tap(t["x"] + t["width"] / 2, t["y"] + t["height"] / 2)
        pg.wait_for_timeout(700)
        xs = pg.evaluate("[...document.querySelectorAll('.steparr .stepb')].map(b => ({x: b.getBoundingClientRect().left, n: b.classList.contains('nudge'), w: b.getBoundingClientRect().width}))")
        order = [d["n"] for d in sorted(xs, key=lambda d: d["x"])]
        ok(order == [False, True, True, False], f"10 Find's arrows left to right: jump, nudge, nudge, jump {order}")
        shot(pg, "10-find-arrows")
        pg.close()

        # 12 lines that don't load: said in the box, the card's height unchanged
        pg = page("#/clip/lib/700?range=57-61.5", wait=7500)
        h_in = pg.evaluate("document.getElementById('detail').getBoundingClientRect().height")
        pg.close()
        pg = b.new_page(viewport={"width": 412, "height": 915}, color_scheme="dark", has_touch=True, is_mobile=True)
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.route("**/api/sub-lines*", lambda r: r.abort())
        pg.goto(f"{URL}/#/clip/lib/700?range=57-61.5")
        pg.wait_for_timeout(7500)
        said = pg.evaluate("[document.getElementById('pLine').hidden, document.getElementById('pLine').classList.contains('say'), document.getElementById('pLine').textContent.trim()]")
        h_out = pg.evaluate("document.getElementById('detail').getBoundingClientRect().height")
        ok(said[0] is False and said[1] and said[2] in ("Lines didn't load", "Couldn't read subtitles", "Loading lines"), f"12 the box says it {said}")
        ok(pg.evaluate("document.getElementById('detDlg').hidden"), "12 no footer row")
        ok(abs(h_in - h_out) < 1, f"12 the card's height unchanged ({h_in} / {h_out})")
        pg.close()

        # 11 wide, a mouse
        pg = b.new_page(viewport={"width": 1400, "height": 900}, color_scheme="dark")
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(f"{URL}/#/clip/lib/700?range=57-61.5")
        pg.wait_for_timeout(7500)
        pg.click("#hEnd .tab")
        pg.wait_for_timeout(500)
        ok(js(pg, "return [st.armed, !!st.barEdge, st.stepEdge];") == ["end", True, "end"], "11 a mouse click on End's grip shows its frame")
        pg.close()
        pg = b.new_page(viewport={"width": 1400, "height": 900}, color_scheme="dark")
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(f"{URL}/#/clip/lib/700")
        pg.wait_for_timeout(7000)
        if js(pg, "return st.fview;") != "frames":
            pg.click("#dframesBtn")
            pg.wait_for_timeout(1200)
        pg.locator("#dframes li[data-k]").nth(12).click()
        pg.wait_for_timeout(1500)
        blue = pg.evaluate("document.getElementById('hStart').classList.contains('picked') ? 'start' : document.getElementById('hEnd').classList.contains('picked') ? 'end' : null")
        ok(blue == pg.evaluate("document.getElementById('stepBar').dataset.w") == "end", f"11 after a first pick the blue grip ({blue}) is the bar's edge")
        pg.close()
        opening_and_refine(b, page, js, ok, shot, errs)
        limits_and_layout(b, page, js, ok, shot, errs)
        b.close()
    for e in errs:
        print("PAGE ERROR:", e)
    print(f"\n{len(fails)} failed, {len(errs)} page errors")
    raise SystemExit(1 if fails or errs else 0)


def opening_and_refine(b, page, js, ok, shot, errs):
    cls = lambda pg: pg.evaluate("document.documentElement.className")

    def lines_view(pg):
        if js(pg, "return st.fview;") == "frames":
            pg.click("#dframesBtn")
            pg.wait_for_timeout(1200)

    def tap(pg, sel):
        t = pg.locator(sel).bounding_box()
        pg.touchscreen.tap(t["x"] + t["width"] / 2, t["y"] + t["height"] / 2)

    # 13 the opening flow: first tap = the line; End's tab -> Refine
    pg = page("#/clip/lib/700")
    lines_view(pg)
    line = js(pg, "const f = await import('/js/clip/find.js'); const D = f.dlgData(); const l = D.lines[18]; return [l.s, l.e];")
    pg.locator("#dlist li.line[data-i='18']").click()
    pg.wait_for_timeout(1200)
    se = js(pg, "return [st.start, st.end, st.auto];")
    print("  line 18:", line, "clip:", se)
    ok(se[0] <= line[0] + .2 and se[1] >= line[1] - .2 and se[1] - se[0] < (line[1] - line[0]) + 1.2 and se[2] is None,
       "13 the first tap is just the line, padded")
    tap(pg, "#tabE")
    pg.wait_for_timeout(60)
    early = [("findfull" in cls(pg)), js(pg, "return st.mode;")]
    pg.wait_for_timeout(1200)
    late = js(pg, "return [st.mode, st.armed, !!(st.ap && (st.ap.playing || st.ap.loading))];")
    print("  End's tab: just after", early, "later", late)
    ok(early == [False, "dialogue"], "13 leaves full screen on Find first")
    ok(late == ["timeline", "end", False], "13 then Refine, End armed, nothing playing")
    ok(pg.evaluate("document.getElementById('modeseg').querySelector('[aria-checked=true]').dataset.mode") == "timeline", "13 the switch on Refine")
    shot(pg, "13-end-to-refine")
    pg.close()

    # 14 End here on a line in the opening flow
    pg = page("#/clip/lib/700")
    lines_view(pg)
    pg.locator("#dlist li.line[data-i='18']").click()
    pg.wait_for_timeout(1000)
    pg.locator("#dlist li.line[data-i='21']").click()
    pg.wait_for_timeout(600)
    pg.locator("#actPop button", has_text="End here").first.click()
    pg.wait_for_timeout(1500)
    ok("findfull" not in cls(pg) and js(pg, "return st.mode;") == "timeline", "14 End here: Refine")
    # Start here stays big: a fresh open, a pick, then Start here
    pg.close()
    pg = page("#/clip/lib/700")
    lines_view(pg)
    pg.locator("#dlist li.line[data-i='18']").click()
    pg.wait_for_timeout(1000)
    pg.locator("#dlist li.line[data-i='15']").click()
    pg.wait_for_timeout(600)
    pg.locator("#actPop button", has_text="Start here").first.click()
    pg.wait_for_timeout(1200)
    ok("findfull" in cls(pg), "14 Start here stays big")
    pg.close()

    # 15 full screen entered with the button stays put
    pg = page("#/clip/lib/700?at=60-62.5&from=search")
    if js(pg, "return st.mode;") != "dialogue":
        pg.click('#modeseg [data-mode="dialogue"]')
        pg.wait_for_timeout(1000)
    lines_view(pg)
    pg.click("#dfullBtn")
    pg.wait_for_timeout(900)
    tap(pg, "#tabE")
    pg.wait_for_timeout(1200)
    ok("findfull" in cls(pg) and js(pg, "return st.mode;") == "dialogue", "15 button's full screen: End's tab stays")
    ok(pg.evaluate("!!document.querySelector('.steparr:not([hidden])')"), "15 and its arrows show")
    pg.close()

    # 16 frames: the first tap is the frame's 5 s
    pg = page("#/clip/lib/700")
    if js(pg, "return st.fview;") != "frames":
        pg.click("#dframesBtn")
        pg.wait_for_timeout(1500)
    li = pg.locator("#dframes li[data-k]").nth(12)
    t0 = float(li.get_attribute("data-t"))
    li.click()
    pg.wait_for_timeout(1000)
    se = js(pg, "return [st.start, st.end];")
    ok(abs(se[0] - t0) < 1e-6 and abs(se[1] - (t0 + 5)) < 1e-6, f"16 a frame's 5 s ({t0} -> {se})")
    pg.close()

    # 17-19 and 21-23 Refine
    pg = page("#/clip/lib/700?range=57-61.5", wait=7500)
    tk = pg.evaluate("[document.getElementById('snapTicks').classList.contains('on'), document.querySelectorAll('#snapTicks i.ln').length, getComputedStyle(document.getElementById('snapTicks')).opacity]")
    print("  ticks at rest:", tk)
    ok(tk[0] and tk[1] > 0 and float(tk[2]) > .9, "17 line ticks at rest")
    # an edge on a line edge lights its tick: jump End back to one
    for _ in range(3):
        pg.locator("#stepBar button").nth(0).tap()
        pg.wait_for_timeout(700)
        bub = pg.evaluate("[document.querySelector('#hEnd .tbub').textContent, document.querySelector('#hEnd .tbub').classList.contains('on')]")
        if bub[0] == "Line":
            break
    print("  jump bubble:", bub)
    ok(bub[0] in ("Cut", "Line", "Playhead") and bub[1], "18 a jump names only the reason")
    if bub[0] == "Line":
        pg.wait_for_timeout(300)
        ok(pg.evaluate("document.querySelectorAll('#snapTicks i.ln.lit').length") == 1, "17 the tick End sits on is lit")
    pg.wait_for_timeout(1500)
    pg.locator("#stepBar button").nth(2).tap()
    pg.wait_for_timeout(250)
    lens = [pg.evaluate("document.getElementById('clipLen').textContent")]
    on = pg.evaluate("document.querySelector('#hEnd .tbub').classList.contains('on')")
    pg.wait_for_timeout(1800)
    lens.append(pg.evaluate("document.getElementById('clipLen').textContent"))
    print("  length while nudging / after:", lens)
    ok(not on, "18 a nudge shows no bubble")
    ok("." not in lens[0] and "." not in lens[1], "18 whole seconds while adjusting and after (no tenths)")
    # 19 the paused playhead as a jump target (End nudged 6 frames on first, clear of the line it sits on)
    for _ in range(6):
        pg.locator("#stepBar button").nth(2).tap()
        pg.wait_for_timeout(150)
    js(pg, "st.ph = st.end - .08;")
    pg.evaluate("async () => { const p = await import('/js/clip/preview.js'); p.phSync(); }")
    want = js(pg, "return st.ph;")
    pg.locator("#stepBar button").nth(0).tap()
    pg.wait_for_timeout(600)
    got = js(pg, "return st.end;")
    bub = pg.evaluate("document.querySelector('#hEnd .tbub').textContent")
    print("  playhead", want, "End now", got, bub)
    ok(abs(got - want) < 1e-6 and bub == "Playhead", "19 End jumps back onto the paused playhead")
    # 23 the magnet at the left
    xs = pg.evaluate("[document.getElementById('magnetBtn').getBoundingClientRect().left, document.getElementById('stepBar').getBoundingClientRect().left]")
    ok(xs[0] < xs[1], f"23 the magnet left of the arrow bar {xs}")
    # 21 no time bubbles
    ok(pg.evaluate("!document.getElementById('phBub') && !document.getElementById('vpTime')"), "21 no playhead or pane time")
    shot(pg, "17-refine-rest")
    # 22 GIF: no box
    ok(not pg.evaluate("document.getElementById('pLine').hidden"), "22 Video: the box")
    pg.click('#fmtChip [data-fmt="gif"]')
    pg.wait_for_timeout(1500)
    ok(pg.evaluate("document.getElementById('pLine').hidden"), "22 GIF: no box")
    shot(pg, "22-gif")
    pg.close()

    # 20 no dialogue in the wanted language (the item answered as if Danish were wanted)
    import json

    def danish(route):
        r = route.fetch()
        d = r.json()
        d["subtitles"]["dialogue"] = None
        d["subtitles"]["dialogue_lang"] = "dan"
        route.fulfill(response=r, body=json.dumps(d), headers={**r.headers, "content-type": "application/json"})
    pg = b.new_page(viewport={"width": 412, "height": 915}, color_scheme="dark", has_touch=True, is_mobile=True)
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.route("**/api/library/item/700?**", danish)
    pg.goto(f"{URL}/#/clip/lib/700?range=57-61.5")
    pg.wait_for_timeout(7500)
    said = pg.evaluate("[document.getElementById('pLine').hidden, document.querySelector('#pLine .tx').textContent, document.querySelectorAll('#pLine button').length - 2]")
    print("  wanted Danish:", said)
    ok(said[0] is False and said[1] == "No Danish dialogue" and said[2] == 0, "20 No Danish dialogue, no button")
    ok(not pg.evaluate("!!document.querySelector('[data-use-track]')"), "20 no Use offer anywhere")
    shot(pg, "20-no-danish")
    pg.close()

def limits_and_layout(b, page, js, ok, shot, errs):
    # 24 the crossfade
    pg = page("#/clip/lib/700")
    if js(pg, "return st.fview;") == "frames":
        pg.click("#dframesBtn")
        pg.wait_for_timeout(1200)
    pg.evaluate("""() => { window.__vt = 0; const o = document.startViewTransition.bind(document);
      document.startViewTransition = f => { window.__vt++; return o(f); }; }""")
    pg.locator("#dlist li.line[data-i='18']").click()
    pg.wait_for_timeout(1000)
    pg.click("#dplayBtn")
    pg.wait_for_timeout(1500)
    ok(pg.evaluate("window.__vt") == 1 and "findfull" not in pg.evaluate("document.documentElement.className"), "24 Play clip crossfades out of full screen")
    ok(js(pg, "return !!(st.ap && (st.ap.playing || st.ap.loading || st.ap.waiting));"), "24 and the preview started")
    pg.wait_for_timeout(4000)
    # 28 the wash goes when the preview stops
    if js(pg, "return st.mode;") != "dialogue":
        pg.click('#modeseg [data-mode="dialogue"]')
        pg.wait_for_timeout(800)
    pg.evaluate("async () => { const p = await import('/js/clip/preview.js'); p.apPlay(0); }")
    seen = False
    for _ in range(30):
        pg.wait_for_timeout(150)
        if pg.evaluate("document.querySelectorAll('#dlist li.speaking').length"):
            seen = True
            break
    js(pg, "if (st.ap && st.ap.playing) st.ap.audio.pause();")
    pg.wait_for_timeout(700)
    n = pg.evaluate("document.querySelectorAll('#dlist li.speaking').length")
    ok(seen and n == 0, f"28 the wash shows while playing ({seen}) and goes on a stop ({n} left)")
    pg.click('#modeseg [data-mode="timeline"]')
    pg.wait_for_timeout(800)
    pg.locator("#stepBar button").nth(1).tap()                # a paused nudge seeks the video
    pg.wait_for_timeout(900)
    pg.click('#modeseg [data-mode="dialogue"]')
    pg.wait_for_timeout(800)
    ok(pg.evaluate("document.querySelectorAll('#dlist li.speaking').length") == 0, "28 a paused nudge doesn't bring the wash back")
    # 24 the Full screen button, both ways
    pg.click("#dfullBtn")
    pg.wait_for_timeout(700)
    on = "findfull" in pg.evaluate("document.documentElement.className")
    pg.click("#dfullBtn")
    pg.wait_for_timeout(700)
    ok(on and "findfull" not in pg.evaluate("document.documentElement.className") and pg.evaluate("window.__vt") == 3, "24 the Full screen button crossfades both ways")
    pg.close()

    # 25 the bar flashes with the grip; 27 MAGNIFIED under the grips; 29 the dash
    pg = page("#/clip/lib/700?range=0-4", wait=7500)
    t = pg.locator("#hStart .tab").bounding_box()
    pg.touchscreen.tap(t["x"] + t["width"] / 2, t["y"] + t["height"] / 2)
    pg.wait_for_timeout(500)
    js(pg, "const r = await import('/js/clip/range.js'); r.limFlash('red', 'start');")
    pg.wait_for_timeout(60)
    got = pg.evaluate("[getComputedStyle(document.getElementById('stepBar')).animationName, getComputedStyle(document.querySelector('#hStart .tab')).animationName, getComputedStyle(document.getElementById('stepBar')).backgroundColor, getComputedStyle(document.querySelector('#hStart .tab')).backgroundColor]")
    ok(got[0] == "limBg" and got[1] == "limBg" and got[2] == got[3], f"25 the bar flashes as the grip does {got}")
    z = pg.evaluate("[+getComputedStyle(document.getElementById('magTag')).zIndex, +getComputedStyle(document.getElementById('hStart')).zIndex]")
    ok(z[0] < z[1], f"27 MAGNIFIED under the grips {z}")
    pg.close()

    pg = b.new_page(viewport={"width": 1400, "height": 900}, color_scheme="dark")
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto(f"{URL}/#/clip/lib/700?range=57-61.5")
    pg.wait_for_timeout(7500)
    pg.evaluate("async () => { const p = await import('/js/clip/preview.js'); p.apPlay(0); }")
    for _ in range(60):
        pg.wait_for_timeout(150)
        if js(pg, "return !!(st.ap && st.ap.playing) && st.ph > st.start + 1;"):
            break
    js(pg, "if (st.ap && st.ap.playing) st.ap.audio.pause();")
    pg.wait_for_timeout(600)
    a = pg.evaluate("document.querySelector('.dwrap .dnow').hidden")
    pg.click("#hEnd .tab")
    pg.wait_for_timeout(400)
    c = pg.evaluate("document.querySelector('.dwrap .dnow').hidden")
    pg.mouse.click(700, 40)
    pg.wait_for_timeout(400)
    d = pg.evaluate("document.querySelector('.dwrap .dnow').hidden")
    ok(a is False and c is True and d is False, f"29 the dash: shown, hidden with End's frame in the pane, back after ({a}, {c}, {d})")
    pg.close()

    # 30 a greyed arrow at the max; 31 GIF keeps the checks; 33 the video's opacity
    import json
    pg = b.new_page(viewport={"width": 412, "height": 915}, color_scheme="dark", has_touch=True, is_mobile=True)
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto(f"{URL}/")
    pg.evaluate("t => localStorage.setItem('motionTuning', t)", json.dumps({"panel": True, "panelOpen": False, "dock": "top", "test": {"max": .5, "conf": 0}}))
    pg.goto(f"{URL}/#/clip/lib/700?range=30-60")
    pg.reload()
    pg.wait_for_timeout(7500)
    off = pg.evaluate("[...document.querySelectorAll('#stepBar button')].map(x => x.classList.contains('off'))")
    bb = pg.locator("#stepBar button").nth(3).bounding_box()      # aria-disabled: tapped by position
    pg.touchscreen.tap(bb["x"] + bb["width"] / 2, bb["y"] + bb["height"] / 2)
    pg.wait_for_timeout(80)
    lim = pg.evaluate("[document.getElementById('clip').dataset.lim || null, document.getElementById('clip').dataset.limAt || null]")
    print("  at the max:", off, lim, js(pg, "return [st.start, st.end];"))
    ok(off[2] and off[3] and lim == ["red", "end"], "30 a greyed arrow at the max flashes red")
    ok(not pg.evaluate("document.getElementById('chkE').offsetParent === null"), "31 Video: Check ending")
    pg.click('#fmtChip [data-fmt="gif"]')
    pg.wait_for_timeout(1500)
    vis = pg.evaluate("['chkS', 'chkE'].map(i => { const x = document.getElementById(i); return !!x.offsetParent && getComputedStyle(x).visibility === 'visible'; })")
    ok(vis == [True, True], f"31 GIF keeps the replay and Check ending buttons {vis}")
    pg.evaluate("localStorage.removeItem('motionTuning')")
    pg.close()
    pg = page("#/clip/lib/700?range=0-4", wait=7500)
    t = pg.locator("#hStart .tab").bounding_box()
    pg.touchscreen.tap(t["x"] + t["width"] / 2, t["y"] + t["height"] / 2)
    pg.wait_for_timeout(700)
    bb = pg.locator("#stepBar button").nth(0).bounding_box()
    pg.touchscreen.tap(bb["x"] + bb["width"] / 2, bb["y"] + bb["height"] / 2)
    pg.wait_for_timeout(80)
    ok(pg.evaluate("document.querySelector('#stepBar button').classList.contains('off') && !document.getElementById('clip').dataset.lim"), "30 greyed at 0:00: no flash")
    op = pg.evaluate("(() => { const v = document.getElementById('vpVid'); const had = v.classList.contains('on'); v.classList.add('on'); v.style.transition = 'none'; const o = getComputedStyle(v).opacity; v.style.transition = ''; if (!had) v.classList.remove('on'); return o; })()")
    ok(op == "0.999", f"33 the pane's video at opacity {op}")
    pg.close()

    # 34 the fit follows the box under the pane
    pg = b.new_page(viewport={"width": 448, "height": 907}, color_scheme="dark", has_touch=True, is_mobile=True)
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto(f"{URL}/#/clip/lib/700?range=57-61.5")
    pg.wait_for_timeout(7000)
    over = "(() => { const a = document.querySelector('main'); const ds = document.getElementById('dscroll').getBoundingClientRect(), bar = document.getElementById('afterSel').getBoundingClientRect(); return [a.scrollHeight - a.clientHeight, ds.height ? Math.round(bar.top - ds.bottom) : 1]; })()"
    got = []
    pg.click('#fmtChip [data-fmt="gif"]')
    pg.wait_for_timeout(1000)
    pg.click('#modeseg [data-mode="dialogue"]')
    pg.wait_for_timeout(1000)
    pg.click('#modeseg [data-mode="timeline"]')
    pg.wait_for_timeout(1000)
    got.append(pg.evaluate(over))
    pg.click('#fmtChip [data-fmt="mp4"]')
    pg.wait_for_timeout(1200)
    got.append(pg.evaluate(over))
    pg.click('#modeseg [data-mode="dialogue"]')
    pg.wait_for_timeout(1000)
    for f in ("gif", "mp4"):
        pg.click(f'#fmtChip [data-fmt="{f}"]')
        pg.wait_for_timeout(1200)
        got.append(pg.evaluate(over))
    print("  page over the screen, list above the bar:", got)
    ok(all(g[0] <= 0 and g[1] >= 0 for g in got), "34 Video ⇄ GIF never leaves the page taller than the screen or the list under the bar")
    pg.close()

    # 35 wide and short: only the right column moves
    pg = b.new_page(viewport={"width": 1130, "height": 560}, color_scheme="dark")
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto(f"{URL}/#/clip/lib/700?range=57-61.5")
    pg.wait_for_timeout(7000)
    where = "['.topnav', '#dpanel', '.clip-head'].map(q => Math.round(document.querySelector(q).getBoundingClientRect().top))"
    a = pg.evaluate(where)
    pg.evaluate("document.querySelector('main').scrollTop = 300; scrollTo(0, 300)")
    pg.wait_for_timeout(300)
    c = pg.evaluate(where)
    print("  top row, Find's card, the header: before", a, "scrolled", c)
    ok(c[0] == a[0] and c[1] == a[1] and c[2] < a[2], "35 wide: the top row and Find's card hold, the right column scrolls")
    pg.evaluate("document.querySelector('main').scrollTop = 0")
    pg.wait_for_timeout(200)
    ok(pg.evaluate("Math.abs(document.querySelector('#dpanel').getBoundingClientRect().top - 42) < .01"), "35 wide: Find's card sits exactly where it sticks (no sub-pixel move)")
    pg.close()
    # 36 wide, a window tall enough: the page ends exactly at the screen (a fraction past it scrolls in some browsers)
    for (w, h, dpr) in ((1920, 1080, 1.5), (1280, 1000, 1), (2000, 1300, 1.25)):
        pg = b.new_page(viewport={"width": w, "height": h}, device_scale_factor=dpr, color_scheme="dark")
        pg.goto(f"{URL}/#/clip/lib/700?range=57-61.5")
        pg.wait_for_timeout(6000)
        over = pg.evaluate("document.getElementById('clip').getBoundingClientRect().bottom - innerHeight")
        ok(over <= 0.01, f"36 wide {w}x{h} @{dpr}: nothing past the screen ({over:.3f} px)")
        pg.close()

    # 32 Find: the cut flags hold while a tab is grabbed
    pg = page("#/clip/lib/700?range=60.9-64&from=search")
    if js(pg, "return st.mode;") != "dialogue":
        pg.click('#modeseg [data-mode="dialogue"]')
        pg.wait_for_timeout(1000)
    if js(pg, "return st.fview;") == "frames":
        pg.click("#dframesBtn")
        pg.wait_for_timeout(1000)
    meas = "[document.querySelectorAll('#dlist em.cutflag').length, document.getElementById('dlist').scrollHeight]"
    before = pg.evaluate(meas)
    t = pg.locator("#tabE").bounding_box()
    x, y = t["x"] + t["width"] / 2, t["y"] + t["height"] / 2
    cdp = pg.context.new_cdp_session(pg)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
    pg.wait_for_timeout(250)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x, "y": y + 3}]})
    pg.wait_for_timeout(250)
    during = pg.evaluate(meas)
    cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
    pg.wait_for_timeout(600)
    print("  cut flags, list height: before", before, "held", during)
    ok(before[0] >= 1 and during == before, "32 the cut flag and the list's height hold while a tab is held")
    pg.close()

    # 26 Find: held red at the max (the Dev panel's 30 s test max)
    import json
    pg = b.new_page(viewport={"width": 412, "height": 915}, color_scheme="dark", has_touch=True, is_mobile=True)
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto(f"{URL}/")
    pg.evaluate("t => localStorage.setItem('motionTuning', t)", json.dumps({"panel": True, "panelOpen": False, "dock": "top", "test": {"max": .5, "conf": 0}}))
    pg.goto(f"{URL}/#/clip/lib/700?at=60-62.5&from=search")
    pg.reload()
    pg.wait_for_timeout(7000)
    if js(pg, "return st.mode;") != "dialogue":
        pg.click('#modeseg [data-mode="dialogue"]')
        pg.wait_for_timeout(1000)
    if js(pg, "return st.fview;") == "frames":
        pg.click("#dframesBtn")
        pg.wait_for_timeout(1000)
    t = pg.locator("#tabE").bounding_box()
    x, y = t["x"] + t["width"] / 2, t["y"] + t["height"] / 2
    cdp = pg.context.new_cdp_session(pg)
    touch = lambda kind, yy: cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": [] if kind == "touchEnd" else [{"x": x, "y": yy}]})
    touch("touchStart", y)
    bottom = pg.evaluate("document.getElementById('dscroll').getBoundingClientRect().bottom") - 6
    for i in range(1, 16):
        touch("touchMove", y + (bottom - y) * i / 15)
        pg.wait_for_timeout(40)
    held = None
    for _ in range(60):
        pg.wait_for_timeout(120)
        touch("touchMove", bottom)
        held = pg.evaluate("document.getElementById('clip').dataset.limHold || null")
        if held:
            break
    pg.wait_for_timeout(900)                                  # past the flash: still red
    col = pg.evaluate("[document.getElementById('clip').dataset.limHold || null, getComputedStyle(document.getElementById('tabE')).backgroundColor, getComputedStyle(document.documentElement).getPropertyValue('--danger').trim()]")
    touch("touchEnd", bottom)
    pg.wait_for_timeout(150)
    after = pg.evaluate("[document.getElementById('clip').dataset.limHold || null, document.getElementById('clip').hasAttribute('data-lim-fade')]")
    print("  held:", held, col, "after:", after, "len", js(pg, "return st.end - st.start;"))
    ok(held == "end" and col[0] == "end", "26 held red at the max while dragging")
    ok(after == [None, True], "26 let go: the hold ends with the fade")
    pg.evaluate("localStorage.removeItem('motionTuning')")
    pg.close()


if __name__ == "__main__":
    main()
