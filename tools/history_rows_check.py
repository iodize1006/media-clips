#!/usr/bin/env python3
"""History's rows in a real browser: repeat plays fold (two weeks, across
pages, across a replaced file), and rows without a play open as library
items with Back to History.

    python3 tools/mock_server.py --h264 --no-tautulli --port 8791 --tmp /tmp/mc-mock-h264 &
    python3 tools/history_rows_check.py http://127.0.0.1:8791
"""
import json
import sys

from playwright.sync_api import sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8791"
DAY = 86400
NOW = 1_790_000_000


def play(n, key, days, was=None):
    return {"row_id": n, "at": NOW - int(days * DAY), "title_key": str(key), "rating_key": was or key, "media_type": "movie",
            "title": f"Film {key}", "label": "2019", "watched": "2026-10-01T10:00-07:00", "percent": 100, "removed": False,
            "poster": f"/api/poster/{key}"}


PAGES = {"": {"rows": [play(1, 10, 0), play(2, 11, 1), play(3, 10, 2), play(4, 10, 14)], "next": "a"},
         # A page that only folds: the list must still go on by itself.
         "a": {"rows": [play(5, 11, 14.5, was=5), play(6, 10, 13.9)], "next": "b"},
         "b": {"rows": [play(7, 10, 15), play(8, 11, 16), play(9, 10, 28)], "next": None}}
WANT = ["1", "2", "7", "8"]

bad = []


def check(what, ok, got=""):
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f": {got}"))
    if not ok:
        bad.append(what)


with sync_playwright() as p:
    b = p.chromium.launch(executable_path="/usr/bin/google-chrome")
    pg = b.new_page(viewport={"width": 412, "height": 880})
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))

    def answer(route):
        q = route.request.url.split("after=")[1].split("&")[0] if "after=" in route.request.url else ""
        route.fulfill(content_type="application/json", body=json.dumps(PAGES[q]))
    pg.route("**/api/history?*", answer)
    pg.route("**/api/history", answer)
    pg.goto(BASE)
    pg.wait_for_selector("#hist .row")
    pg.wait_for_timeout(1200)
    ids = pg.eval_on_selector_all("#hist .row", "els => els.map(e => e.dataset.id)")
    check("plays within two weeks are one row, a later rewatch its own", ids == WANT, ids)
    check("the row links to the play itself", pg.locator("#hist a.row").first.get_attribute("href") == "#/clip/row/1/10")

    pg.unroute("**/api/history?*")
    pg.unroute("**/api/history")
    pg.reload()
    pg.wait_for_selector("#hist .row")
    for i in range(pg.locator("#hist a.row").count()):
        a = pg.locator("#hist a.row").nth(i)
        href, title = a.get_attribute("href"), a.locator(".t").inner_text()
        check(f"{title}: a library item", href.startswith("#/clip/lib/") and href.endswith("?from=history"), href)
        a.click()
        pg.wait_for_selector("#navTitle", state="attached")
        pg.wait_for_timeout(1500)
        back = pg.locator(".topnav .back")
        check(f"{title}: opens, Back reads History", back.inner_text() == "‹ History" and not pg.locator("#clip .msg.err").count(),
              back.inner_text() + " " + pg.locator("#clip").inner_text()[:100])
        back.click()
        pg.wait_for_selector("#hist .row")
    check("no page errors", not errs, errs)
    b.close()
sys.exit(1 if bad else 0)
