"""Dev-only: the ⓘ's Label track form keeps a value picked in its sheet
(if closing the sheet closed the form with it, Save label would save Not
labelled), against tools/mock_server.py.

    python3 tools/mock_server.py &
    python3 tools/label_pick_check.py

Wide and phone layouts: open the ⓘ → Label track, pick Dialogue in the
Track is sheet: the form stays open, Track is reads Dialogue, For voices
shows; then Back (the browser's) closes the form, not the screen.
"""
from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8765"
errs = []


def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        errs.append(msg)


with sync_playwright() as p:
    b = p.chromium.launch()
    for name, vp in [("wide", (1432, 900)), ("phone", (412, 915))]:
        pg = b.new_page(viewport={"width": vp[0], "height": vp[1]})
        pg.on("pageerror", lambda e: errs.append(f"page error: {e}"))
        pg.goto(f"{URL}/#/clip/now/55?range=60-63")
        pg.wait_for_selector("#dinfoBtn", state="attached", timeout=20000)
        pg.wait_for_timeout(2500)
        if name == "phone":
            pg.evaluate("() => { const b = [...document.querySelectorAll('button')].find(x => x.textContent.trim() === 'Find'); if (b) b.click(); }")
            pg.wait_for_timeout(800)
        pg.click("#dinfoBtn"); pg.wait_for_timeout(500)
        lab = pg.locator("#dinfoPop [data-dview='label']")
        if not lab.count():
            check(False, f"{name}: no Label track row in the ⓘ")
            pg.close(); continue
        lab.click(); pg.wait_for_timeout(600)
        pg.evaluate("() => document.getElementById('tlKind')._tpBtn.click()"); pg.wait_for_timeout(600)
        pg.click(".tp-row[data-v='dialogue']"); pg.wait_for_timeout(900)
        st = pg.evaluate("""() => { const k = document.getElementById('tlKind'), a = document.getElementById('tlAudioRow');
          return {form: !!k && !document.getElementById('dinfoSub').hidden, kind: k ? k.value : null, voices: a ? !a.hidden : null, hash: location.hash}; }""")
        check(st["form"] and st["kind"] == "dialogue" and st["voices"], f"{name}: pick kept, form open, For voices shown: {st}")
        sent = []
        pg.route("**/api/admin/index/track-label", lambda r: (sent.append(r.request.post_data_json), r.fulfill(status=200, json={"ok": True})))
        pg.click("#tlSave"); pg.wait_for_timeout(800)
        check(len(sent) == 1 and sent[0].get("script") in ("dub", "translation"), f"{name}: Save label sends a Dialogue label: {sent}")
        pg.unroute("**/api/admin/index/track-label")
        pg.evaluate("() => document.querySelector('#dinfoPop [data-dview=\"label\"]') && document.querySelector('#dinfoPop [data-dview=\"label\"]').click()")
        pg.wait_for_timeout(600)
        pg.go_back(); pg.wait_for_timeout(900)
        st2 = pg.evaluate("() => ({form: !document.getElementById('dinfoSub').hidden, hash: location.hash})")
        check(not st2["form"] and st2["hash"].startswith("#/clip/"), f"{name}: Back closes the form, stays on the screen: {st2}")
        pg.close()
    b.close()

print("\n" + ("All passed." if not errs else f"{len(errs)} failed:\n  " + "\n  ".join(errs)))
