"""Dev-only: the ⓘ's burn-in / dialogue split warning, against
tools/mock_server.py. The case: the lines from the file's SDH track, burn-in
on an .srt sidecar the reading grouped with it as the same script. The mock's
Now playing answer is rewritten per case.

    python3 tools/mock_server.py &
    python3 tools/split_warning_check.py

1. Same script, in sync: no warning, ⓘ not amber.
2. Same script, the sidecar out of sync: the warning.
3. Different scripts: the warning.
"""
import json
import os
import shutil
from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8765"


def rewrite(same_as, out_of_sync):
    def f(d):
        s = d["subtitles"]
        d["audio"]["tracks"][0]["lang"] = "eng"           # English voices
        s["default_on"] = True
        s["tracks"] = [
            {"pos": 0, "id": 3, "lang": "eng", "codec": "srt", "forced": False, "selected": False,
             "title": "English SDH", "external": False},
            {"pos": None, "id": 5, "lang": "eng", "codec": "srt", "forced": False, "selected": True,
             "title": "", "external": True}]
        s["track"] = {"id": 5, "lang": "eng", "codec": "srt", "external": True, "title": ""}
        s["dialogue"] = "3"
        base = s["analysis"]["tracks"]["3"]
        s["analysis"]["tracks"] = {
            "3": {**base, "hi": True},
            "5": {**base, "hi": False, "same_as": same_as, "out_of_sync": out_of_sync,
                  "note": "same script as track 3" if same_as else "indexed"}}
    return f


def main():
    errs = []
    with sync_playwright() as p:
        exe = shutil.which("google-chrome") if not os.environ.get("PW_BUNDLED") else None
        b = p.chromium.launch(executable_path=exe) if exe else p.chromium.launch()

        def look(fn, same_as, out_of_sync):
            pg = b.new_page(viewport={"width": 412, "height": 915}, device_scale_factor=2, color_scheme="dark")
            pg.on("pageerror", lambda e: errs.append(str(e)))

            def np_(route):
                r = route.fetch()
                d = r.json()
                fn(d)
                route.fulfill(response=r, body=json.dumps(d))
            pg.route("**/api/now-playing/55?*", np_)
            pg.goto(f"{URL}/#/clip/now/55")
            pg.wait_for_selector("#dinfoBtn:not([hidden])", timeout=20000)
            pg.wait_for_timeout(1500)
            # The state set directly: burn-in on the .srt (5), the lines from
            # the SDH track (3), as the two rules can pick them.
            r = pg.evaluate("""async () => { const T = await import('/js/clip/tracks.js'), F = await import('/js/clip/find.js'),
                C = await import('/js/clip/clip.js'), L = await import('/js/clip/lines.js');
              const A = C.st.d.subtitles.analysis.tracks;      // as the read left them (a later fetch may refresh it)
              A["3"] = {...A["3"], hi: true};
              A["5"] = {...A["3"], hi: false, same_as: %s, out_of_sync: %s};
              C.st.subId = "5"; C.st.subs = true; C.st.dlgPick = "3"; L.dNotes();
              const c = T.curTrack(), d = F.dlgTrack(); return {burn: c && c.id, dlg: d && d.id, split: F.splitTracks(),
              warn: [...document.querySelectorAll('#dinfoTop .dwarn')].map(p => p.textContent.trim()),
              amber: document.querySelector('#dinfoBtn').classList.contains('warn')}; }""" % (json.dumps(same_as), json.dumps(out_of_sync)))
            pg.close()
            return r

        r = look(rewrite("3", None), "3", None)
        print("1 same script, in sync:", r)
        assert (r["burn"], r["dlg"]) == (5, 3) and not r["split"] and not r["warn"] and not r["amber"], r
        r = look(rewrite("3", True), "3", True)
        print("2 same script, out of sync:", r)
        assert r["split"] and r["amber"], r
        r = look(rewrite(None, None), None, None)
        print("3 different scripts:", r)
        assert any("lines may differ" in w for w in r["warn"]) and r["amber"], r
        b.close()
    assert not errs, errs
    print("all ok")


if __name__ == "__main__":
    main()
