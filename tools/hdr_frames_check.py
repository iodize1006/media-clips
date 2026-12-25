"""Dev-only: HDR titles' frames get Refine's lift (`--hdr-thumb-lift`) in
Find and Quick clip, not on SDR titles, against
tools/mock_server.py; the mock's Now playing answer is rewritten.

    python3 tools/mock_server.py &
    python3 tools/hdr_frames_check.py
"""
import json
import os
import shutil
from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8765"


def main():
    errs = []
    with sync_playwright() as p:
        exe = shutil.which("google-chrome") if not os.environ.get("PW_BUNDLED") else None
        b = p.chromium.launch(executable_path=exe) if exe else p.chromium.launch()
        for hdr in (True, False):
            def np_(route, hdr=hdr):
                r = route.fetch()
                d = r.json()
                d["hdr"] = hdr
                route.fulfill(response=r, body=json.dumps(d))
            for where, sel, prep in (("Quick clip", ".qframes .frs-img img", "#/quick/55"),
                                     ("Find", ".dframes .frs-img img", "#/clip/now/55")):
                pg = b.new_page(viewport={"width": 412, "height": 915}, color_scheme="dark")
                pg.on("pageerror", lambda e: errs.append(str(e)))
                pg.route("**/api/now-playing/55?*", lambda route, req=None, f=np_: f(route))
                pg.goto(f"{URL}/{prep}")
                pg.wait_for_timeout(2500)
                if where == "Quick clip":
                    pg.click('[data-qm="frames"]')
                else:
                    pg.click("#dframesBtn")
                pg.wait_for_selector(sel, state="attached", timeout=15000)
                f = pg.evaluate(f"getComputedStyle(document.querySelector('{sel}')).filter")
                print(where, "hdr" if hdr else "sdr", f)
                assert ("contrast" in f) == hdr, (where, hdr, f)
                pg.close()
        b.close()
    assert not errs, errs
    print("all ok")


if __name__ == "__main__":
    main()
