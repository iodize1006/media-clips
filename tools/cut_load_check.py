"""Dev-only: Refine's film while its cuts load (the splices fade in, never pop
in), against tools/mock_server.py.

    python3 tools/mock_server.py &
    python3 tools/cut_load_check.py

/api/cuts is held back 2.5 s by the check and given a few cuts (the mock's
test picture has none).

1. While the scan runs: one shimmer over the stretch being scanned (the
   overlapping asks merged), visible (shown after 0.3 s), its band sweeping.
2. When it answers: the shimmer goes, the splices are drawn and fade in
   (opacity rising, not 1 at once), and the old tiles fade out over the
   new split (#filmGhost holds them, then empties).
3. A scan answering at once (no hold): nothing of the shimmer is seen.
4. A long clip (3 min, whole-clip view): shimmer only within 15 s of each
   edge, never over the middle (never scanned).
5. Reduced motion: a steady veil (no sweep), splices with no fade, no ghost.
6. The shimmer, a splice's snap flash and the snap glow span the film's
   whole height, sprocket bars too; the fading tiles stay under the dimmed
   outside (above it, the fade lights up the whole film for a moment).
7. No page errors.
"""
import sys
from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8765/#/clip/lib/700?at={}&ns=63&from=search"
ok = True


def check(cond, msg):
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + msg)


# In the page (a route handler that waits would block the check itself):
# /api/cuts held back window.__hold ms, with three cuts put in.
HOLD = """(() => {
  const f = window.fetch;
  window.fetch = async (u, o) => {
    if (!String(u).includes('/api/cuts?')) return f(u, o);
    await new Promise(r => setTimeout(r, window.__hold || 0));
    const r = await f(u, o), j = await r.json(), a = j.start, b = j.end;
    j.cuts = [.3, .55, .8].map(x => +(a + (b - a) * x).toFixed(3));
    return new Response(JSON.stringify(j), {status: 200, headers: {'content-type': 'application/json'}});
  };
})()"""


def shim(pg):
    return pg.evaluate("""[...document.querySelectorAll('#filmShim i')].map(n => {
        const r = n.getBoundingClientRect(), t = document.getElementById('track').getBoundingClientRect();
        const a = getComputedStyle(n, '::after');
        const f = document.querySelector('.film').getBoundingClientRect();
        return {x: r.x - t.x, w: r.width, tw: t.width, op: +getComputedStyle(n).opacity, full: Math.abs(r.height - f.height) < 1,
                sweep: a.display === 'none' ? 'none' : a.animationName, bg: getComputedStyle(n).backgroundColor,
                soft: /gradient/.test(getComputedStyle(n).maskImage || getComputedStyle(n).webkitMaskImage || '')};
    })""")


def main():
    with sync_playwright() as p:
        b = p.chromium.launch()

        def open_(at, hold, reduced=False):
            ctx = b.new_context(viewport={"width": 412, "height": 915}, color_scheme="dark",
                                reduced_motion="reduce" if reduced else "no-preference")
            pg = ctx.new_page()
            pg.errs = []
            pg.on("pageerror", lambda e: pg.errs.append(str(e)))
            pg.add_init_script(HOLD + f";window.__hold = {int(hold * 1000)};")
            pg.goto(BASE.format(at))
            pg.wait_for_timeout(4000)
            pg.click("button:text-is('Refine')")
            return pg

        # 1 + 2
        pg = open_("60-70", 2.5)
        pg.wait_for_timeout(1100)
        s = shim(pg)
        n_cuts = pg.evaluate("document.querySelectorAll('#filmCuts .cut').length")
        check(len(s) == 1 and all(x["op"] > .9 for x in s) and all(x["sweep"] == "shimSweep" for x in s),
              f"scanning: shimmer shown (one stretch), sweeping {s} (splices already known: {n_cuts})")
        check(all(x["x"] >= -1 and x["x"] + x["w"] <= x["tw"] + 1 for x in s), "the shimmer stays on the film")
        check(all(x["full"] for x in s), "the shimmer covers the film's whole height, sprocket bars too")
        check(all(x["soft"] for x in s), "the shimmer's ends fade out (no hard line)")
        n0 = pg.evaluate("document.querySelectorAll('#filmCuts .cut').length")
        pg.wait_for_function(f"document.querySelectorAll('#filmCuts .cut').length > {n0}", timeout=8000)
        pg.wait_for_timeout(40)
        st = pg.evaluate("""({op: [...document.querySelectorAll('#filmCuts .cut')].map(c => +getComputedStyle(c).opacity),
                             fresh: document.querySelectorAll('#filmCuts .cut.in').length,
                             ghost: document.getElementById('filmGhost').children.length,
                             gop: +getComputedStyle(document.getElementById('filmGhost')).opacity,
                             shim: document.querySelectorAll('#filmShim i').length})""")
        check(st["fresh"] >= 1 and min(st["op"]) < .95, f"splices fade in {st['op']}")
        check(st["ghost"] >= 1 and st["gop"] < .99, f"old tiles fading out over the new split (ghost {st['ghost']} at {st['gop']:.2f})")
        # The fading tiles stay where the pictures are: under the dimmed outside and the splices
        # (with the drag ghost's z-index 50 they would light up over everything for a moment).
        under = pg.evaluate("""(() => {
            const g = document.getElementById('filmGhost'), f = document.querySelector('.film .fout.r');
            const zs = getComputedStyle(g).zIndex;
            const r = f.getBoundingClientRect(), y = g.getBoundingClientRect();
            const top = r.width > 4 ? document.elementFromPoint(r.left + r.width / 2, y.top + y.height / 2) : f;
            return {z: zs, top: top && (top.closest('#filmGhost') ? 'ghost' : top.className)};
        })()""")
        check(under["z"] == "auto" and under["top"] != "ghost", f"the fading tiles are under the dimmed outside {under}")
        pg.wait_for_timeout(600)
        st = pg.evaluate("""({op: [...document.querySelectorAll('#filmCuts .cut')].map(c => +getComputedStyle(c).opacity),
                             ghost: document.getElementById('filmGhost').children.length,
                             shim: document.querySelectorAll('#filmShim i').length})""")
        check(min(st["op"]) > .99 and st["ghost"] == 0, f"then splices whole, ghost empty {st}")
        pg.wait_for_timeout(1500)
        check(pg.evaluate("document.querySelectorAll('#filmShim i').length") == 0, "the shimmer is gone once nothing is pending")
        errs = list(pg.errs)
        pg.context.close()

        # 3
        pg = open_("120-130", 0)
        seen = 0
        for _ in range(20):
            s = shim(pg)
            seen = max([seen] + [x["op"] for x in s])
            pg.wait_for_timeout(60)
        check(seen < .05, f"a quick answer shows no shimmer (max opacity {seen:.2f})")
        errs += pg.errs
        pg.context.close()

        # 4
        pg = open_("200-380", 2.5)
        pg.wait_for_timeout(300)
        pg.evaluate("async () => { const R = await import('/js/clip/range.js'); R.setRange(200, 380); R.reframe(); }")
        pg.wait_for_timeout(1100)
        s = shim(pg)
        cover = sum(x["w"] for x in s) / (s[0]["tw"] if s else 1)
        mid = pg.evaluate("""(() => { const t = document.getElementById('track').getBoundingClientRect();
            return [...document.querySelectorAll('#filmShim i')].some(n => { const r = n.getBoundingClientRect();
                return r.x < t.x + t.width * .55 && r.right > t.x + t.width * .45; }); })()""")
        check(len(s) >= 1 and cover < .6 and not mid, f"long clip: shimmer near the edges only ({len(s)} stretches, {cover:.0%} of the film, middle {mid})")
        errs += pg.errs
        pg.context.close()

        # 5
        pg = open_("60-70", 2.5, reduced=True)
        pg.wait_for_timeout(700)
        s = shim(pg)
        check(len(s) >= 1 and all(x["op"] > .9 and x["sweep"] == "none" for x in s), f"reduced motion: a steady veil {s}")
        pg.wait_for_function(f"document.querySelectorAll('#filmCuts .cut').length > {n0}", timeout=8000)
        pg.wait_for_timeout(30)
        st = pg.evaluate("""({op: [...document.querySelectorAll('#filmCuts .cut')].map(c => +getComputedStyle(c).opacity),
                             ghost: document.getElementById('filmGhost').children.length})""")
        check(min(st["op"]) > .99 and st["ghost"] == 0, f"reduced motion: splices at once, no ghost {st}")
        errs += pg.errs
        pg.context.close()

        # The snap flash spans the film's whole height, not just the pictures.
        pg = open_("60-70", 0)
        pg.wait_for_timeout(1500)
        fl = pg.evaluate("""(() => {
            const c = document.querySelector('#filmCuts .cut'), f = document.querySelector('.film').getBoundingClientRect();
            if (!c) return null;
            c.classList.add('flash');
            const a = getComputedStyle(c, '::after');
            return {top: a.top, bottom: a.bottom, h: c.getBoundingClientRect().height, film: f.height};
        })()""")
        check(fl and fl["top"] == "0px" and fl["bottom"] == "0px" and abs(fl["h"] - fl["film"]) < 1, f"the splice's flash covers the sprocket bars {fl}")
        glow = pg.evaluate("""(() => { const n = document.createElement('div'); n.className = 'snapflash'; document.querySelector('.tl').appendChild(n);
            const a = getComputedStyle(n, '::after'); const o = {top: a.top, bottom: a.bottom}; n.remove(); return o; })()""")
        check(glow["top"] == "0px" and glow["bottom"] == "0px", f"the snap glow covers the sprocket bars {glow}")
        errs += pg.errs
        pg.context.close()

        check(not errs, f"no page errors {errs[:3]}")
        b.close()
    print("ALL OK" if ok else "SOME FAILED")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
