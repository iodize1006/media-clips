"""Dev-only: Clip options' Set as default, against
tools/mock_server.py.

    python3 tools/mock_server.py &
    python3 tools/set_default_check.py

1. Hidden while the clip matches what a fresh open gives.
2. Attribution switched: "Set as default" with "New clips: Attribution on";
   a resolution change adds "≤1080p".
3. A tap saves those into the gear's settings, and the row reads
   "✓ Defaults updated" with Settings › (#/settings).
4. Changing something again brings Set as default back; GIF hides it.
5. The Clip screen's ‹ History and Reset text sit level.
6. Settings › then Settings' top-left back (and the gear) return to the
   clip, not History; from History the gear's Settings still says ‹ History.
"""
from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8765"
errs = []


def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        errs.append(msg)


ROW = "() => { const r = document.getElementById('defRow'); return r.hidden ? null : r.innerText.replace(/\\s+/g, ' ').trim(); }"
SET = "async () => { const {Settings} = await import('/js/util.js'); return [Settings.get('attrib'), Settings.get('resDefault'), Settings.get('burnIn')]; }"

with sync_playwright() as p:
    b = p.chromium.launch()
    pg = b.new_page(viewport={"width": 390, "height": 844})
    pg.on("pageerror", lambda e: errs.append(f"page error: {e}"))
    pg.goto(f"{URL}/#/clip/now/55?range=60-63")
    pg.wait_for_timeout(5000)
    before = pg.evaluate(SET)
    pg.click("#advSum")
    pg.wait_for_timeout(700)
    check(pg.evaluate(ROW) is None, "hidden while the clip matches the defaults")
    pg.click("#atRow .switch") if pg.locator("#atRow .switch").is_visible() else pg.evaluate("() => document.getElementById('atSwitch').click()")
    pg.wait_for_timeout(300)
    r = pg.evaluate(ROW)
    check(r and r.startswith("Set as default") and "Attribution on" in r, f"attribution changed: {r!r}")
    opts = pg.evaluate("[...document.getElementById('resSel').options].map(o => o.value)")
    up = [o for o in opts if o != pg.evaluate("document.getElementById('resSel').value")]
    if up:
        pg.evaluate("v => { const s = document.getElementById('resSel'); s.value = v; s.dispatchEvent(new Event('change', {bubbles: true})); }", up[0])
        pg.wait_for_timeout(300)
        r = pg.evaluate(ROW)
        check(r and f"≤{up[0]}p" in r, f"resolution changed too: {r!r}")
    pg.click("#defBtn")
    pg.wait_for_timeout(300)
    after = pg.evaluate(SET)
    r = pg.evaluate(ROW)
    check(after[0] == "on" and (not up or after[1] == up[0]) and after[2] == before[2], f"saved: {before} -> {after}")
    check(r and r.startswith("✓ Defaults updated") and pg.evaluate("document.querySelector('#defRow a.setdef-go').getAttribute('href')") == "#/settings", f"after the tap: {r!r}")
    pg.evaluate("() => document.getElementById('atSwitch').click()")
    pg.wait_for_timeout(300)
    r = pg.evaluate(ROW)
    check(r and r.startswith("Set as default") and "Attribution off" in r, f"changed again: {r!r}")
    pg.keyboard.press("Escape")
    pg.wait_for_timeout(500)
    pg.click("#fmtChip button[data-fmt=gif]")
    pg.wait_for_timeout(1500)
    check(pg.evaluate(ROW) is None, "GIF: hidden")
    pg.evaluate("() => { document.getElementById('draftBox').hidden = false; }")
    mid = pg.evaluate("""() => { const c = el => { const g = document.createRange(); g.selectNodeContents(el); const r = g.getBoundingClientRect(); return (r.top + r.bottom) / 2; };
      return [c(document.querySelector('.topnav .back')), c(document.getElementById('freshBtn'))]; }""")
    check(abs(mid[0] - mid[1]) < .6, f"‹ History and Reset level {mid}")

    # 6. Back from Settings opened off a clip.
    pg2 = b.new_page(viewport={"width": 390, "height": 844})
    pg2.on("pageerror", lambda e: errs.append(f"page error: {e}"))
    pg2.goto(f"{URL}/#/")
    pg2.wait_for_timeout(2500)
    pg2.click("#gear")
    pg2.wait_for_timeout(1200)
    lab = pg2.evaluate("document.querySelector('.set-bar .back').textContent")
    check(lab.strip() == "‹ History", f"from History: {lab!r}")
    pg2.click(".set-bar .back")
    pg2.wait_for_timeout(1200)
    for via in ("back", "gear"):
        pg2.evaluate("() => { location.hash = '#/clip/now/55?range=60-63'; }")
        pg2.wait_for_timeout(4000)
        clip = pg2.evaluate("location.hash")
        pg2.evaluate("() => { location.hash = '#/settings'; }")
        pg2.wait_for_timeout(1200)
        a = pg2.evaluate("() => { const a = document.querySelector('.set-bar .back'); return [a.textContent.trim(), a.getAttribute('href'), document.getElementById('gear').getAttribute('href')]; }")
        check(a[0] == "‹ Clip" and a[1] == clip and a[2] == clip, f"from a clip: {a}")
        pg2.click(".set-bar .back" if via == "back" else "#gear")
        pg2.wait_for_timeout(2500)
        h = pg2.evaluate("location.hash")
        check(h == clip and pg2.locator("#advSum").count() == 1, f"{via}: back on the clip ({h})")
        pg2.evaluate("() => { location.hash = '#/'; }")
        pg2.wait_for_timeout(1500)
    b.close()
print("\nall passed" if not errs else f"\n{len(errs)} failed")
raise SystemExit(1 if errs else 0)
