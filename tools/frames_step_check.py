#!/usr/bin/env python3
"""The switch for how far apart Find's frames are, in a real browser.

    python3 tools/mock_server.py --h264 --port 8798 --tmp /tmp/mc-mock-h264 &
    python3 tools/frames_step_check.py [http://127.0.0.1:8798] [--shots DIR]

 1. Opens at 5 s; the steps offered follow the thumbnails' own spacing.
 2. A switch keeps the time in the middle, and a clip in view stays in view,
    its outline over the right frames.
 3. The first tap takes the frame's stretch at the step showing.
 4. Nothing on the top row overlaps, with Play clip and Jump to clip up, from 320 to 430 px.
 5. The next title opened is at 5 s again.
 6. A 3-hour film at 2 s: how long a switch takes (printed, on a slowed CPU).
"""
import argparse
import json
import os
import re

from playwright.sync_api import sync_playwright

ap = argparse.ArgumentParser()
ap.add_argument("base", nargs="?", default="http://127.0.0.1:8798")
ap.add_argument("--shots", default="")
A = ap.parse_args()
bad = []


def check(what, ok, got=""):
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f": {got}"))
    if not ok:
        bad.append(what)


STEPS = "() => [...document.querySelectorAll('#dstep button')].map(b => b.textContent + (b.getAttribute('aria-pressed') === 'true' ? '*' : ''))"
MID = """() => { const g = document.getElementById('dfscroll'), r = g.getBoundingClientRect(), y = r.top + (56 + r.height) / 2;
  const lis = [...g.querySelectorAll('li[data-t]')]; let best = null, d = 1e9;
  for (const li of lis) { const b = li.getBoundingClientRect(), e = Math.abs(b.top + b.height / 2 - y); if (e < d - 1) { d = e; best = li; } }
  return +best.dataset.t; }"""
IN = "() => [...document.querySelectorAll('#dframes li.in')].map(li => +li.dataset.t)"


def main():
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path="/usr/bin/google-chrome")
        spacing = {"v": 2.002}
        long = {"on": False}

        def page(w=412, h=915):
            c = b.new_context(viewport={"width": w, "height": h}, device_scale_factor=2, has_touch=True, is_mobile=True, color_scheme="dark")
            pg = c.new_page()
            pg.errs = []
            pg.on("pageerror", lambda e: pg.errs.append(str(e)))
            pg.route("**/api/thumbs/*", lambda r: r.fulfill(content_type="application/json", body=json.dumps({"spacing": spacing["v"]})))

            def item(r):
                got = r.fetch()
                d = got.json()
                if long["on"]:
                    d["duration"] = 3 * 3600
                r.fulfill(response=got, body=json.dumps(d))
            pg.route(re.compile(r"/api/library/item/"), item)
            return pg

        def frames(pg, at="?at=60-75", key=700):
            pg.goto(f"{A.base}/#/clip/lib/{key}{at}")
            pg.reload()
            pg.wait_for_selector("#dpanel")
            pg.wait_for_timeout(1500)
            if pg.locator("#dfscroll").is_hidden():
                pg.click("#dframesBtn")
            pg.wait_for_selector("#dframes li")
            pg.wait_for_timeout(700)

        pg = page()
        for v, want in ((2.002, ["10 s", "5 s*", "2 s"]), (1.0, ["10 s", "5 s*", "2 s"]), (2.32, ["10 s", "5 s*", "3 s"]), (5.0, ["10 s", "5 s*"]),
                        (None, ["10 s", "5 s*"]), (10.0, None)):
            spacing["v"] = v
            frames(pg)
            got = pg.evaluate(STEPS)
            check(f"thumbnails {v} s apart: {want}", (got == want) if want else pg.locator("#dstep").is_hidden() and pg.evaluate("+document.querySelectorAll('#dframes li')[1].dataset.t") == 10, got)
        spacing["v"] = 2.002

        frames(pg)
        if A.shots:
            pg.screenshot(path=os.path.join(A.shots, "step-5.png"))
        first = pg.evaluate(IN)
        check("clip outline at 5 s", bool(first) and all(t % 5 == 0 for t in first), first)
        for s in (2, 10, 5, 2):
            pg.click(f"#dstep button[data-step='{s}']")
            pg.wait_for_timeout(900)
            ins = pg.evaluate(IN)
            vis = pg.evaluate("""() => { const r = document.getElementById('dfscroll').getBoundingClientRect();
              return [...document.querySelectorAll('#dframes li.in')].some(li => { const b = li.getBoundingClientRect(); return b.bottom > r.top + 56 && b.top < r.bottom; }); }""")
            check(f"at {s} s the clip is in view over its own frames", vis and min(ins) <= 62 and min(ins) > 60 - 12 and all(t % s == 0 for t in ins), ins)
        if A.shots:
            pg.screenshot(path=os.path.join(A.shots, "step-2.png"))
        # Every frame in view, however slow the server is at making them.
        LEFT = """() => { const r = document.getElementById('dfscroll').getBoundingClientRect(); return [...document.querySelectorAll('#dframes li:not(.on)')]
          .filter(li => { const b = li.getBoundingClientRect(); return b.bottom > r.top && b.top < r.bottom; }).length; }"""
        for _ in range(60):
            left = pg.evaluate(LEFT)
            if not left:
                break
            pg.wait_for_timeout(250)
        check("every frame in view loads after a switch", not left, left)
        # Scrolled away from the clip: the time in the middle stays.
        pg.evaluate("document.getElementById('dfscroll').scrollTop = 4200")
        pg.wait_for_timeout(500)
        m0 = pg.evaluate(MID)
        for s in (5, 10, 2):
            pg.click(f"#dstep button[data-step='{s}']")
            pg.wait_for_timeout(400)
            m = pg.evaluate(MID)
            check(f"the middle stays at about {m0} s ({s} s)", abs(m - m0) <= 3 * s, m)

        # Jump to clip between two switches: the second keeps the clip, not where the first one was.
        pg.evaluate("document.getElementById('dfscroll').scrollTop = 4200")
        pg.wait_for_timeout(500)
        pg.click("#dstep button[data-step='5']")
        pg.wait_for_timeout(900)
        pg.click("#djumpUp")
        pg.wait_for_timeout(1200)
        pg.click("#dstep button[data-step='2']")
        pg.wait_for_timeout(700)
        near = pg.evaluate(MID)
        check("Jump to clip, then a switch: still at the clip", abs(near - 65) < 40, near)

        for w in (320, 360, 375, 412, 430):
            q = page(w, 800)
            frames(q)
            q.click("#dfullBtn")
            q.wait_for_timeout(900)
            for name, sel in (("Play clip", "#dplayBtn"), ("search", "#dsearchBtn")):
                o = q.evaluate("""s => { const v = e => { const r = e.getBoundingClientRect(); return [r.left, r.right, r.top, r.bottom]; };
                  const a = v(document.getElementById('dstep')), e = document.querySelector(s); if (!e || e.hidden) return null; const c = v(e);
                  return a[0] < c[1] && c[0] < a[1] && a[2] < c[3] && c[2] < a[3] ? [a, c] : false; }""", sel)
                check(f"{w} px: the switch clear of {name}", o is False, o)
            o = q.evaluate("""() => { const a = document.getElementById('dplayBtn').getBoundingClientRect(), c = document.getElementById('dsearchBtn').getBoundingClientRect(); return a.right <= c.left || [a.right, c.left]; }""")
            check(f"{w} px: Play clip clear of search", o is True, o)
            if A.shots:
                q.screenshot(path=os.path.join(A.shots, f"full-{w}.png"))
            # Jump to clip: centred under the row in full screen, on the row at the right in the card.
            POS = """() => { const v = i => { const r = document.getElementById(i).getBoundingClientRect(); return {l: r.left, r: r.right, t: r.top, b: r.bottom}; };
              const p = document.getElementById('dpanel').getBoundingClientRect(), j = v('djumpUp'), hit = o => o.r > o.l && j.l < o.r && o.l < j.r && j.t < o.b && o.t < j.b;
              return {shown: j.r > j.l, off: Math.round((j.l + j.r) / 2 - (p.left + p.right) / 2), hits: ['dstep', 'dplayBtn', 'dsearchBtn'].filter(i => hit(v(i)))}; }"""
            q.evaluate("document.getElementById('dfscroll').scrollTop = 900")
            q.wait_for_timeout(500)
            o = q.evaluate(POS)
            check(f"{w} px, full screen: Jump to clip centred, over nothing", o["shown"] and abs(o["off"]) <= 1 and not o["hits"], o)
            q.click("#dfullBtn")
            q.wait_for_timeout(1000)
            q.evaluate("document.getElementById('dfscroll').scrollTop = 900")
            q.wait_for_timeout(500)
            o = q.evaluate(POS)
            check(f"{w} px, the card: Jump to clip at the right, over nothing", o["shown"] and o["off"] > 10 and not o["hits"], o)
            check(f"{w} px: no page errors", not q.errs, q.errs)
            q.context.close()

        # The first tap, at each step, on a title with nothing selected.
        for s in (5, 2):
            q = page()
            frames(q, at="")
            if s != 5:
                q.click(f"#dstep button[data-step='{s}']")
                q.wait_for_timeout(500)
            else:
                check("the next title opens at 5 s", q.evaluate(STEPS)[1] == "5 s*")
            q.locator("#dframes li.on .dfr").nth(4).click()
            q.wait_for_timeout(900)
            ins = q.evaluate(IN)
            check(f"the first tap at {s} s takes one frame", len(ins) == 1, ins)
            q.context.close()

        long["on"] = True
        q = page()
        q.context.new_cdp_session(q).send("Emulation.setCPUThrottlingRate", {"rate": 4})
        frames(q)
        for s in (2, 10, 2, 5):
            ms = q.evaluate("""s => new Promise(ok => { const t = performance.now(); document.querySelector(`#dstep button[data-step="${s}"]`).click();
              requestAnimationFrame(() => setTimeout(() => ok(Math.round(performance.now() - t)), 0)); })""", s)
            print(f"     3-hour film, CPU slowed 4x: to {s} s takes {ms} ms ({q.locator('#dframes li').count()} frames)")
            q.wait_for_timeout(500)
        check("no page errors", not pg.errs and not q.errs, pg.errs + q.errs)
        b.close()
    print("\nall passed" if not bad else f"\n{len(bad)} FAILED")
    raise SystemExit(1 if bad else 0)


main()
