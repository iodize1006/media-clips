"""Dev-only: Quick clip's dialogue status, as Find's, against
tools/mock_server.py. The mock's Now playing answer
is rewritten per case in the browser (Playwright routes), so no server
change is needed.

    python3 tools/mock_server.py &
    python3 tools/quick_dialogue_status_check.py

1. An image-only file being read on open: `Reading subtitles · 40% · about
   2 min` (not "No dialogue"), still on Dialogue; then its lines once
   /api/image-read says ready.
1b. Moved to Frames during the read: the read's bar under the switch
   there too; three pulses on the switch when the lines are in; a tap on Dialogue stops them. No hint while reading.
2. Read with nothing (image subtitles, none read): `No searchable dialogue`,
   `Image subtitles couldn't be read.`, Report missing dialogue (it posts
   the report and reads Reported), the owner's Index next.
3. No subtitle tracks at all: the cause names the server.
4. A title with lines, none before the pause: `No dialogue before …`.
5. Index next: hidden when the check says there's nothing to read;
   offered, a tap reads `Queued` (no place in line); Find's ⓘ the same.
6. Captions inside the video only (EIA-608): `Captions inside the
   video can't be searched.` in Quick clip and Find's ⓘ.
"""
import json
import os
import shutil
from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8765"
NOTE = "() => (document.querySelector('.qwait') || {}).textContent || ''"


def main():
    errs = []
    with sync_playwright() as p:
        exe = shutil.which("google-chrome") if not os.environ.get("PW_BUNDLED") else None
        b = p.chromium.launch(executable_path=exe) if exe else p.chromium.launch()

        def page(rewrite, extra=None):
            pg = b.new_page(viewport={"width": 412, "height": 915}, device_scale_factor=2, color_scheme="dark")
            pg.on("pageerror", lambda e: errs.append(str(e)))

            def np_(route):
                r = route.fetch()
                d = r.json()
                rewrite(d)
                route.fulfill(response=r, body=json.dumps(d))
            pg.route("**/api/now-playing/55?*", np_)
            for pat, h in (extra or {}).items():
                pg.route(pat, h)
            # From History, as on the phone: its Now playing row is what
            # Quick clip draws first, before the title's details come.
            pg.goto(f"{URL}/#/")
            pg.wait_for_timeout(2000)
            pg.evaluate("location.hash = '#/quick/55'")
            return pg

        def mode(pg):
            return pg.evaluate("(document.querySelector('[data-qm][aria-checked=true]') || {}).dataset?.qm")

        # 1. Image-only, being read on open.
        calls = {"n": 0}

        def img_only(d):
            s = d["subtitles"]
            s["dialogue"], s["image_read"], s["analysis"] = None, "reading", None
            s["tracks"] = [{"pos": 0, "id": 3, "lang": "eng", "codec": "pgs", "forced": False, "selected": False,
                            "title": "", "external": False}]

        def image_read(route):
            calls["n"] += 1
            if calls["n"] < 3:
                body = {"state": "reading", "progress": 0.4, "eta": 130}
            else:
                body = {"state": "ready", "analysis": {"dialogue": 3, "lang": "eng", "tracks": {}}}
            route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
        pg = page(img_only, {"**/api/image-read?*": image_read})
        pg.wait_for_function(f"({NOTE})().startsWith('Reading subtitles')", timeout=15000)
        n = pg.evaluate(NOTE)
        print("1 reading:", n, "mode", mode(pg))
        assert n == "Reading subtitles · 40% · about 2 min", n
        hint = pg.evaluate("document.querySelector('#quick .qhint').textContent")
        assert hint == "", f"hint while reading: {hint!r}"         # nothing to tap yet
        bar = pg.evaluate("(b => [b.hasAttribute('data-off'), b.firstChild.style.width])(document.getElementById('qRead'))")
        assert bar[0] is False and float(bar[1].rstrip("%")) == 40, f"read bar: {bar}"
        # Frames works during the read, so it isn't greyed (nor left greyed by
        # the frame drawn first, from the Now playing row).
        assert pg.evaluate("document.querySelector('[data-qm=frames]').getAttribute('aria-disabled')") != "true"
        assert mode(pg) == "dialogue", "switched to Frames while reading"
        pg.wait_for_selector("#qList li.stop", timeout=20000)
        assert pg.evaluate("document.querySelectorAll('#qList li[data-k]:not(.stop)').length") > 0
        assert not pg.evaluate("document.querySelector('.qseg .modeseg').classList.contains('pulse')")
        print("1 ok: lines arrived after the read, no pulse on Dialogue")
        pg.close()

        # 1b. Moved to Frames while it reads: Dialogue pulses when the lines are in.
        calls["n"] = 0
        pg = page(img_only, {"**/api/image-read?*": image_read})
        pg.wait_for_function(f"({NOTE})().startsWith('Reading subtitles')", timeout=15000)
        pg.click('[data-qm="frames"]')
        pg.wait_for_timeout(300)
        assert not pg.evaluate("document.getElementById('qRead').hasAttribute('data-off')"), "no read bar on Frames"
        pg.wait_for_function("document.querySelector('.qseg .modeseg')?.classList.contains('pulse')", timeout=20000)
        assert pg.evaluate("document.getElementById('qRead').hasAttribute('data-off')"), "read bar left on"
        print("1b ok: Dialogue pulses on Frames")
        pg.click('[data-qm="dialogue"]')
        pg.wait_for_timeout(300)
        assert not pg.evaluate("document.querySelector('.qseg .modeseg').classList.contains('pulse')")
        pg.close()

        # 2. Read with nothing.
        posted = []

        def none_read(d):
            img_only(d)
            d["subtitles"]["image_read"] = "none"
            d["subs_requested"] = False

        def report(route):
            posted.append(json.loads(route.request.post_data))
            route.fulfill(status=200, content_type="application/json", body="{}")

        def check(offered):
            return lambda route: route.fulfill(status=200, content_type="application/json",
                                               body=json.dumps({"offered": offered, "queued": False}))
        pg = page(none_read, {"**/api/index/report": report, "**/api/admin/index/next/check?*": check(True)})
        pg.wait_for_selector("[data-qm]", timeout=15000)
        pg.wait_for_timeout(800)
        if mode(pg) != "dialogue":
            pg.click('[data-qm="dialogue"]')
            pg.wait_for_timeout(600)
        txt = pg.evaluate("document.querySelector('.qnodlg').innerText")
        print("2 none:", txt.replace("\n", " | "))
        assert "No searchable dialogue" in txt and "Image subtitles couldn't be read." in txt, txt
        assert "No dialogue before" not in txt
        assert pg.evaluate("!!document.querySelector('[data-qidx]')"), "no Index next for the owner"
        pg.click("[data-qreport]")
        pg.wait_for_function("document.querySelector('[data-qreport]').textContent === 'Reported'", timeout=5000)
        assert posted and posted[0]["reason"] == "missing_subs" and posted[0]["rating_key"], posted
        print("2 ok: reported", posted[0])
        pg.close()

        # 3. No subtitle tracks.
        def no_tracks(d):
            d["subtitles"].update(dialogue=None, image_read="none", tracks=[], analysis=None)
        pg = page(no_tracks)
        pg.wait_for_selector("[data-qm]", timeout=15000)
        pg.wait_for_timeout(800)
        if mode(pg) != "dialogue":
            pg.click('[data-qm="dialogue"]')
            pg.wait_for_timeout(600)
        txt = pg.evaluate("document.querySelector('.qnodlg').innerText")
        print("3 no tracks:", txt.replace("\n", " | "))
        assert "No subtitles on" in txt, txt
        pg.close()

        # 4. Lines, none before the pause.
        def late(route):
            r = route.fetch()
            d = r.json()
            if r.status == 200:
                d["lines"] = [{**l, "s": l["s"] + 10000, "e": l["e"] + 10000} for l in d["lines"]]
            route.fulfill(response=r, body=json.dumps(d))
        pg = page(lambda d: None, {"**/api/sub-lines?*": late})
        pg.wait_for_selector("[data-qm]", timeout=15000)
        pg.wait_for_timeout(1500)
        if mode(pg) != "dialogue":
            pg.click('[data-qm="dialogue"]')
            pg.wait_for_timeout(600)
        n = pg.evaluate(NOTE)
        print("4 late lines:", n)
        assert n.startswith("No dialogue before"), n
        pg.close()

        # 5. Index next only with something to read; Queued after a tap.
        pg = page(none_read, {"**/api/admin/index/next/check?*": check(False)})
        pg.wait_for_selector("[data-qm]", timeout=15000)
        pg.wait_for_timeout(800)
        if mode(pg) != "dialogue":
            pg.click('[data-qm="dialogue"]')
            pg.wait_for_timeout(800)
        vis = pg.evaluate("[...document.querySelectorAll('[data-qidx]')].filter(b => !b.hidden).length")
        print("5 nothing to read: visible Index next buttons", vis)
        assert vis == 0
        pg.close()

        def queue(route):
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"worker": {"next": [{}, {}]}}))
        pg = page(none_read, {"**/api/admin/index/next/check?*": check(True), "**/api/admin/index/next": queue})
        pg.wait_for_selector("[data-qm]", timeout=15000)
        pg.wait_for_timeout(800)
        if mode(pg) != "dialogue":
            pg.click('[data-qm="dialogue"]')
            pg.wait_for_timeout(800)
        pg.click("[data-qidx]")
        pg.wait_for_function("document.querySelector('[data-qidx]').textContent === 'Queued'", timeout=5000)
        print("5 ok: Quick clip's Index next reads Queued")
        pg.close()

        def find_none(d):
            d["subtitles"].update(dialogue=None, image_read="none", tracks=[], analysis=None)
        for offered in (False, True):
            pg = page(find_none, {"**/api/admin/index/next/check?*": check(offered), "**/api/admin/index/next": queue})
            pg.goto(f"{URL}/#/clip/now/55")
            pg.wait_for_selector("[data-subinfo]", timeout=20000, state="attached")
            pg.wait_for_timeout(1500)
            n = pg.evaluate("[...document.querySelectorAll('[data-idxnext]')].filter(b => !b.hidden).length")
            print("5 Find, offered", offered, "visible", n)
            assert (n > 0) == offered, n
            if offered:
                # The bubble's button, clicked in place (the bubble's own
                # listener handles it, whichever bubble shows it).
                pg.evaluate("document.querySelector('[data-idxnext]:not([hidden])').click()")
                pg.wait_for_function("[...document.querySelectorAll('[data-idxnext]')].some(b => b.textContent === 'Queued')", timeout=5000)
                print("5 ok: Find's Index next reads Queued")
            pg.close()

        # 6. Captions inside the video only.
        def cc_only(d):
            d["subtitles"].update(dialogue=None, image_read="none", analysis=None,
                                  tracks=[{"pos": None, "id": 9, "lang": "eng", "codec": "eia_608", "forced": False,
                                           "selected": False, "title": "", "external": False}])
        pg = page(cc_only)
        pg.wait_for_selector("[data-qm]", timeout=15000)
        pg.wait_for_timeout(800)
        if mode(pg) != "dialogue":
            pg.click('[data-qm="dialogue"]')
            pg.wait_for_timeout(600)
        txt = pg.evaluate("document.querySelector('.qnodlg').innerText")
        print("6 Quick, captions in video:", txt.replace("\n", " | "))
        assert "Captions inside the video can't be searched." in txt, txt
        pg.goto(f"{URL}/#/clip/now/55")
        pg.wait_for_selector("[data-subinfo]", timeout=20000, state="attached")
        pg.wait_for_timeout(1000)
        causes = pg.evaluate("[...document.querySelectorAll('.subpop .cause')].map(c => c.textContent)")
        print("6 Find, captions in video:", causes)
        assert "Captions inside the video can't be searched." in causes, causes
        assert "Image subtitles couldn't be read." not in causes
        pg.close()
        b.close()
    assert not errs, errs
    print("all ok")


if __name__ == "__main__":
    main()
