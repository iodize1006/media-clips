"""Dev-only: a GIF caption reaching End (its end a few hundredths before End,
shown as ✓ End) is sent as reaching End exactly and stays on over the
preview through the held last frame, against tools/mock_server.py.

    python3 tools/mock_server.py &
    python3 tools/gif_caption_end_check.py
"""
import os
import shutil
from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8765"


def main():
    errs = []
    with sync_playwright() as p:
        exe = shutil.which("google-chrome") if not os.environ.get("PW_BUNDLED") else None
        b = p.chromium.launch(executable_path=exe) if exe else p.chromium.launch()
        pg = b.new_page(viewport={"width": 412, "height": 915}, color_scheme="dark")
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(f"{URL}/#/clip/lib/700?at=60-62.5&ns=64&from=search")
        pg.wait_for_timeout(4000)
        pg.click("button:text-is('Refine')")
        pg.wait_for_timeout(1200)
        pg.click("#chkS")                 # one play, so the preview's picture is loaded
        pg.wait_for_timeout(8000)
        pg.click('#fmtChip button[data-fmt="gif"]')
        pg.wait_for_timeout(2500)
        got = pg.evaluate("""async () => {
          const {el, st} = await import('/js/clip/clip.js');
          const X = await import('/js/clip/export.js');
          const r3 = t => Math.round(t * 1000) / 1000, r10 = t => Math.round(t * 10) / 10;
          st.caption = null;
          // A dialogue line ending 30 ms before End, one starting 20 ms after Start,
          // one ending 0.3 s before End (left as it is).
          st.capLines = [{start: st.start + .02, end: st.start + .5, text: "first"},
                         {start: st.start + .5, end: st.end - .3, text: "mid"},
                         {start: st.end - .2, end: st.end - .03, text: "last"}];
          const body = X.captionBody();
          // The held last frame is read at End and just past it. The layer
          // shown as while the GIF preview loops (it hides when play stops).
          const wasHidden = el.vpLayer.hidden;
          el.vpLayer.hidden = false;
          const shown = [];
          for (const t of [st.end - .05, st.end, st.end + .01]) {
            X.capOver(t);
            const box = document.querySelector('#vpCap');
            shown.push(box && !box.hidden ? box.textContent.trim() : null);
          }
          el.vpLayer.hidden = wasHidden;
          return {body, start: r3(st.start), end: r3(st.end), mid: r10(st.end - .3), shown,
                  ready: document.querySelector('video') ? document.querySelector('video').videoWidth : -1};
        }""")
        print(got)
        body = got["body"]
        assert body[0]["start"] == got["start"], body
        assert body[2]["end"] == got["end"], body
        assert body[1]["end"] == got["mid"], body
        assert got["ready"] > 0, "the preview's picture didn't load"
        assert got["shown"] == ["last", "last", "last"], got["shown"]
        b.close()
    assert not errs, errs
    print("all ok")


if __name__ == "__main__":
    main()
