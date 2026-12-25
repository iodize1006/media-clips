"""Dev-only: Usage never names a tap by a title or dialogue line,
against tools/mock_server.py.

    python3 tools/mock_server.py &
    python3 tools/usage_label_check.py

Turns Usage on for the page (/api/auth/me answered with usage: true), searches,
taps a result's ⋯ button, a result row and a dialogue line, then reads
what the page sends to /api/telemetry: no tap target may carry a title or
a line's words. Chrome buttons (Search, History) still go by their names.
"""
import json
import sys
from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8765"
WORDS = ("Harbor", "Lighthouse", "lighthouse", "Long Quiet", "storm", "Meet me")


def main():
    errs, sent = [], []

    def check(ok, msg):
        print(("ok   " if ok else "FAIL ") + msg)
        if not ok:
            errs.append(msg)

    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 412, "height": 900}, has_touch=True)
        pg.on("pageerror", lambda e: errs.append(f"pageerror: {e}"))

        def me(route):
            r = route.fetch()
            body = r.json()
            body["usage"] = True
            route.fulfill(response=r, body=json.dumps(body))
        pg.route("**/api/auth/me", me)

        def tele(route):
            try:
                sent.extend(json.loads(route.request.post_data or "{}").get("events") or [])
            except ValueError:
                pass
            route.fulfill(status=200, content_type="application/json", body='{"events":0,"errors":0,"usage":true}')
        pg.route("**/api/telemetry", tele)
        pg.goto(URL + "/")
        pg.wait_for_timeout(1500)
        pg.evaluate("""async () => { const m = await import('/js/account.js'); return !!(m.Me.user && m.Me.user.usage); }""")
        # Search for dialogue and titles.
        pg.goto(URL + "/#/search")
        pg.wait_for_timeout(800)
        box = pg.locator("input[type=search]").first
        box.fill("lighthouse")
        box.press("Enter")
        pg.wait_for_timeout(2500)
        tapped = 0
        for sel in (".sr-menu-btn", "a.sr-line", "a.row"):
            loc = pg.locator(sel).first
            if loc.count():
                try:
                    loc.click(timeout=3000, no_wait_after=True)
                    tapped += 1
                    pg.wait_for_timeout(500)
                    pg.keyboard.press("Escape")
                    if not pg.url.endswith("#/search") and "search" not in pg.url:
                        pg.go_back()
                        pg.wait_for_timeout(800)
                except Exception as e:
                    print("note: couldn't tap", sel, e)
        check(tapped >= 2, f"tapped {tapped} result elements")
        pg.evaluate("window.dispatchEvent(new Event('pagehide'))")
        pg.wait_for_timeout(800)
        taps = [e.get("target") for e in sent if e.get("kind") in ("tap", "rage")]
        print("tap targets:", taps)
        check(len(taps) >= tapped, "the taps were recorded")
        leaks = [t for t in taps if t and any(w.lower() in t.lower() for w in WORDS)]
        check(not leaks, f"no title or line words in tap names ({leaks})")
        b.close()
    print("PASS" if not errs else f"FAIL: {errs}")
    sys.exit(1 if errs else 0)


if __name__ == "__main__":
    main()
