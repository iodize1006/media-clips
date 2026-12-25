"""Dev-only: a short last word still being typed, against
tools/mock_server.py:

    python3 tools/mock_server.py --port 8766 &
    python3 tools/search_short_word_check.py --port 8766

Library-wide, a last word of one or two letters is searched as a whole word,
so the start of a longer word finds nothing. Checks:
1. The lines before it stay, with no "No dialogue matches".
2. The next letter brings the longer word's lines.
3. Left there, the real answer is drawn.
4. A word that finds nothing at 3+ letters, or a short one with a space
   after it, says so at once.
5. No results before it: said at once.
6. Another pill tapped: never the other pills' lines.
7. The next letter typed before the answer is in (a real typing pace): no
   "No dialogue matches" at any moment on the way to the longer word.
"""
import argparse
import sys

from playwright.sync_api import sync_playwright

_ap = argparse.ArgumentParser()
_ap.add_argument("--chrome")
_ap.add_argument("--port", type=int, default=8765)
A = _ap.parse_args()
ok = True
NONE = "No dialogue matches"


def check(cond, msg):
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + msg)


with sync_playwright() as p:
    b = p.chromium.launch(executable_path=A.chrome) if A.chrome else p.chromium.launch()
    pg = b.new_page(viewport={"width": 400, "height": 860})
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(f"http://127.0.0.1:{A.port}/#/")
    pg.wait_for_selector("#q")
    pg.click("#q")

    def body():
        return pg.inner_text("#app") if pg.query_selector("#app") else pg.inner_text("body")

    def typed(s):
        """Type, and wait for that search's answer to be drawn."""
        with pg.expect_response(lambda r: "/api/search?" in r.url):
            pg.keyboard.type(s)
        pg.wait_for_timeout(250)

    def fresh(s):
        pg.fill("#q", "")
        pg.wait_for_timeout(400)
        typed(s)

    fresh("the")
    check("lighthouse" in body(), "'the' finds lines")
    typed(" li")
    t = body()
    check(NONE not in t and "lighthouse" in t, "'the li': the lines stay")
    typed("ghth")
    t = body()
    check(NONE not in t and "lighthouse" in t, "'the lighth': the longer word's lines")

    fresh("the")
    typed(" li")
    pg.wait_for_timeout(1700)
    check(NONE in body(), "left at 'the li': the real answer")

    fresh("the")
    typed(" zzq")
    check(NONE in body(), "'the zzq': said at once")

    fresh("the")
    typed(" li ")
    check(NONE in body(), "'the li ' (word finished): said at once")

    fresh("zzqq li")
    check(NONE in body(), "nothing on screen before: said at once")

    fresh("the")
    pg.keyboard.type(" li")
    with pg.expect_response(lambda r: "/api/search?" in r.url):
        pg.click('#srPills [data-f="shows"], [data-f="shows"]')
    pg.wait_for_timeout(250)
    check("No dialogue matches" in body(), "pill tapped mid-word: not the other pills' lines")

    # Every answer 150 ms late, every letter 330 ms apart: each short step is
    # searched, and answered with the next letter already in the box.
    pg.evaluate("""() => {
      const f = window.fetch;
      window.fetch = (u, o) => String(u).includes('/api/search?') ? f(u, o).then(async r => { await new Promise(k => setTimeout(k, 150)); return r; }) : f(u, o);
      window.__none = 0; window.__steps = [];
      new MutationObserver(() => {
        if (document.body.innerText.includes('No dialogue matches')) { window.__none++; window.__steps.push(document.querySelector('#q').value); }
      }).observe(document.body, {childList: true, subtree: true});
    }""")
    pg.click('[data-f="shows"]')            # back to all pills
    pg.fill("#q", "")
    pg.wait_for_timeout(700)
    pg.evaluate("() => { window.__none = 0; window.__steps = []; }")
    pg.keyboard.type("the lighth", delay=330)
    pg.wait_for_timeout(900)
    check(pg.evaluate("window.__none") == 0, f"typed at a real pace: never said nothing matches {pg.evaluate('window.__steps')}")
    check("lighthouse" in body(), "and ends on the longer word's lines")

    check(not errors, f"no page errors {errors}")
    b.close()
sys.exit(0 if ok else 1)
