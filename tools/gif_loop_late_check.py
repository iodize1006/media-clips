"""Dev-only: a GIF preview's loop when the browser reports its frames late or
not at all, against tools/mock_server.py with H.264 previews and real Chrome:

    python3 tools/mock_server.py --h264 --port 8766 --tmp /tmp/mc-mock-h264 &
    python3 tools/gif_loop_late_check.py --chrome /usr/bin/google-chrome --port 8766

The preview stops by the frames the browser reports. Here those reports are
dropped while it plays, so only the clock is left. At each wrap:
1. The player never gets as far as the frame after the GIF's last.
2. The jump back to Start goes out paused.
"""
import argparse
import sys
import time

from playwright.sync_api import sync_playwright

_ap = argparse.ArgumentParser()
_ap.add_argument("--chrome")
_ap.add_argument("--port", type=int, default=8765)
ARGS = _ap.parse_args()
URL = f"http://127.0.0.1:{ARGS.port}/#/clip/lib/700?at=60-62.5&ns=64&from=search"
ok = True


def check(cond, msg):
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + msg)


DROP = """
window.__drop = false;
const real = HTMLVideoElement.prototype.requestVideoFrameCallback;
HTMLVideoElement.prototype.requestVideoFrameCallback = function (cb) {
  return real.call(this, (now, md) => {
    if (window.__drop && !this.paused) { this.requestVideoFrameCallback(cb); return; }
    cb(now, md);
  });
};
"""
WATCH = """(async () => {
  const {el, st} = await import('/js/clip/clip.js');
  const v = el.vpVid;
  window.__w = {max: 0, wraps: []};
  let last = v.currentTime;
  v.addEventListener('seeking', () => {
    if (v.currentTime < last - .5) { window.__w.wraps.push({from: last, paused: v.paused}); }
    last = v.currentTime;
  });
  const tick = () => { if (!v.seeking) { last = v.currentTime; window.__w.max = Math.max(window.__w.max, last); } requestAnimationFrame(tick); };
  tick();
  const fr = st.vpLoaded.frames, base = st.vpLoaded.start, end = st.end;
  const k = fr.findIndex(t => t >= end - .001);
  window.__w.next = fr[k] - base;
})()"""

with sync_playwright() as p:
    b = p.chromium.launch(executable_path=ARGS.chrome) if ARGS.chrome else p.chromium.launch()
    for name, drop in (("frames reported", False), ("frame reports dropped", True)):
        pg = b.new_page(viewport={"width": 400, "height": 860})
        pg.add_init_script(DROP)
        pg.goto(URL)
        pg.wait_for_selector("#fmtChip button[data-fmt=gif]", timeout=20000)
        pg.click("#fmtChip button[data-fmt=gif]")
        pg.evaluate("(async () => { const m = await import('/js/clip/preview.js'); m.apPlay(); })()")
        for _ in range(120):
            if pg.evaluate("(async () => { const {st} = await import('/js/clip/clip.js'); return !!(st.ap && st.ap.playing && st.vpLoaded && st.vpLoaded.frames); })()"):
                break
            time.sleep(.5)
        pg.evaluate(WATCH)
        pg.evaluate(f"window.__drop = {str(drop).lower()}")
        time.sleep(12)
        w = pg.evaluate("window.__w")
        check(len(w["wraps"]) >= 3, f"{name}: wraps seen: {len(w['wraps'])}")
        check(w["max"] < w["next"], f"{name}: furthest {w['max']:.3f}, the next shot's frame at {w['next']:.3f}")
        check(all(x["paused"] for x in w["wraps"]), f"{name}: every jump back goes out paused")
        pg.close()
    b.close()
sys.exit(0 if ok else 1)
