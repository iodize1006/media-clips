"""Dev-only: the Refine card keeps its look while it fades out to Find,
against tools/mock_server.py:

    python3 tools/mock_server.py --port 8766 &
    python3 tools/mode_switch_check.py --port 8766

The card is hidden, redrawn and shown again in one step when the mode
changes, and a hidden card measures 0 wide. In every frame of the fade, the
Start and End grips, the film's pictures and the dialogue ticks must be as
they were before the tap. Also checked: Refine placed right on the way back,
after the clip was changed in Find.
"""
import argparse
import sys

from playwright.sync_api import sync_playwright

_ap = argparse.ArgumentParser()
_ap.add_argument("--port", type=int, default=8765)
A = _ap.parse_args()
ok = True

LOOK = """() => {
  const card = document.getElementById('detail').getBoundingClientRect();
  const x = s => { const r = document.querySelector(s).getBoundingClientRect(); return Math.round(r.left - card.left); };
  return {start: x('#hStart .tab'), end: x('#hEnd .tab'),
          pics: document.getElementById('filmPics').innerHTML,
          ticks: document.getElementById('snapTicks').innerHTML};
}"""


def check(cond, msg):
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + msg)


with sync_playwright() as p:
    b = p.chromium.launch()
    pg = b.new_page(viewport={"width": 412, "height": 880})
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto(f"http://127.0.0.1:{A.port}/#/clip/now/55?range=60-64")
    pg.wait_for_timeout(3500)
    if not pg.locator("#dpanel").is_hidden():
        pg.click('#modeseg [data-mode="timeline"]')
    pg.wait_for_timeout(2500)
    before = pg.evaluate(LOOK)
    check(before["end"] - before["start"] >= 68, f"at rest the grips are apart {before['start']}, {before['end']}")
    check(before["pics"], "at rest the film has pictures")

    frames = pg.evaluate("""look => new Promise(done => {
      const f = eval(look), out = [], card = document.getElementById('detail');
      document.querySelector('#modeseg [data-mode="dialogue"]').click();
      const step = () => { if (!card.classList.contains('leaving')) return done(out); out.push(f()); requestAnimationFrame(step); };
      step();
    })""", LOOK)
    check(len(frames) > 1, f"the card fades out over {len(frames)} frames")
    for k in ("start", "end", "pics", "ticks"):
        bad = [f[k] for f in frames if f[k] != before[k]]
        check(not bad, f"{k} unchanged while it leaves" + (f": {str(before[k])[:60]!r} became {str(bad[0])[:60]!r}" if bad else ""))

    # The clip changed while Refine is hidden: right on the way back.
    pg.wait_for_timeout(600)
    pg.evaluate("""async () => { const r = await import('/js/clip/range.js'), c = await import('/js/clip/clip.js');
      const st = c.st || r.st; st.end = st.start + 1.5; r.update(); }""")
    pg.wait_for_timeout(300)
    pg.click('#modeseg [data-mode="timeline"]')
    pg.wait_for_timeout(1500)
    back = pg.evaluate(LOOK)
    gap = pg.evaluate("""() => { const x = s => document.querySelector(s).getBoundingClientRect();
      return {s: Math.abs(x('#hStart .tab').right - x('#hStart .stick').right), e: Math.abs(x('#hEnd .tab').left - x('#hEnd .stick').left)}; }""")
    check(back["end"] - back["start"] >= 68 and max(gap.values()) < 1.5, f"back in Refine the grips hang from their sticks {gap}")
    check(back["pics"], "back in Refine the film has pictures")
    check(not errs, f"no page errors {errs}")
    b.close()
sys.exit(0 if ok else 1)
