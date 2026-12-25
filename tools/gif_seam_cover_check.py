"""Dev-only: a GIF preview's wrap, against tools/mock_server.py
with H.264 previews and real Chrome:

    python3 tools/mock_server.py --h264 --port 8766 --tmp /tmp/mc-mock-h264 &
    python3 tools/gif_seam_cover_check.py --chrome /usr/bin/google-chrome --port 8766

The GIF preview plays and loops for a few wraps. From the frame log:
1. It wraps (seeks back to Start more than once) and keeps playing.
2. At each wrap the jump back to Start goes out paused, and the play
   only once Start's own frame has painted (iPhone flicker: Safari
   swaps between the last and first frames when the jump and the play
   go out together).
3. The cover lifts within 400 ms of the wrap, and the play follows within
   400 ms.
(Not checked here: what Safari actually composites. That needs an iPhone.)
"""
import argparse
import re
import sys
import time

from playwright.sync_api import sync_playwright

_ap = argparse.ArgumentParser()
_ap.add_argument("--chrome", help="path of a browser to use in place of Playwright's Chromium")
_ap.add_argument("--port", type=int, default=8765)
ARGS = _ap.parse_args()
URL = f"http://127.0.0.1:{ARGS.port}/#/clip/lib/700?at=60-62.5&ns=64&from=search"
ok = True


def check(cond, msg):
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + msg)


with sync_playwright() as p:
    b = p.chromium.launch(executable_path=ARGS.chrome) if ARGS.chrome else p.chromium.launch()
    pg = b.new_page(viewport={"width": 400, "height": 860})
    pg.goto(URL)
    pg.wait_for_selector("#fmtChip button[data-fmt=gif]", timeout=20000)
    pg.click("#fmtChip button[data-fmt=gif]")
    # Wait for the GIF render, then play.
    for _ in range(120):
        if pg.evaluate("(async () => { const {st} = await import('/js/clip/clip.js'); return !!(st.vp && st.vp.state === 'ready' || st.vpLoaded && st.vpLoaded.key === 'gif'); })()"):
            break
        time.sleep(.5)
    pg.evaluate("(async () => { const {FrameLog} = await import('/js/devpanel.js'); FrameLog.clear(); })()")
    pg.evaluate("(async () => { const m = await import('/js/clip/preview.js'); m.apPlay(); })()")
    time.sleep(9)
    log = pg.evaluate("(async () => { const {FrameLog} = await import('/js/devpanel.js'); return FrameLog.text(); })()")
    b.close()

rows = []
for line in log.splitlines():
    m = re.match(r"(\d+) (.*)", line)
    if m:
        rows.append((int(m.group(1)), m.group(2)))
wraps = [i for i, (_, r) in enumerate(rows) if re.match(r"seek → [\d.]+ \((seam|loop)", r) and "seam last" not in r]
check(len(wraps) >= 2, f"wraps seen: {len(wraps)}")
for n, i in enumerate(wraps):
    at0 = rows[i][0]
    target = float(re.search(r"→ ([\d.]+)", rows[i][1]).group(1))
    seen_start, off_at, play_at, ok_order = False, None, None, True
    for at, r in rows[i + 1:]:
        if r.startswith("frame "):
            t = float(r.split()[1])
            if play_at is None and abs(t - target) > .05:
                ok_order = False          # a frame other than Start's before the play
            if abs(t - target) <= .05:
                seen_start = True
        if r == "cover off" and off_at is None:
            off_at = at
        if r.startswith("seam play"):
            play_at = at
            break
        if r.startswith("seek"):
            break
    dms = lambda x: None if x is None else (x - at0) % 100000
    check(play_at is not None and dms(play_at) < 400, f"wrap {n + 1}: plays again within 400 ms ({dms(play_at)} ms)")
    check(seen_start and ok_order, f"wrap {n + 1}: Start's frame painted before the play, nothing else")
    check(off_at is not None and dms(off_at) < 400, f"wrap {n + 1}: cover lifts within 400 ms ({dms(off_at)} ms)")
if not ok:
    print(log)
sys.exit(0 if ok else 1)
