"""Dev-only: the temporary clip limit's line stays up as long as Export is
greyed for it, against tools/mock_server.py:

    python3 tools/mock_server.py --port 8766 &
    python3 tools/room_note_check.py --port 8766

On a phone and a wide window: before a play, while the preview renders,
while it plays, stopped at End, and beside a preview error. Gone once there's
room again.
"""
import argparse
import sys

from playwright.sync_api import sync_playwright

_ap = argparse.ArgumentParser()
_ap.add_argument("--port", type=int, default=8765)
A = _ap.parse_args()
ok = True
FULL = """async full => { const c = await import('/js/clip/clip.js'), e = await import('/js/clip/export.js');
  Object.assign(c.st.d.limits, {full, max_temp_clips: 5, next_free: Date.now() / 1000 + 3120}); e.syncSave(); }"""
LOOK = """async () => { const c = await import('/js/clip/clip.js'), a = c.st.ap || {}, b = document.getElementById('saveBtn');
  const seen = [...document.querySelectorAll('.opts .note.err')].filter(n => n.offsetHeight).map(n => n.textContent);
  const r = b.closest('.opts').getBoundingClientRect();
  return {seen, note: seen.some(t => t.startsWith('Temporary clip limit reached (5).')), grey: b.disabled,
          waiting: !!a.waiting, playing: !!a.playing, inside: r.bottom <= innerHeight + 1}; }"""


def check(cond, msg):
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + msg)


with sync_playwright() as p:
    b = p.chromium.launch()
    for name, size in (("phone", (412, 880)), ("wide", (1280, 900))):
        pg = b.new_page(viewport={"width": size[0], "height": size[1]})
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(f"http://127.0.0.1:{A.port}/#/clip/now/55?range=60-63")
        pg.wait_for_timeout(3000)
        pg.evaluate(FULL, True)
        s = pg.evaluate(LOOK)
        check(s["note"] and s["grey"], f"{name}: shown before a play")
        x = pg.locator("#tiles").bounding_box()
        pg.mouse.click(x["x"] + x["width"] / 2, x["y"] + x["height"] / 2)
        saw = {"waiting": [], "playing": []}
        for _ in range(120):
            s = pg.evaluate(LOOK)
            for k in saw:
                if s[k]:
                    saw[k].append(s["note"])
            if saw["playing"] and not s["playing"]:
                break
            pg.wait_for_timeout(60)
        for k, v in saw.items():
            check(v and all(v), f"{name}: shown while {k} ({sum(v)} of {len(v)} looks)")
        s = pg.evaluate(LOOK)
        check(s["note"] and s["grey"] and s["inside"], f"{name}: shown after it stops, the bar on the screen")
        pg.evaluate("document.getElementById('saveErr').textContent = \"Couldn't render the preview.\"")
        check(len(pg.evaluate(LOOK)["seen"]) == 2, f"{name}: a preview error shows beside it")
        pg.evaluate(FULL, False)
        s = pg.evaluate(LOOK)
        check(not s["note"] and not s["grey"], f"{name}: gone once there's room")
        check(not errs, f"{name}: no page errors {errs}")
        pg.close()
    b.close()
sys.exit(0 if ok else 1)
