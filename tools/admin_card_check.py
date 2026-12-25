"""Dev-only: /admin's Reading subtitles card heads, against
tools/mock_server.py. The worker's status in /api/admin/index is rewritten
in the browser per case.

    python3 tools/mock_server.py &
    python3 tools/admin_card_check.py

1. Reading with something playing and nothing letting it run through:
   `Reading subtitles · Pauses after this title`; not with Run anyway.
2. Planning a pass: `Checking the library · 4,200 of 21,000 files`,
   and plain `Checking the library` before the first batch is priced.
3. Up next: titles opened (`Opened`) and Read again above Index next's, no ✕.
"""
import json
import os
import shutil
from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8765"
HEAD = "() => document.querySelector('.task .lead').textContent.trim()"


def main():
    errs = []
    with sync_playwright() as p:
        exe = shutil.which("google-chrome") if not os.environ.get("PW_BUNDLED") else None
        b = p.chromium.launch(executable_path=exe) if exe else p.chromium.launch()

        def head(status, scope=None):
            pg = b.new_page(viewport={"width": 412, "height": 915}, color_scheme="dark")
            pg.on("pageerror", lambda e: errs.append(str(e)))

            def h(route):
                r = route.fetch()
                d = r.json()
                d["worker"]["status"].update(status)
                d["worker"]["scope"].update(scope or {"scope": "all", "key": None, "label": "Everything"})
                route.fulfill(response=r, body=json.dumps(d))
            pg.route("**/api/admin/index", h)
            pg.goto(f"{URL}/admin")
            pg.wait_for_selector(".task .lead", timeout=20000)
            pg.wait_for_timeout(500)
            t = pg.evaluate(HEAD)
            pg.close()
            return t

        cur = {"title": "Undertow (2010)", "read": True, "progress": 0.3, "file": "x.mkv", "bytes": 1}
        t = head({"state": "reading", "current": cur, "pauses_after": True, "run_anyway": False})
        print("1 playing:", t)
        assert t.endswith("· Pauses after this title"), t
        t = head({"state": "reading", "current": cur, "pauses_after": False, "run_anyway": True})
        print("1 run anyway:", t)
        assert "Pauses after" not in t, t

        t = head({"state": "scanning", "planned": 4200, "plan_total": 21000})
        print("2 planning:", t)
        assert t.endswith("Checking the library · 4,200 of 21,000 files"), t
        t = head({"state": "scanning", "planned": 0, "plan_total": 21000})
        print("2 planning, first batch:", t)
        assert t.endswith("Checking the library"), t

        # 3. Up next lists the reads that come first (opened, Read again).
        pg = b.new_page(viewport={"width": 412, "height": 915}, color_scheme="dark")
        pg.on("pageerror", lambda e: errs.append(str(e)))

        def h(route):
            r = route.fetch()
            d = r.json()
            d["worker"]["first"] = [{"title": "Redrock (2011)", "why": "opened"}, {"title": "ep1.mkv", "why": "reread"}]
            d["worker"]["next"] = [{"key": "9", "title": "Vashti"}]
            route.fulfill(response=r, body=json.dumps(d))
        pg.route("**/api/admin/index", h)
        pg.goto(f"{URL}/admin")
        pg.wait_for_selector(".upnext li", timeout=20000)
        rows = pg.evaluate("[...document.querySelectorAll('.upnext li')].map(l => l.innerText.replace(/\\s+/g, ' ').trim())")
        print("3 up next:", rows)
        assert rows[0].startswith("Redrock (2011)") and rows[0].endswith("Opened"), rows
        assert rows[1].endswith("Read again") and rows[2].startswith("Vashti"), rows
        assert pg.evaluate("document.querySelectorAll('.upnext [data-drop-next]').length") == 1
        pg.close()
        b.close()
    assert not errs, errs
    print("all ok")


if __name__ == "__main__":
    main()
