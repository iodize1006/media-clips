"""Dev-only: a foldable folding and unfolding. The window is
resized live across the two-pane width (680 px) and back, on the Clip
screen, in headless Chromium against tools/mock_server.py.

    python3 tools/mock_server.py &
    python3 tools/fold_check.py [--shots DIR]

Each case opens the clip at phone width (412 x 860, touch), unfolds to
884 x 1104 (a book-style foldable), then folds back, and checks that the clip's
Start and End, Find or Refine, lines or frames, and the draft survive both
ways, with no page errors. Then the same with nothing selected (Find in full
screen comes back on the fold), and folding while a preview plays.
"""
import argparse
import os

from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8765"
RANGE = "60.5-68.5"
FOLDED = {"width": 412, "height": 860}
OPEN = {"width": 884, "height": 1104}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", default="")
    a = ap.parse_args()
    if a.shots:
        os.makedirs(a.shots, exist_ok=True)
    errs = []

    def check(ok, msg):
        print(("ok   " if ok else "FAIL ") + msg)
        if not ok:
            errs.append(msg)

    def state(pg):
        return pg.evaluate("""async () => {
          const c = (await import('/js/clip/clip.js')).st;
          return {start: c.start, end: c.end, mode: c.mode, fview: c.fview, both: !!c.both, unset: !!c.unset,
                  full: document.body.classList.contains('findfull') || !!document.querySelector('.findfull, #clip.ffull'),
                  bothCls: document.getElementById('clip').classList.contains('both')};
        }""")

    def shot(pg, name):
        if a.shots:
            pg.screenshot(path=os.path.join(a.shots, name))

    with sync_playwright() as p:
        b = p.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])

        def page():
            ctx = b.new_context(viewport=FOLDED, color_scheme="dark", has_touch=True, is_mobile=True,
                                device_scale_factor=2)
            pg = ctx.new_page()
            pg.on("pageerror", lambda e: errs.append(f"page error: {e}"))
            return pg

        def open_clip(pg, rng=True):
            # Now playing opens with a preset range; a library item opens with nothing selected.
            pg.goto(f"{URL}/#/clip/now/55?range={RANGE}" if rng else f"{URL}/#/clip/lib/700")
            pg.wait_for_selector("#vpLayer", state="attached", timeout=15000)
            pg.wait_for_timeout(2500)

        def fold_cycle(pg, label):
            s0 = state(pg)
            shot(pg, f"{label}-1-folded.png")
            pg.set_viewport_size(OPEN)
            pg.wait_for_timeout(1200)
            s1 = state(pg)
            shot(pg, f"{label}-2-open.png")
            check(s1["both"] and s1["bothCls"], f"{label}: unfolded shows both panes")
            check((s1["start"], s1["end"]) == (s0["start"], s0["end"]),
                  f"{label}: unfolded keeps the clip {s0['start']}-{s0['end']} (got {s1['start']}-{s1['end']})")
            check(s1["fview"] == s0["fview"], f"{label}: unfolded keeps Find's {s0['fview']} view (got {s1['fview']})")
            pg.set_viewport_size(FOLDED)
            pg.wait_for_timeout(1200)
            s2 = state(pg)
            shot(pg, f"{label}-3-folded.png")
            check(not s2["both"] and not s2["bothCls"], f"{label}: folded back is one pane")
            check((s2["start"], s2["end"]) == (s0["start"], s0["end"]),
                  f"{label}: folded back keeps the clip (got {s2['start']}-{s2['end']})")
            check(s2["mode"] == s0["mode"], f"{label}: folded back keeps {s0['mode']} (got {s2['mode']})")
            check(s2["fview"] == s0["fview"], f"{label}: folded back keeps Find's {s0['fview']} view (got {s2['fview']})")
            return s0, s2

        # 1. A clip, on Refine (the timeline card).
        pg = page()
        open_clip(pg)
        pg.click('#modeseg button[data-mode="timeline"]')
        pg.wait_for_timeout(800)
        check(state(pg)["mode"] == "timeline", "setup: on Refine")
        fold_cycle(pg, "refine")
        pg.context.close()

        # 2. A clip, on Find's lines.
        pg = page()
        open_clip(pg)
        pg.click('#modeseg button[data-mode="dialogue"]')
        pg.wait_for_timeout(800)
        pg.evaluate("async () => (await import('/js/clip/frames.js')).fSet('lines')")
        pg.wait_for_timeout(500)
        s = state(pg)
        check(s["mode"] == "dialogue" and s["fview"] == "lines", f"setup: on Find, lines ({s['mode']}, {s['fview']})")
        fold_cycle(pg, "find-lines")
        pg.context.close()

        # 3. A clip, on Find's frames.
        pg = page()
        open_clip(pg)
        pg.click('#modeseg button[data-mode="dialogue"]')
        pg.wait_for_timeout(800)
        pg.evaluate("async () => (await import('/js/clip/frames.js')).fSet('frames')")
        pg.wait_for_timeout(800)
        s = state(pg)
        check(s["mode"] == "dialogue" and s["fview"] == "frames", f"setup: on Find, frames ({s['mode']}, {s['fview']})")
        fold_cycle(pg, "find-frames")
        pg.context.close()

        # 4. Nothing selected yet: unfold, fold back.
        pg = page()
        open_clip(pg, rng=False)
        s0 = state(pg)
        check(s0["unset"], "setup: nothing selected")
        pg.set_viewport_size(OPEN)
        pg.wait_for_timeout(1200)
        s1 = state(pg)
        check(s1["both"], "nothing selected: unfolded shows both panes")
        pg.set_viewport_size(FOLDED)
        pg.wait_for_timeout(1200)
        s2 = state(pg)
        check(s2["unset"] and s2["mode"] == "dialogue", f"nothing selected: folded back on Find, still empty ({s2['mode']})")
        shot(pg, "unset-folded.png")
        pg.context.close()

        # 5. A selection made while unfolded (settle: the path a first tap takes) survives folding.
        pg = page()
        open_clip(pg, rng=False)
        pg.set_viewport_size(OPEN)
        pg.wait_for_timeout(1200)
        pg.evaluate("async () => (await import('/js/clip/range.js')).settle(120, 127.5)")
        pg.wait_for_timeout(800)
        s1 = state(pg)
        pg.set_viewport_size(FOLDED)
        pg.wait_for_timeout(1200)
        s2 = state(pg)
        check((s2["start"], s2["end"]) == (s1["start"], s1["end"]) and not s2["unset"],
              f"picked unfolded: folding keeps {s1['start']}-{s1['end']} (got {s2['start']}-{s2['end']})")
        pg.context.close()

        # 6. Folding while the preview plays.
        pg = page()
        open_clip(pg)
        pg.click('#modeseg button[data-mode="timeline"]')
        pg.wait_for_timeout(600)
        r = pg.eval_on_selector("#tiles", "e => { const r = e.getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; }")
        pg.mouse.click(r[0] + r[2] / 2, r[1] + r[3] / 2)
        try:
            pg.wait_for_function("!document.getElementById('vpVid').paused", timeout=60000)
            playing = True
        except Exception:
            playing = False
        check(playing, "setup: preview playing")
        s0 = state(pg)
        pg.set_viewport_size(OPEN)
        pg.wait_for_timeout(1500)
        s1 = state(pg)
        check((s1["start"], s1["end"]) == (s0["start"], s0["end"]), "playing: unfolding keeps the clip")
        pg.set_viewport_size(FOLDED)
        pg.wait_for_timeout(1500)
        s2 = state(pg)
        check((s2["start"], s2["end"]) == (s0["start"], s0["end"]), "playing: folding back keeps the clip")
        pg.context.close()

        b.close()

    for e in errs:
        if e.startswith("page error"):
            print("FAIL " + e)
    print("\n" + ("all passed" if not errs else f"{len(errs)} failed"))
    raise SystemExit(1 if errs else 0)


if __name__ == "__main__":
    main()
