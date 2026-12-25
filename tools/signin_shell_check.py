"""Dev-only: the sign-in screen on plain HTTP and Sign out starting a fresh
page, against tools/mock_server.py.

    python3 tools/mock_server.py &
    python3 tools/signin_shell_check.py

 1. Served as http://clips.lan:8765 (a LAN name, mapped to the mock) and on
    http://127.0.0.1: plain HTTP on the owner's own network. The sign-in
    screen makes a PIN and shows no HTTPS message.
 2. The same page as a proxy would pass it on from outside (plain HTTP, an
    outside address): the screen says HTTPS is needed, and asks once.
 3. Account menu → Sign out reloads the page (a marker set on window is gone).
 4. The sign-in ended from elsewhere, Keep usage on: the open page shows the
    sign-in screen on the server's 409, and sends no usage from there.
"""
import sys
from playwright.sync_api import sync_playwright

PORT = 8765


def main():
    errs = []

    def check(ok, msg):
        print(("ok   " if ok else "FAIL ") + msg)
        if not ok:
            errs.append(msg)

    with sync_playwright() as p:
        b = p.chromium.launch(args=["--host-resolver-rules=MAP clips.lan 127.0.0.1"])
        for host, outside in (("clips.lan", False), ("127.0.0.1", False), ("clips.lan", True)):
            ctx = b.new_context(viewport={"width": 412, "height": 900}, extra_http_headers=(
                {"X-Real-IP": "203.0.113.7", "X-Forwarded-Proto": "http"} if outside else {}))
            pg = ctx.new_page()
            pins = []
            pg.on("request", lambda r: pins.append(r.url) if "/api/auth/pin" in r.url and r.method == "POST" else None)
            if not outside:                               # from outside, the server's own refusal is the point
                pg.route("**/api/auth/pin", lambda route: route.fulfill(status=200, content_type="application/json",
                                                                        body='{"url":"https://app.plex.tv/x","state":"pending"}'))
            pg.goto(f"http://{host}:{PORT}/")
            pg.wait_for_timeout(1500)
            pg.evaluate("async () => { const m = await import('/js/account.js'); m.SignIn.show(); }")
            pg.wait_for_timeout(800)
            msg = (pg.text_content("#signMsg") or "").strip()
            hidden = pg.evaluate("document.getElementById('signMsg').hidden")
            if outside:
                check("needs HTTPS from outside" in msg and not hidden, f"[{host}, from outside] HTTPS message shown ({msg!r})")
                pg.wait_for_timeout(6500)                 # past the first retry delay
                check(len(pins) == 1, f"[{host}, from outside] asked once, no retry ({len(pins)})")
            else:
                check("HTTPS" not in msg, f"[{host}] no HTTPS message ({msg!r})")
                check(len(pins) >= 1, f"[{host}] a PIN is made ({len(pins)})")
            ctx.close()
        # Sign out: a fresh page.
        pg = b.new_page(viewport={"width": 412, "height": 900})
        def me(route):
            import json
            r = route.fetch()
            body = r.json()
            body.update(auth=True, username=body.get("username") or "alex")
            route.fulfill(response=r, body=json.dumps(body))
        pg.route("**/api/auth/me", me)
        pg.route("**/api/auth/logout", lambda route: route.fulfill(status=200, content_type="application/json", body='{"ok":true}'))
        pg.goto(f"http://127.0.0.1:{PORT}/")
        pg.wait_for_timeout(1500)
        pg.evaluate("window.__marker = 1")
        btn = pg.locator(".acct-btn, #acctBtn, [aria-haspopup=menu]").first
        if btn.count():
            btn.click()
            pg.wait_for_timeout(300)
            with pg.expect_navigation(timeout=5000):
                pg.click("#signOut")
            pg.wait_for_timeout(800)
            check(pg.evaluate("window.__marker === undefined"), "Sign out reloaded the page")
        else:
            check(False, "account button not found")
        # Signed out from elsewhere, with usage recorded.
        pg = b.new_page(viewport={"width": 412, "height": 900})
        gone, late = [False], []
        def me_usage(route):
            import json
            r = route.fetch()
            route.fulfill(response=r, body=json.dumps({**r.json(), "usage": True}))
        pg.route("**/api/auth/me", me_usage)
        def refuse(route):
            if gone[0]:
                route.fulfill(status=409, content_type="application/json",
                              body='{"error": "Sign in to continue.", "code": "signed_out"}')
            else:
                route.continue_()
        for p_ in ("**/api/recent", "**/api/now-playing"):
            pg.route(p_, refuse)
        pg.route("**/api/auth/pin", lambda route: route.fulfill(status=200, content_type="application/json",
                                                                body='{"url":"about:blank#","state":"pending"}'))
        pg.goto(f"http://127.0.0.1:{PORT}/")
        pg.wait_for_selector("#acctBtn")
        pg.on("request", lambda r: late.append(r.url) if gone[0] and "/api/telemetry" in r.url else None)
        gone[0] = True
        pg.wait_for_selector("#plexBtn", timeout=15000)
        check(True, "a 409 signed_out shows the sign-in screen")
        for hidden in (True, False, True):                 # Plex opens over it, back, away again
            pg.click("#plexBtn")
            pg.evaluate("v => { Object.defineProperty(document, 'hidden', {configurable: true, get: () => v});"
                        " document.dispatchEvent(new Event('visibilitychange')); }", hidden)
            pg.wait_for_timeout(300)
        pg.wait_for_timeout(16000)                         # past the usage timer
        check(not late, f"no usage sent from the sign-in screen ({len(late)})")
        b.close()
    print("PASS" if not errs else f"FAIL: {errs}")
    sys.exit(1 if errs else 0)


if __name__ == "__main__":
    main()
