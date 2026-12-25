"""Dev-only: the preview puts itself right when the browser has dropped part
of what the player holds, against tools/mock_server.py:

    python3 tools/mock_server.py --port 8766 &
    python3 tools/preview_mend_check.py --port 8766

Chrome can free the start of the buffered sound while a preview sits stopped
at End. A seek back there never lands, and every later one waits behind it:
End's frame stays up, no play glyph, taps do nothing. Here the start of the
sound (then of the picture) is taken out by hand after a play to End. A tap
must play from Start, and so must one after an edge drag that got stuck.
Also: Video to GIF and back mid-play leaves the picture past End in place.
"""
import argparse
import sys

from playwright.sync_api import sync_playwright

_ap = argparse.ArgumentParser()
_ap.add_argument("--port", type=int, default=8765)
A = _ap.parse_args()
ok = True
INIT = """
const add = MediaSource.prototype.addSourceBuffer;
MediaSource.prototype.addSourceBuffer = function (t) { const b = add.call(this, t); globalThis['SB_' + t[0]] = b; return b; };
"""
STATE = """async () => { const c = await import('/js/clip/clip.js'), v = c.el.vpVid, a = c.st.ap || {}, L = c.st.vpLoaded;
  return {seeking: v.seeking, t: v.currentTime, playing: !!a.playing, trim: !!(L && L.trim)}; }"""
MOVE = """async a => { const c = await import('/js/clip/clip.js'), r = await import('/js/clip/range.js'); c.st.start = a; r.update(); }"""


def check(cond, msg):
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + msg)


def drop(pg, which, to):
    pg.evaluate("""([w, to]) => new Promise(r => { const b = globalThis['SB_' + w];
      b.addEventListener('updateend', r, {once: true}); b.remove(0, to); })""", [which, to])


def runs(pg, ms=2600):
    """Playing within ms: the clock moves, nothing left seeking."""
    for _ in range(ms // 100):
        s = pg.evaluate(STATE)
        if s["playing"] and not s["seeking"]:
            t = s["t"]
            pg.wait_for_timeout(300)
            return pg.evaluate(STATE)["t"] > t
        pg.wait_for_timeout(100)
    return False


with sync_playwright() as p:
    b = p.chromium.launch()
    for case in ("sound", "sound, edge moved first", "picture"):
        pg = b.new_page(viewport={"width": 412, "height": 880})
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.add_init_script(INIT)
        pg.goto(f"http://127.0.0.1:{A.port}/#/clip/now/55?range=60-63")
        pg.wait_for_timeout(3000)
        x = pg.locator("#tiles").bounding_box()
        tap = lambda: pg.mouse.click(x["x"] + x["width"] / 2, x["y"] + x["height"] / 2)
        tap()
        check(runs(pg, 9000), f"{case}: the first play starts")
        pg.wait_for_timeout(4000)
        check(pg.evaluate(STATE)["trim"], f"{case}: the player holds the preview in parts")
        drop(pg, "v" if case == "picture" else "a", 2.6)
        if "edge" in case:
            pg.evaluate("async () => { const c = await import('/js/clip/clip.js'), r = await import('/js/clip/range.js'); c.st.ph = null; r.update(); }")
            pg.evaluate(MOVE, 59)
            pg.wait_for_timeout(2200)
            check(not pg.evaluate(STATE)["seeking"], f"{case}: the pane's own seek landed")
        tap()
        check(runs(pg), f"{case}: a tap plays again")
        check(not errs, f"{case}: no page errors {errs}")
        pg.close()

    # Video to GIF and back while it plays: the picture past End is back in the player.
    pg = b.new_page(viewport={"width": 412, "height": 880})
    pg.add_init_script(INIT)
    pg.goto(f"http://127.0.0.1:{A.port}/#/clip/now/55?range=60-63")
    pg.wait_for_timeout(3000)
    x = pg.locator("#tiles").bounding_box()
    pg.mouse.click(x["x"] + x["width"] / 2, x["y"] + x["height"] / 2)
    check(runs(pg, 9000), "GIF and back: playing")
    pg.wait_for_timeout(300)
    for f in ("gif", "mp4"):
        pg.evaluate("f => document.querySelector(`[data-fmt=${f}]`).click()", f)
        pg.wait_for_timeout(500)
    end = pg.evaluate("SB_v.buffered.end(SB_v.buffered.length - 1)")
    check(end > 6.9, f"GIF and back: the picture runs to the render's end ({end:.2f} of 7)")

    # Paused right after a tap, before the player has started: the play glyph is back.
    left = pg.evaluate("""async () => { const c = await import('/js/clip/clip.js'), v = await import('/js/clip/preview.js');
      if (c.st.ap) v.apStop();
      v.apPlay(0);
      for (let i = 0; i < 50 && c.el.vpVid.paused; i++) await new Promise(r => setTimeout(r, 1));
      c.el.vpVid.pause();
      await new Promise(r => setTimeout(r, 400));
      return {loading: !!c.st.ap.loading, playing: !!c.st.ap.playing}; }""")
    check(left == {"loading": False, "playing": False}, f"paused before it started: not left loading {left}")
    b.close()
sys.exit(0 if ok else 1)
