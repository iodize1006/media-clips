"""Dev-only: lines from a downloaded subtitle file while the file's own
image track is read, against tools/mock_server.py:

    python3 tools/mock_server.py --port 8766 &
    python3 tools/sidecar_read_check.py --port 8766

The open's answer and /api/image-read are rewritten to say the file's own
track is being read ("sidecar"). Checks, on a phone-sized page:
1. Find's strip says the lines come from a downloaded file and may be out
   of sync, with the read's progress.
2. It sits between the corner buttons and the lines: over no line, the 🔍
   and ⓘ above it and visible; the lines are there; nothing covers the 🔍.
3. When the read is done ("ready" with the new lines), it says
   "✓ Dialogue ready", then goes; the lines are still there.
4. Quick clip: the same warning above its lines; once read with nothing
   picked, the lines load again and the warning goes.
"""
import argparse
import json
import sys

from playwright.sync_api import sync_playwright

_ap = argparse.ArgumentParser()
_ap.add_argument("--port", type=int, default=8765)
A = _ap.parse_args()
ok = True


def check(cond, msg):
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + msg)


with sync_playwright() as p:
    b = p.chromium.launch()
    pg = b.new_page(viewport={"width": 400, "height": 860})
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    S = {"mode": "reading", "analysis": None, "sides": 0}

    def play(route):
        r = route.fetch()
        d = r.json()
        S["analysis"] = d["subtitles"]["analysis"]
        d["subtitles"]["image_read"] = "reading"
        d["subtitles"]["image_read_sidecar"] = True
        route.fulfill(response=r, body=json.dumps(d))

    def ir(route):
        S["sides"] += "side=1" in route.request.url
        body = ({"state": "reading", "progress": .4, "eta": 130, "sidecar": True} if S["mode"] == "reading"
                else {"state": "ready", "analysis": S["analysis"], "sidecar": True})
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    pg.route("**/api/library/item/*", play)
    pg.route("**/api/image-read?*", ir)
    pg.goto(f"http://127.0.0.1:{A.port}/#/clip/lib/700?at=60-63.5&ns=64&from=search")
    pg.wait_for_selector("#dimgSt", state="attached", timeout=20000)
    pg.wait_for_timeout(2500)
    pg.locator('button:has-text("Find")').first.click()
    pg.wait_for_timeout(1500)
    txt = pg.inner_text("#dimgSt")
    check("downloaded subtitle file" in txt and "May be out of sync" in txt and "Reading built-in subtitles" in txt,
          f"strip text: {txt!r}")
    g = pg.evaluate("""(() => { const b = s => document.querySelector(s).getBoundingClientRect();
      const st = b('#dimgSt'), sc = b('#dscroll'), se = b('#dsearchBtn'), inf = b('#dinfoBtn');
      return {stTop: st.top, stBot: st.bottom, scTop: sc.top, seBot: se.bottom, infBot: inf.bottom,
              seShown: !document.getElementById('dsearchBtn').hidden,
              lines: document.querySelectorAll('#dlist li').length}; })()""")
    check(g["stBot"] <= g["scTop"] + 1, f"over no line (strip ends {g['stBot']:.0f}, lines start {g['scTop']:.0f})")
    check(g["seShown"] and g["seBot"] <= g["stTop"] + 1 and g["infBot"] <= g["stTop"] + 1, "🔍 and ⓘ shown, above it")
    check(g["lines"] > 3, f"the lines are there ({g['lines']})")
    check(S["sides"] >= 1, "the page asks as a downloaded file's read (side=1)")
    check(pg.evaluate("""(() => { const r = document.getElementById('dsearchBtn').getBoundingClientRect();
      const e = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      return !!e && !!e.closest('#dsearchBtn'); })()"""), "nothing covers the 🔍")
    S["mode"] = "ready"
    pg.wait_for_timeout(3000)
    check("Dialogue ready" in pg.inner_text("#dimgSt") or pg.evaluate("document.getElementById('dimgSt').hidden"),
          "done: ✓ Dialogue ready")
    pg.wait_for_timeout(7000)
    check(pg.evaluate("document.getElementById('dimgSt').hidden"), "then the strip goes")
    check(pg.evaluate("document.querySelectorAll('#dlist li').length") > 3, "the lines are still there")
    check(not pg.evaluate("document.querySelector('.dpanel').classList.contains('imgside')"), "the card's room for it goes too")
    pg.close()

    # Quick clip: the same warning above its lines; once read, with nothing
    # picked, the lines load again.
    pg = b.new_page(viewport={"width": 412, "height": 915})
    pg.on("pageerror", lambda e: errs.append(str(e)))
    S.update(mode="reading", np=0)

    def np_(route):
        r = route.fetch()
        d = r.json()
        S["np"] += 1
        if S["np"] == 1:                  # the open (a reload after the read says nothing waits)
            d["subtitles"]["image_read"] = "reading"
            d["subtitles"]["image_read_sidecar"] = True
        route.fulfill(response=r, body=json.dumps(d))
    pg.route("**/api/now-playing/55?*", np_)
    pg.route("**/api/image-read?*", ir)
    pg.goto(f"http://127.0.0.1:{A.port}/#/")
    pg.wait_for_timeout(2000)
    pg.evaluate("location.hash = '#/quick/55'")
    pg.wait_for_selector("#qSide:not([hidden])", timeout=20000)
    pg.wait_for_timeout(2500)
    t = pg.inner_text("#qSide")
    import os
    if os.environ.get("SHOT"):
        pg.screenshot(path=os.environ["SHOT"])
    check("May be out of sync" in t and "Reading built-in subtitles" in t, f"Quick clip: the warning ({t!r})")
    check(pg.evaluate("document.querySelectorAll('#qList li[data-k]:not(.stop)').length") > 0, "Quick clip: the lines are there")
    S["mode"] = "ready"
    pg.wait_for_timeout(5000)
    check(S["np"] >= 2, "Quick clip: nothing picked, the lines load again")
    check(pg.evaluate("!document.getElementById('qSide') || document.getElementById('qSide').hidden"), "Quick clip: the warning goes")
    check(not errs, f"no page errors {errs}")
    b.close()
sys.exit(0 if ok else 1)
