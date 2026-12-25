"""Dev-only: the /admin page, phone and wide, against tools/mock_server.py.

    python3 tools/mock_server.py &
    python3 tools/admin_page_check.py [--shots DIR]

Adds one user (Sam) to the mock's auth database. Checks: the header and the
four sections in order, Background tasks open and the rest shut (a shut
Background tasks names open reports, amber); the status card's two tasks;
Task settings' two toggles with Recommended lines (Reading subtitles' and
Listening's switches and the model line are on the status card);
Reading subtitles switched on starts at once (no estimate) and back off; the
Max clip length picker (Recommended, Unlimited, Custom…) and a custom 0:27
saved on change with ✓ Saved; Sam's row: greyed defaults, a change tags Own
limits with the default under it, Reset to default limits relinks; the
owner's own limit turns Apply to owner into "Own limits"; Hardware
acceleration switched on with no GPU goes back off with the reason in red;
Diagnostics: no amber, Keep usage under Usage, Copy for bug report, the file
link; wide: one 560 px column. No page errors.
"""
import argparse
import json
import os
import sqlite3
import time
from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8765"
DB = "/tmp/mc-mock/config/s.db"
errs = []


def add_sam():
    con = sqlite3.connect(DB)
    now = time.time()
    con.execute("INSERT OR REPLACE INTO users (plex_id, username, first_seen, last_seen) VALUES ('222', 'Sam', ?, ?)",
                (now - 86400, now - 7200))
    con.execute("DELETE FROM user_limits")
    con.commit()
    con.close()


def save_mark_checks(pg):
    """The save mark: a ✓ left of the control that fades, never rewrapping the row; a
    spinner first only when the save is slow."""
    row = '[data-row="set-default_max_clip_seconds"]'
    box = lambda: pg.evaluate(f"(() => {{ const r = document.querySelector('{row}');"
                              " const l = r.querySelector('.l').getBoundingClientRect();"
                              " return [Math.round(l.width), Math.round(r.getBoundingClientRect().height)]; })()")
    pg.wait_for_selector(f"{row} .savemark.ok", timeout=4000)
    with_mark = box()
    assert pg.evaluate(f"getComputedStyle(document.querySelector('{row} .savemark')).position") == "absolute"
    gap, off = pg.evaluate(f"(() => {{ const r = document.querySelector('{row}'), m = r.querySelector('.savemark').getBoundingClientRect(),"
                           " c = r.querySelector('.val').getBoundingClientRect();"
                           " return [c.left - m.right, Math.abs((m.top + m.bottom) / 2 - (c.top + c.bottom) / 2)]; })()")
    assert 6 <= gap <= 10 and off <= 2, ("save mark isn't beside the control", gap, off)
    pg.wait_for_selector(f"{row} .savemark", state="detached", timeout=3000)
    assert box() == with_mark, ("row reflowed by the save mark", with_mark, box())
    # Slow save: spinner, then ✓; no spinner left behind
    def slow(route):
        time.sleep(0.9)
        route.continue_()
    pg.route("**/api/admin/settings", lambda r: slow(r) if r.request.method == "PUT" else r.continue_())
    pg.click('[data-setkey="default_max_clip_seconds"]')
    pg.wait_for_timeout(300)
    pg.click('dialog.tpsheet [data-custom]')
    pg.fill("dialog.tpsheet input", "0:30")
    pg.click("dialog.tpsheet [data-custom-set]")
    pg.wait_for_selector(f"{row} .savemark.wait", timeout=2000)
    pg.wait_for_selector(f"{row} .savemark.ok", timeout=4000)
    assert pg.locator(f"{row} .savemark").count() == 1
    pg.unroute("**/api/admin/settings")
    pg.wait_for_selector(f"{row} .savemark", state="detached", timeout=3000)
    # Quick save: no spinner flashes
    pg.evaluate("""window.__sawWait = false; new MutationObserver(ms => { for (const m of ms) for (const n of m.addedNodes)
      if (n.classList && n.classList.contains('wait')) window.__sawWait = true; })
      .observe(document.body, {childList: true, subtree: true});""")
    pg.click('[data-setkey="default_max_clip_seconds"]')
    pg.wait_for_timeout(300)
    pg.click('dialog.tpsheet [data-custom]')
    pg.fill("dialog.tpsheet input", "0:27")
    pg.click("dialog.tpsheet [data-custom-set]")
    pg.wait_for_selector(f"{row} .savemark.ok", timeout=4000)
    assert pg.evaluate("window.__sawWait || false") is False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", default="")
    a = ap.parse_args()

    def shot(pg, n):
        if a.shots:
            pg.screenshot(path=os.path.join(a.shots, n + ".png"), full_page=True)

    add_sam()
    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context(viewport={"width": 412, "height": 900}, color_scheme="dark")
        pg = ctx.new_page()
        pg.on("pageerror", lambda e: errs.append(str(e)))
        problems = {"rows": [{"fingerprint": "0123456789ab", "source": "export", "source_label": "Export",
                              "message": "Preview failed", "screen": "clip", "count": 2, "open": 2,
                              "first": time.time() - 9000, "last": time.time() - 7200, "accounts": ["222"],
                              "users": ["Sam"]}], "open_groups": 1, "on": True, "keep_days": 90}
        pg.route("**/api/admin/problems?*", lambda r: r.fulfill(status=200, body=json.dumps(problems),
                                                               headers={"content-type": "application/json"}))
        pg.route("**/api/admin/diagnostics/error/*", lambda r: r.fulfill(status=200, body="Media Clips error · Export",
                                                                         headers={"content-type": "text/plain"}))
        pg.goto(f"{URL}/admin")
        pg.evaluate("localStorage.removeItem('mc-admin-folds')")
        pg.evaluate("fetch('/api/admin/settings', {method: 'PUT', headers: {'Content-Type': 'application/json', 'X-Media-Clips': '1'},"
                    " body: JSON.stringify({values: {default_max_clip_seconds: null, apply_to_owner: null}})})")
        pg.reload()
        pg.wait_for_timeout(2500)
        assert pg.inner_text("h1") == "Admin settings"
        heads = pg.locator("section > h2 .fold-btn").all_inner_texts()
        assert [h.split("\n")[0].strip() for h in heads] == ["Background tasks", "User management", "Server settings", "Diagnostics"], heads
        exp = pg.locator("section > h2 .fold-btn").evaluate_all("bs => bs.map(b => b.getAttribute('aria-expanded'))")
        assert exp == ["true", "false", "false", "false"], exp
        assert "Server-wide" not in pg.inner_text("main")
        card = pg.inner_text("#ixBody .card")
        assert "Reading subtitles" in card and "Listening" in card, card
        assert pg.locator("#ixStop").count() == 0, "Stop now only while something runs"
        shot(pg, "1-default")

        # Task settings
        pg.click('[data-fold="c-tasks"]')
        ts = pg.inner_text("#f-c-tasks")
        for t in ("Image subtitles", "Run during playback", "Recommended: On."):
            assert t in ts, (t, ts)
        for t in ("Background index", "Match subtitles to audio"):
            assert t not in ts, (t, ts)
        assert "Switching on downloads a 480 MB speech model." in pg.inner_text("#ixBody .card"), "model line on Listening"
        # Run during playback: On is the stronger state
        d0 = pg.evaluate("fetch('/api/admin/index').then(r => r.json())")
        want_on = pg.get_attribute('[data-task="during"]', "aria-checked") != "true"
        pg.click('[data-task="during"]')
        pg.wait_for_timeout(600)
        d1 = pg.evaluate("fetch('/api/admin/index').then(r => r.json())")
        assert d1["worker"]["run_during_playback"] is want_on, (d0["worker"]["run_during_playback"], d1["worker"]["run_during_playback"])
        ts = pg.inner_text("#f-c-tasks")
        assert ("continue while" in ts) if want_on else ("pause while" in ts and "read immediately" in ts), ts
        pg.click('[data-task="during"]')
        pg.wait_for_timeout(600)
        assert pg.evaluate("fetch('/api/admin/index').then(r => r.json())")["worker"]["run_during_playback"] is (not want_on)
        pg.click("#matchInfo")
        assert "three 40 s stretches" in pg.inner_text("#ixBody .card")
        pg.click('[data-task="bg"]')
        pg.wait_for_timeout(600)
        d = pg.evaluate("fetch('/api/admin/index').then(r => r.json())")
        assert d["worker"]["scope"]["scope"] == "all", "Reading subtitles starts without an estimate"
        assert pg.get_attribute('[data-task="bg"]', "aria-checked") == "true"
        assert pg.locator("#ixStop").count() == 1 or d["worker"]["status"]["state"] in ("idle", "off"), "Stop now while it runs"
        shot(pg, "2-tasks-on")
        pg.click('[data-task="bg"]')
        pg.wait_for_timeout(600)
        d = pg.evaluate("fetch('/api/admin/index').then(r => r.json())")
        assert d["worker"]["scope"]["scope"] == "off"

        # User management: the Max clip length picker, a custom 0:27
        pg.click('[data-fold="s-us"]')
        pg.wait_for_timeout(300)
        pg.click('[data-setkey="default_max_clip_seconds"]')
        pg.wait_for_timeout(300)
        sheet = pg.inner_text("dialog.tpsheet")
        assert "Recommended" in sheet and "Unlimited" in sheet and "Custom…" in sheet, sheet
        shot(pg, "3-picker")
        pg.click('dialog.tpsheet [data-custom]')
        pg.fill("dialog.tpsheet input", "0:27")
        pg.click("dialog.tpsheet [data-custom-set]")
        pg.wait_for_function("document.querySelector('[data-setkey=\"default_max_clip_seconds\"]').textContent === '0:27'")
        assert pg.inner_text('[data-setkey="default_max_clip_seconds"]') == "0:27"
        save_mark_checks(pg)
        # Sam: defaults greyed, a change tags Own limits, Reset relinks
        pg.click('[data-user="222"] > .head')
        pg.wait_for_timeout(300)
        assert pg.get_attribute('[data-user="222"] [data-ulim="max_height"]', "class") == "val dim"
        pg.click('[data-user="222"] [data-ulim="max_height"]')
        pg.click('dialog.tpsheet .tp-row[data-v="1080"]')
        pg.wait_for_timeout(500)
        u = pg.inner_text('[data-user="222"]')
        assert "Own limits" in u and "Default 720p" in u and "1080p" in u, u
        assert "Remove access" in u and "Block" in u
        assert "forces reauthentication" in u and "sharing settings aren't changed" in u and "Sign out ends" not in u
        shot(pg, "4-user-open")
        pg.click('[data-user="222"] [data-uact="reset"]')
        pg.click('dialog.tpsheet [data-ask-yes]')          # the confirm sheet
        pg.wait_for_timeout(500)
        assert "Own limits" not in pg.inner_text('[data-user="222"]')
        # The owner's own limit
        pg.click('[data-user="1"] > .head')
        pg.wait_for_timeout(300)
        pg.click('[data-user="1"] [data-ulim="confirm_above_seconds"]')
        pg.click('dialog.tpsheet .tp-row[data-v="120"]')
        pg.wait_for_timeout(600)
        assert "Own limits" in pg.inner_text('[data-user="1"]')
        assert "Own limits" in pg.inner_text('[data-row="set-apply_to_owner"]')
        pg.click('[data-user="1"] [data-uact="reset"]')
        pg.click('dialog.tpsheet [data-ask-yes]')
        pg.wait_for_timeout(500)
        assert pg.locator('[data-row="set-apply_to_owner"] .tog').count() == 1
        pg.evaluate("fetch('/api/admin/settings', {method: 'PUT', headers: {'Content-Type': 'application/json', 'X-Media-Clips': '1'}, body: JSON.stringify({values: {default_max_clip_seconds: null}})})")

        # Server settings: Hardware acceleration with no GPU
        pg.click('[data-fold="s-srv"]')
        pg.wait_for_timeout(300)
        t = pg.locator("[data-hw]")
        if t.get_attribute("aria-checked") == "true":
            t.click()
            pg.wait_for_timeout(800)
        # While the test runs (slowed here): the switch stays where it was tapped, the Encoder row is
        # already there, no extra line grows the row, a second tap does nothing (a switch that waited for
        # the answer would snap back off for the length of the test, then flip)
        pg.evaluate("""(() => { const f = window.fetch; window.__hwPuts = 0;
          window.fetch = (u, o) => { if (o && o.method === 'PUT' && String(u).endsWith('/api/admin/hardware')) {
            window.__hwPuts++; return new Promise(r => setTimeout(r, 1200)).then(() => f(u, o)); } return f(u, o); }; })()""")
        pg.click("[data-hw]")
        pg.wait_for_timeout(150)
        assert pg.get_attribute("[data-hw]", "aria-checked") == "true"
        assert pg.locator('[data-row="set-encoder"]').count() == 1
        assert "Testing" not in pg.inner_text("#srvRows")
        pg.click("[data-hw]", force=True)
        pg.wait_for_timeout(150)
        assert pg.get_attribute("[data-hw]", "aria-checked") == "true" and pg.evaluate("window.__hwPuts") == 1
        pg.wait_for_selector('[data-row="set-hardware_acceleration"] .savemark.wait', timeout=1500)
        # (a mock left with the last run's failure already says "Switched back off": wait for the answer)
        pg.wait_for_function("document.querySelector('[data-hw]').getAttribute('aria-checked') === 'false'", timeout=10000)
        assert "Switched back off" in pg.inner_text("#srvRows"), pg.inner_text("#srvRows")
        assert pg.get_attribute("[data-hw]", "aria-checked") == "false"
        assert "24 hours" in pg.inner_text("#srvRows")
        shot(pg, "5-server")

        # Diagnostics
        pg.click('[data-fold="s-dg"]')
        pg.click('[data-fold="c-err"]')
        pg.wait_for_timeout(300)
        cls = pg.get_attribute("#errCount", "class")
        assert cls == "count", f"grey count, never amber: {cls}"
        pg.click('[data-pract="copy"]')
        pg.wait_for_timeout(500)
        txt = pg.inner_text('[data-fp="0123456789ab"]')
        assert "✓ Copied" in txt or "Media Clips error · Export" in txt, txt
        pg.click('[data-fold="c-usage"]')
        assert "Keep usage" in pg.inner_text("#ugFold")
        assert pg.get_attribute("#diagDl", "href") == "/api/admin/diagnostics"
        assert pg.evaluate("fetch('/api/admin/diagnostics').then(r => r.text())").startswith("# Media Clips diagnostics")
        shot(pg, "6-diag")

        # A shut Background tasks names open reports (amber).
        pg.route("**/api/admin/index", lambda r: (lambda resp: r.fulfill(response=resp, body=json.dumps(
            {**resp.json(), "counts": {**resp.json()["counts"], "reports_open": 3}}), headers={**resp.headers}))(r.fetch()))
        pg.reload()
        pg.wait_for_timeout(2000)
        pg.click('[data-fold="s-bg"]')
        assert pg.inner_text("#bgBadge") == "3 reports", pg.inner_text("#bgBadge")
        pg.click('[data-fold="s-bg"]')
        assert pg.inner_text("#bgBadge") == ""
        pg.close()

        # Wide: one centred 560 px column.
        pg = ctx.new_page()
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.set_viewport_size({"width": 1280, "height": 900})
        pg.goto(f"{URL}/admin")
        pg.wait_for_timeout(1500)
        w = pg.evaluate("document.querySelector('main').getBoundingClientRect().width")
        assert abs(w - 560) < 1, w
        shot(pg, "7-wide")
        b.close()
    assert not errs, errs
    print("admin check: ok")


if __name__ == "__main__":
    main()
