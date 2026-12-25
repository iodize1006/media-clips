"""Dev-only: the Refine card's controls, against tools/mock_server.py.

    python3 tools/mock_server.py &
    python3 tools/refine_controls_check.py

1. No edge-to-playhead circles or arrows in the page.
2. The check box: ↺ (narrow) and Check ending (wider), both in the text
   colour; ↺ plays from Start, Check ending the last 1.5 s.
3. The magnet at the footer's left end, under the film (so the arrow bar
   sits under End); a tap says Snapping off above it.
4. The arrow bar: one row under the grips, inside the card,
   right of the magnet and centred on it; no pop-up arrows under a tapped
   grip; a tap elsewhere keeps End armed.
5. With the playhead paused mid-clip, End dragged near it catches it
   (bubble "Playhead") and lands on it exactly; magnet off, no catch.
6. GIF: the check box stays, and the length doesn't move.
"""
import sys
from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8765/#/clip/lib/700?at=60-62.5&ns=63&from=search"
ok = True


def check(cond, msg):
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + msg)


def rect(pg, sel):
    return pg.evaluate(f"(() => {{ const r = document.querySelector({sel!r}).getBoundingClientRect(); return {{x: r.x, y: r.y, r: r.right, b: r.bottom, w: r.width, h: r.height}}; }})()")


def main():
    with sync_playwright() as p:
        b = p.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])

        def fresh():
            pg = b.new_context(viewport={"width": 412, "height": 915}, color_scheme="dark").new_page()
            pg.errs = []
            pg.on("pageerror", lambda e: pg.errs.append(str(e)))
            pg.goto(URL)
            pg.wait_for_timeout(4000)
            pg.click("button:text-is('Refine')")
            pg.wait_for_timeout(1200)
            return pg

        pg = fresh()
        # 1
        n = pg.evaluate("document.querySelectorAll('#edgeS, #edgeE, #edgeArr, .edgec, .edgearr').length")
        check(n == 0, f"no edge-to-playhead circles or arrows ({n})")
        # 2
        rp, ce = rect(pg, "#chkS"), rect(pg, "#chkE")
        txt = pg.evaluate("[document.getElementById('chkS').innerText.trim(), document.getElementById('chkE').innerText.replace(/\\s+/g, ' ').trim()]")
        check(txt == ["", "Check ending"] and ce["w"] > rp["w"] * 1.5 and abs(rp["y"] - ce["y"]) < 1, f"↺ narrow, Check ending wider, one box {txt} {round(rp['w'])}/{round(ce['w'])}")
        col = pg.evaluate("[getComputedStyle(document.getElementById('chkS')).color, getComputedStyle(document.getElementById('chkE')).color]")
        check(col[0] == col[1] and col[0] not in ("rgb(229, 160, 13)",), f"both in the text colour, not the accent {col}")
        # 3
        m, card, film = rect(pg, "#magnetBtn"), rect(pg, "#detail"), rect(pg, "#track")
        foot = rect(pg, ".det-foot")
        check(m["y"] >= film["b"] and m["y"] >= foot["y"] - 1 and m["b"] <= foot["b"] + 6 and m["x"] + m["w"] < card["x"] + card["w"] / 2,
              f"magnet at the footer's left end, under the film {m}")
        pg.click("#magnetBtn")
        pg.wait_for_timeout(350)
        note, m = rect(pg, "#magNote"), rect(pg, "#magnetBtn")
        txt = pg.inner_text("#magNote")
        check(txt == "Snapping off" and note["b"] <= m["y"] + 1 and note["x"] < m["x"] + m["w"], f"Snapping off above it {note}")
        pg.click("#magnetBtn")
        pg.wait_for_timeout(200)
        # 4 (the arrows are a bar in the footer)
        t = rect(pg, "#hEnd .tab")
        pg.mouse.click(t["x"] + t["w"] / 2, t["y"] + t["h"] / 2)
        pg.wait_for_timeout(700)
        bs = pg.evaluate("[...document.querySelectorAll('#stepBar button')].map(b => { const r = b.getBoundingClientRect(); return [r.x, r.y, r.right, r.bottom]; })")
        card, m = rect(pg, "#detail"), rect(pg, "#magnetBtn")
        mids = [(q[1] + q[3]) / 2 for q in bs]
        check(len(bs) == 4 and min(q[1] for q in bs) >= t["b"] and max(mids) - min(mids) < 1
              and all(q[0] >= card["x"] and q[2] <= card["r"] and q[3] <= card["b"] for q in bs) and min(q[0] for q in bs) > m["x"] + m["w"],
              "arrow bar: one row under the grips, inside the card, right of the magnet")
        check(abs((mids[0]) - (m["y"] + m["h"] / 2)) < 3, f"centred on the magnet ({round(mids[0])} vs {round(m['y'] + m['h'] / 2)})")
        check(pg.evaluate("document.querySelector('.steparr') ? document.querySelector('.steparr').hidden : true"), "no pop-up arrows under a Refine grip")
        pg.mouse.click(10, 10)
        pg.wait_for_timeout(300)
        check(pg.evaluate("document.getElementById('hEnd').classList.contains('picked')"), "a tap elsewhere keeps End armed")
        pg.wait_for_timeout(300)
        # 5
        f, s, e = rect(pg, "#track"), rect(pg, "#hStart .stick"), rect(pg, "#hEnd .stick")
        pg.mouse.click(s["x"] + (e["x"] - s["x"]) * .55, f["y"] + f["h"] / 2)
        pg.wait_for_timeout(700)

        def drag_end_to_playhead():
            ph, t = rect(pg, "#playhead"), rect(pg, "#hEnd .tab")
            e = rect(pg, "#hEnd .stick")
            x0, y0, dx = t["x"] + 10, t["y"] + t["h"] / 2, ph["x"] + ph["w"] / 2 + 3 - (e["x"] + e["w"] / 2)
            pg.mouse.move(x0, y0)
            pg.mouse.down()
            for i in range(1, 21):
                pg.mouse.move(x0 + dx * i / 20, y0)
                pg.wait_for_timeout(30)
            pg.wait_for_timeout(300)
            bub = pg.evaluate("document.querySelector('#hEnd .tbub').textContent")
            pg.mouse.up()
            pg.wait_for_timeout(400)
            return bub, pg.evaluate("(async () => { const {st} = await import('/js/clip/clip.js'); return [st.ph, st.end]; })()")

        bub, (ph, end) = drag_end_to_playhead()
        check(bub == "Playhead" and abs(end - ph) < 1e-6, f"End caught by the paused playhead: {bub!r}, End {end:.3f} = playhead {ph:.3f}")
        # End dragged past the playhead pulls it along; held there
        # (a hold-to-zoom recomputes the points) it must not catch on itself.
        t = rect(pg, "#hEnd .tab")
        s0 = rect(pg, "#hStart .stick")
        x0, y0 = t["x"] + 10, t["y"] + t["h"] / 2
        pg.mouse.move(x0, y0)
        pg.mouse.down()
        for i in range(1, 16):
            pg.mouse.move(x0 - (x0 - s0["x"] - 25) * i / 15, y0)
            pg.wait_for_timeout(30)
        pg.wait_for_timeout(700)
        bub2 = pg.evaluate("document.querySelector('#hEnd .tbub').textContent")
        pg.mouse.up()
        pg.wait_for_timeout(300)
        check("Playhead" not in bub2, f"no Playhead catch once the playhead has been pulled along ({bub2!r})")
        pg.close()
        pg = fresh()
        f, s, e = rect(pg, "#track"), rect(pg, "#hStart .stick"), rect(pg, "#hEnd .stick")
        pg.mouse.click(s["x"] + (e["x"] - s["x"]) * .55, f["y"] + f["h"] / 2)
        pg.wait_for_timeout(700)
        pg.click("#magnetBtn")
        pg.wait_for_timeout(300)
        bub, (ph, end) = drag_end_to_playhead()
        check("Playhead" not in bub and abs(end - ph) > 1e-4, f"magnet off: no catch ({bub!r}, End {end:.3f})")
        pg.click("#magnetBtn")
        errs = pg.errs
        pg.close()
        # 6
        pg = fresh()
        L0 = rect(pg, "#clipLen")
        pg.click("#fmtChip button[data-fmt=gif]")
        pg.wait_for_timeout(1500)
        vis = pg.evaluate("getComputedStyle(document.getElementById('checks')).visibility")
        L1 = rect(pg, "#clipLen")
        check(vis == "visible" and abs((L0["x"] + L0["w"] / 2) - (L1["x"] + L1["w"] / 2)) < 1, f"GIF keeps ↺ / Check ending, the length stays put ({vis})")
        pg.click("#fmtChip button[data-fmt=mp4]")
        pg.wait_for_timeout(800)
        check(pg.evaluate("getComputedStyle(document.getElementById('checks')).visibility") == "visible", "back to Video: they're back")
        check(not errs and not pg.errs, f"no page errors {errs + pg.errs}")
        b.close()
    print("\nall passed" if ok else "\nFAILED")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
