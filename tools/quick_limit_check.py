"""Dev-only: Quick clip holds the account's max clip length everywhere an
edge moves, with the Clip screen's rules (shared.js), so a range can't grow
past the max for only Export to refuse it. Runs against tools/mock_server.py
with the Dev panel's test limits (max 0:30).

    python3 tools/mock_server.py &
    python3 tools/quick_limit_check.py

The mock pauses at 3:04 with a line every 3 s from 0:06.

1. Lines: dragging Start far up stops at 0:30; the length reads
   `0:30 (Max)` in red; Export stays on.
2. Lines: Start here on a line well before the clip pulls End in to 0:30.
3. Frames: dragging Start far up stops at 0:30.
4. Frames: Start here on an early frame pulls End in to 0:30.
5. No limits (the owner): a drag goes past 0:30, no red.
"""
import json
import re
from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8765"
errs = []


def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        errs.append(msg)


SUM = "() => document.getElementById('qSum').textContent"
TONE = "() => { const b = document.querySelector('#qSum b'); return b ? b.dataset.tone : null; }"


def secs(sum_text):
    m = re.search(r"·\s*(\d+):(\d+)", sum_text)
    return int(m.group(1)) * 60 + int(m.group(2)) if m else None


def span(sum_text):
    m = re.match(r"\s*(\d+):(\d+(?:\.\d)?)–(\d+):(\d+(?:\.\d)?)", sum_text)
    return (int(m.group(3)) * 60 + float(m.group(4))) - (int(m.group(1)) * 60 + float(m.group(2))) if m else None


def drag(pg, sel, dy, steps=30):
    box = pg.locator(sel).bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    pg.mouse.move(x, y)
    pg.mouse.down()
    for i in range(1, steps + 1):
        pg.mouse.move(x, y + dy * i / steps)
        pg.wait_for_timeout(30)
    pg.wait_for_timeout(600)          # the edge scroll runs a while
    pg.mouse.up()
    pg.wait_for_timeout(500)


def open_quick(b, limits):
    pg = b.new_page(viewport={"width": 412, "height": 915}, color_scheme="dark")
    pg.on("pageerror", lambda e: errs.append(f"page error: {e}"))
    pg.goto(URL)
    pg.evaluate("t => localStorage.setItem('motionTuning', t)",
                json.dumps({"panel": bool(limits), "panelOpen": False, "dock": "top", **({"test": limits} if limits else {})}))
    pg.goto(f"{URL}/#/quick/55")
    pg.reload()
    pg.wait_for_selector("#qList li.stop", timeout=15000)
    pg.wait_for_timeout(600)
    pg.evaluate("document.getElementById('qScroll').scrollTop = 1e6")
    pg.wait_for_timeout(300)
    return pg


def tap_line(pg, t):
    k = pg.evaluate("""t => [...document.querySelectorAll('#qList li[data-k]:not(.stop)')].filter(l => l.querySelector('time').textContent === t).pop().dataset.k""", t)
    pg.click(f'#qList li[data-k="{k}"]')
    pg.wait_for_timeout(400)
    return k


with sync_playwright() as p:
    b = p.chromium.launch()

    # 1 + 2: lines
    pg = open_quick(b, {"max": 0.5, "conf": 0})
    tap_line(pg, "2:57")
    s0 = pg.evaluate(SUM)
    drag(pg, "#qTabS", -700)
    s = pg.evaluate(SUM)
    check(span(s) is not None and span(s) <= 30.0 + 1e-6 and span(s) > 20, f"1. lines drag held at the max: {s0!r} → {s!r}")
    check(pg.evaluate(TONE) == "red" and "(Max)" in s, f"1. red with (Max): tone={pg.evaluate(TONE)} {s!r}")
    check(not pg.evaluate("document.getElementById('qWatch').disabled"), "1. Export on at the max")

    pg.close()
    pg = open_quick(b, {"max": 0.5, "conf": 0})
    tap_line(pg, "2:57")                       # a short pick
    first = "2:30"                             # loaded already: 2:30 to the clip's End is 36 s, past the max
    pg.evaluate("""() => [...document.querySelectorAll('#qList li[data-k]')].find(l => l.querySelector('time').textContent === '2:30').scrollIntoView({block: 'center'})""")
    pg.wait_for_timeout(1200)
    tap_line(pg, first)                        # stage 2: the bubble
    btn = pg.locator("button:visible:has-text('Start here')").first
    if btn.count():
        btn.click(); pg.wait_for_timeout(500)
        s = pg.evaluate(SUM)
        check(span(s) is not None and span(s) <= 30.0 + 1e-6, f"2. lines Start here on {first}: End came in: {s!r}")
    else:
        check(False, "2. no Start here bubble")
    pg.close()

    # 3 + 4: frames
    pg = open_quick(b, {"max": 0.5, "conf": 0})
    pg.click("#qMode button:has-text('Frames'), [data-mode='frames']") if pg.locator("[data-mode='frames']").count() else pg.get_by_text("Frames", exact=True).first.click()
    pg.wait_for_selector("#qFrames li", timeout=10000)
    pg.wait_for_timeout(800)
    last = pg.evaluate("() => { const l = [...document.querySelectorAll('#qFrames li[data-t]')]; return l[l.length - 2].dataset.t; }")
    pg.click(f'#qFrames li[data-t="{last}"] button'); pg.wait_for_timeout(500)
    drag(pg, "#qFTabS", -800)
    s = pg.evaluate(SUM)
    check(span(s) is not None and span(s) <= 30.0 + 1e-6 and span(s) > 20, f"3. frames drag held at the max: {s!r}")
    # On release, a snap to a cut or line edge may bring it just inside the max (then not red).
    pg.evaluate("document.getElementById('qScroll').scrollTop = 0"); pg.wait_for_timeout(600)
    t0 = pg.evaluate("() => [...document.querySelectorAll('#qFrames li[data-t]')].find(l => !l.classList.contains('blank') && l.querySelector('button')).dataset.t")
    pg.click(f'#qFrames li[data-t="{t0}"] button'); pg.wait_for_timeout(400)
    btn = pg.locator("button:visible:has-text('Start here')").first
    if btn.count():
        btn.click(); pg.wait_for_timeout(500)
        s = pg.evaluate(SUM)
        check(span(s) is not None and span(s) <= 30.0 + 1e-6, f"4. frames Start here at {t0}: End came in: {s!r}")
    else:
        check(False, "4. no Start here bubble on a frame")
    pg.close()

    # 5: no limits
    pg = open_quick(b, None)
    tap_line(pg, "2:57")
    drag(pg, "#qTabS", -700)
    s = pg.evaluate(SUM)
    check(span(s) is not None and span(s) > 30 and pg.evaluate(TONE) != "red", f"5. no limits: past 0:30, not red: {s!r}")
    b.close()

print("\n" + ("All passed." if not errs else f"{len(errs)} failed:\n  " + "\n  ".join(errs)))
