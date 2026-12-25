"""Dev-only: the title ⋯ sheet's rows, against tools/mock_server.py: Open
show / Index next get the Spoilers rows' filled box (same background, border,
radius, height); only the row that goes somewhere ends in a ›. Index next's
row shows only when the check says there's something to read, and turns to a
grey `Queued` after a tap, as in Find's ⓘ bubble (not checked here).

    python3 tools/mock_server.py &
    python3 tools/sheet_rows_check.py
"""
import json
import os
import shutil
from playwright.sync_api import sync_playwright


def answer(d):
    body = json.dumps(d)
    return lambda route: route.fulfill(status=200, content_type="application/json", body=body)


def main():
    with sync_playwright() as p:
        exe = shutil.which("google-chrome") if not os.environ.get("PW_BUNDLED") else None
        b = p.chromium.launch(executable_path=exe) if exe else p.chromium.launch()
        pg = b.new_page(viewport={"width": 412, "height": 915}, device_scale_factor=2, color_scheme="dark")
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto("http://127.0.0.1:8765/#/")
        pg.wait_for_timeout(2500)
        pg.evaluate("""async () => { const m = await import('/js/search.js');
          m.SeenSheet.open({title: 'Harbor Lights and the Long Winter', sub: 'Show', nav: [{href: '#/show/700', label: 'Open show'}],
            actions: [{label: 'Index next', run: async () => 'Queued'}], kind: 'show', show_key: '700'}); }""")
        pg.wait_for_selector(".sr-sheet .seen-btn", timeout=10000)
        rows = pg.evaluate("""() => [...document.querySelectorAll('.sr-sheet .srow, .sr-sheet .seen-btn')].map(e => {
          const c = getComputedStyle(e), a = getComputedStyle(e, '::after');
          return {t: e.textContent.trim(), bg: c.backgroundColor, b: c.borderTopWidth + ' ' + c.borderTopColor,
                  r: c.borderRadius, h: Math.round(e.getBoundingClientRect().height), after: a.content}; })""")
        for r in rows:
            print(r)
        go, act, spoil = rows[0], rows[1], rows[-1]
        assert (go["t"], act["t"]) == ("Open show", "Index next"), rows
        for r in (go, act):
            assert (r["bg"], r["b"], r["r"], r["h"]) == (spoil["bg"], spoil["b"], spoil["r"], spoil["h"]), (r, spoil)
        assert go["after"] == '"›"' and act["after"] == "none", rows
        pg.close()

        # Index next only with something to read (the server's check).
        for offered in (False, True):
            pg = b.new_page(viewport={"width": 412, "height": 915}, device_scale_factor=2, color_scheme="dark")
            pg.on("pageerror", lambda e: errs.append(str(e)))
            pg.route("**/api/admin/index/next/check?*", answer({"offered": offered, "queued": False}))
            pg.route("**/api/admin/index/next", lambda route: route.fulfill(
                status=200, content_type="application/json", body=json.dumps({"worker": {"next": [{}]}})))
            pg.goto("http://127.0.0.1:8765/#/")
            pg.wait_for_timeout(2500)
            pg.evaluate("""async () => { const m = await import('/js/search.js'), s = await import('/js/shared.js');
              m.SeenSheet.open({title: 'Harbor Lights', sub: 'S01E09', nav: [{href: '#/show/700', label: 'Open episode'}],
                actions: s.indexNext('701'), kind: 'episode', rk: '701', show_key: '700'}); }""")
            pg.wait_for_selector(".sr-sheet .seen-btn", timeout=10000)
            pg.wait_for_timeout(800)
            vis = pg.evaluate("[...document.querySelectorAll('.sr-sheet [data-idxrk]')].filter(b => !b.hidden).length")
            print("Index next row, offered", offered, "visible", vis)
            assert vis == (1 if offered else 0), vis
            if offered:
                pg.click(".sr-sheet [data-idxrk]")
                pg.wait_for_function("document.querySelector('.sr-sheet [data-idxrk]').textContent === 'Queued'", timeout=5000)
                col = pg.evaluate("""() => { const b = document.querySelector('.sr-sheet [data-idxrk]'),
                  m = getComputedStyle(document.documentElement).getPropertyValue('--muted');
                  return [b.disabled, getComputedStyle(b).color]; }""")
                print("after a tap:", col)
                assert col[0], col
            pg.close()
        b.close()
    assert not errs, errs
    print("all ok")


if __name__ == "__main__":
    main()
