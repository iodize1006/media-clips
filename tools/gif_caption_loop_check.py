"""Dev-only: a caption that runs from Start to End stays on through every loop
of a GIF preview, and the still that hides the jump back is on screen before
the jump. Against tools/mock_server.py with H.264 previews and real Chrome:

    python3 tools/mock_server.py --h264 --port 8766 --tmp /tmp/mc-mock-h264 &
    python3 tools/gif_caption_loop_check.py --chrome /usr/bin/google-chrome --port 8766
"""
import argparse
import sys
import time

from playwright.sync_api import sync_playwright

_ap = argparse.ArgumentParser()
_ap.add_argument("--chrome")
_ap.add_argument("--port", type=int, default=8765)
ARGS = _ap.parse_args()
ok = True


def check(cond, msg):
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + msg)


WATCH = """async end => {
  const {el, st} = await import('/js/clip/clip.js');
  const v = el.vpVid, P = await import('/js/clip/preview.js');
  v.pause();                      // a new End (the address would snap it): played again from there
  await new Promise(f => setTimeout(f, 300));
  st.end = end;
  P.apPlay();
  await new Promise(f => setTimeout(f, 1500));
  st.caption = [{start: st.start, end: st.end, text: 'Whole GIF'}];
  const w = window.__w = {frames: 0, off: [], wraps: 0, late: 0, st: [st.start, st.end]};
  let last = v.currentTime, coverFrames = 0;
  v.addEventListener('seeking', () => {
    if (v.currentTime < last - .5) { w.wraps++; if (coverFrames < 1) w.late++; }
    last = v.currentTime;
  });
  const tick = () => {
    if (!v.seeking) last = v.currentTime;
    coverFrames = el.vpCover.hidden ? 0 : coverFrames + 1;
    if (st.ap && st.ap.playing) {
      w.frames++;
      if (el.vpCap.hidden) w.off.push([+(st.ap.base + v.currentTime).toFixed(4), !!st.ap.seam]);
    }
    requestAnimationFrame(tick);
  };
  setTimeout(tick, 300);
}"""

with sync_playwright() as p:
    b = p.chromium.launch(executable_path=ARGS.chrome) if ARGS.chrome else p.chromium.launch()
    for end in (62.5, 62.4584, 62.4794):
        pg = b.new_page(viewport={"width": 400, "height": 860})
        pg.goto(f"http://127.0.0.1:{ARGS.port}/#/clip/lib/700?at=60-62.5&ns=64&from=search")
        pg.wait_for_selector("#fmtChip button[data-fmt=gif]", timeout=20000)
        pg.click("#fmtChip button[data-fmt=gif]")
        pg.evaluate("(async () => { const m = await import('/js/clip/preview.js'); m.apPlay(); })()")
        for _ in range(120):
            if pg.evaluate("(async () => { const {st} = await import('/js/clip/clip.js'); return !!(st.ap && st.ap.playing && st.vpLoaded && st.vpLoaded.frames); })()"):
                break
            time.sleep(.5)
        pg.evaluate(WATCH, end)
        time.sleep(14)
        w = pg.evaluate("window.__w")
        check(w["wraps"] >= 3, f"End {w['st'][1]}: {w['wraps']} loops, {w['frames']} frames looked at")
        check(not w["off"], f"End {end}: caption off on {len(w['off'])} frames {w['off'][:3]}")
        check(not w["late"], f"End {end}: jumps sent before the still was up: {w['late']}")
        pg.close()
    b.close()
sys.exit(0 if ok else 1)
