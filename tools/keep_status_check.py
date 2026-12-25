"""Dev-only: Keep in vault's status on the Done screen, against
tools/mock_server.py with faked job routes, as tools/done_screen_check.py
does.

    python3 tools/mock_server.py &
    python3 tools/keep_status_check.py

1. A keep that re-encodes; its first status request fails with a 500: the
   keep area doesn't say In vault, and a later "done" does.
2. Its status answers 404 (a restart forgot it): Keep in vault comes back
   with a note, not In vault.
3. Its status answers error: Keep in vault comes back with the reason.
4. While the keep runs, Adjust clip is held (disabled), not Clip another part.
5. A keep already on the clip when the screen opens, now unknown (404):
   In vault (a job's record is pruned after a day).
"""
import json
import sys
from playwright.sync_api import sync_playwright

sys.path.insert(0, __import__("os").path.dirname(__file__))
from done_screen_check import job, URL   # noqa: E402


def main():
    errs = []

    def check(ok, msg):
        print(("ok   " if ok else "FAIL ") + msg)
        if not ok:
            errs.append(msg)

    with sync_playwright() as p:
        b = p.chromium.launch()

        def run(kept_answers, start_kept=None):
            """kept_answers: list of (status, body) for /api/jobs/kk; the last repeats."""
            pg = b.new_page(viewport={"width": 412, "height": 915})
            pg.on("pageerror", lambda e: errs.append(f"page error: {e}"))
            n = {"k": 0}

            def jobs_route(r):
                path = r.request.url.split("?")[0]
                if r.request.method == "POST" and path.endswith("/keep"):
                    return r.fulfill(status=200, content_type="application/json",
                                     body=json.dumps(job("kk", dest="vault", state="encoding", progress=0.3)))
                jid = path.rstrip("/").split("/")[-1]
                if jid == "kk":
                    st, body = kept_answers[min(n["k"], len(kept_answers) - 1)]
                    n["k"] += 1
                    return r.fulfill(status=st, content_type="application/json", body=json.dumps(body))
                return r.fulfill(status=200, content_type="application/json",
                                 body=json.dumps(job(jid, kept_job=start_kept)))
            pg.route("**/api/jobs/**", jobs_route)
            pg.route("**/api/auth/me", lambda r: (lambda resp: r.fulfill(response=resp, body=json.dumps(
                {**resp.json(), "admin": True})))(r.fetch()))
            pg.goto(URL + "/")
            pg.wait_for_timeout(800)
            pg.evaluate("location.hash = '#/done/ab12/lib/700'")
            pg.wait_for_selector("#done .dcard", timeout=8000)
            pg.wait_for_timeout(500)
            if not start_kept:
                pg.click("#keepBtn")
                pg.wait_for_timeout(400)
            return pg

        area = lambda pg: pg.evaluate("(document.getElementById('keepArea') || {}).textContent || ''")
        err500 = (500, {"error": "Server error"})
        done = (200, job("kk", dest="vault", state="done"))
        pg = run([err500, done])
        nav = pg.evaluate("(() => { const b = document.getElementById('adjBtn'); return b ? b.disabled : null; })()")
        check(nav is True, f"4 Adjust clip held while keeping (disabled: {nav})")
        pg.wait_for_timeout(1500)
        check("In vault" not in area(pg), f"1 a 500 isn't In vault: {area(pg)!r}")
        pg.wait_for_timeout(3500)
        check("In vault" in area(pg), f"1 then done: In vault: {area(pg)!r}")
        pg.close()
        pg = run([(404, {"error": "unknown clip"})])
        pg.wait_for_timeout(1800)
        check(pg.locator("#keepBtn").count() == 1 and "restarted" in area(pg), f"2 404 after a keep here: Keep back: {area(pg)!r}")
        pg.close()
        pg = run([(200, job("kk", dest="vault", state="error", error="Encode failed"))])
        pg.wait_for_timeout(1800)
        check(pg.locator("#keepBtn").count() == 1 and "Encode failed" in area(pg), f"3 error: Keep back with the reason: {area(pg)!r}")
        pg.close()
        pg = run([(404, {"error": "unknown clip"})], start_kept="kk")
        pg.wait_for_timeout(1500)
        check("In vault" in area(pg), f"5 an old keep, now unknown: In vault: {area(pg)!r}")
        pg.close()
        b.close()
    print("PASS" if not errs else f"FAIL: {errs}")
    sys.exit(1 if errs else 0)


if __name__ == "__main__":
    main()
