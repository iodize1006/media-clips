"""Dev-only: the Settings screen's layout, against
tools/mock_server.py, /api/seen stubbed with 14 marks.

    python3 tools/mock_server.py &
    python3 tools/settings_layout_check.py [--shots DIR]

1. Sections in order Editor, Spoilers, Dialogue; Editor holds burn-in,
   resolution and attribution (no Hide spoilers); Spoilers holds Hide
   spoilers and Seen marks.
2. Editor opens on every visit, even after it was closed; the others
   remember.
3. Seen marks are folded; opened, they're grouped by title A to Z (each
   title once), with a filter over 10 marks that narrows by title.
4. Spoilers' summary: "Spoilers hidden · 14 seen marks".
"""
import argparse
import json
import os
from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8765"
MARKS = ([{"rating_key": 100 + i, "level": "season", "title": "Crown of Salt", "label": f"Season {i}"} for i in (1, 2, 3)]
         + [{"rating_key": 200 + i, "level": "episode", "title": t, "label": l} for i, (t, l) in enumerate([
             ("Ashfall", "S01E03"), ("Breaking Tide", "Whole show"), ("Saltmarsh", "Movie"), ("Zinnia Stories", "S02E01"),
             ("Ashfall", "S01E09"), ("Puddle", "Season 2"), ("Glass Bridge: Tollkeepers", "Whole show"), ("Undertow", "Movie"),
             ("Mink", "S03E04"), ("Vashti", "Seen up to S01E06"), ("Bridgewater Special", "Movie")])])
errs = []


def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        errs.append(msg)


ap = argparse.ArgumentParser()
ap.add_argument("--shots", default="")
a = ap.parse_args()
with sync_playwright() as p:
    b = p.chromium.launch()
    pg = b.new_page(viewport={"width": 390, "height": 844}, device_scale_factor=2)
    pg.on("pageerror", lambda e: errs.append(f"page error: {e}"))
    pg.route("**/api/seen", lambda r: r.fulfill(status=200, content_type="application/json", body=json.dumps({"marks": MARKS})) if r.request.method == "GET" else r.continue_())
    pg.goto(f"{URL}/#/settings")
    pg.wait_for_timeout(2500)
    secs = pg.evaluate("[...document.querySelectorAll('.set-sec')].map(s => [s.dataset.sec, s.querySelector('.set-sec-h b').textContent, s.querySelector('.set-sec-h').getAttribute('aria-expanded')])")
    print(secs)
    check([s[1] for s in secs] == ["Editor", "Spoilers", "Dialogue"], "order: Editor, Spoilers, Dialogue")
    check(secs[0][2] == "true", "Editor open")
    ed = pg.evaluate("Object.fromEntries(['burnIn','resDefault','attrib','spoilers'].map(k => [k, !!document.querySelector('#sec-editor [data-key=\"' + k + '\"]')]))")
    check(ed == {"burnIn": True, "resDefault": True, "attrib": True, "spoilers": False}, f"Editor holds burn-in, resolution, attribution only {ed}")
    check(pg.evaluate("!!document.querySelector('#sec-spoilers [data-key=\"spoilers\"]') && !!document.querySelector('#sec-spoilers .seen-t')"), "Spoilers holds Hide spoilers and Seen marks")
    check(pg.evaluate("document.querySelector('.set-sec[data-sec=\"spoilers\"] .set-sum').textContent") == "Spoilers hidden · 14 seen marks", "Spoilers summary")
    if a.shots:
        os.makedirs(a.shots, exist_ok=True); pg.screenshot(path=os.path.join(a.shots, "settings.png"))
    # 2: Editor reopens each visit, Spoilers remembers
    pg.click('.set-sec[data-sec="editor"] .set-sec-h'); pg.wait_for_timeout(400)
    pg.click('.set-sec[data-sec="spoilers"] .set-sec-h'); pg.wait_for_timeout(400)
    pg.goto(f"{URL}/#/"); pg.wait_for_timeout(1200); pg.goto(f"{URL}/#/settings"); pg.wait_for_timeout(2000)
    st = pg.evaluate("[...document.querySelectorAll('.set-sec')].map(s => s.querySelector('.set-sec-h').getAttribute('aria-expanded'))")
    check(st[0] == "true" and st[1] == "true", f"Editor open again after closing; Spoilers remembered open {st}")
    # 3: Seen marks
    check(pg.locator('[data-adv-b="seen"]').is_hidden(), "Seen marks folded")
    pg.click(".seen-t"); pg.wait_for_timeout(400)
    titles = pg.evaluate("[...document.querySelectorAll('.seen-list > li.seen-g > .t')].map(t => t.textContent)")
    print(titles)
    check(titles == sorted(set(m["title"] for m in MARKS), key=str.lower), "grouped by title A to Z, each once")
    check(pg.evaluate("document.querySelectorAll('.seen-list > li.seen-g')[0] && [...document.querySelectorAll('.seen-g')].find(g => g.querySelector('.t').textContent === 'Crown of Salt').querySelectorAll('ul li').length") == 3, "Crown of Salt's three marks under it")
    pg.fill("#seenQ", "crown")
    pg.wait_for_timeout(200)
    check(pg.evaluate("[...document.querySelectorAll('.seen-list > li.seen-g > .t')].map(t => t.textContent)") == ["Crown of Salt"], "filter: \"crown\" leaves Crown of Salt")
    pg.fill("#seenQ", "idge")
    pg.wait_for_timeout(200)
    check(len(pg.evaluate("[...document.querySelectorAll('.seen-g')]")) == 2, "filter: \"idge\" finds both Bridge titles (inside words)")
    pg.fill("#seenQ", "")
    pg.wait_for_timeout(200)
    if a.shots:
        pg.locator('.set-sec[data-sec="spoilers"]').screenshot(path=os.path.join(a.shots, "spoilers.png"))
    b.close()
print("\nall passed" if not errs else f"\n{len(errs)} failed")
raise SystemExit(1 if errs else 0)
