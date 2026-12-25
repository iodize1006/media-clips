"""Dev-only: search while typing, against tools/mock_server.py:

    python3 tools/mock_server.py --port 8766 &
    python3 tools/search_typing_check.py --port 8766

Types a line a letter at a time with short pauses (each pause sends a
search). Checks:
1. Each search carries the page's id and a rising count (sid, seq).
2. A search still running when the next is sent is called off by the page
   (here, before it reaches the server: each one is held 0.7 s).
3. The last search's results are drawn, and nothing errors.
"""
import argparse
import sys
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import sync_playwright

_ap = argparse.ArgumentParser()
_ap.add_argument("--chrome")
_ap.add_argument("--port", type=int, default=8765)
A = _ap.parse_args()
ok = True


def check(cond, msg):
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + msg)


with sync_playwright() as p:
    b = p.chromium.launch(executable_path=A.chrome) if A.chrome else p.chromium.launch()
    pg = b.new_page(viewport={"width": 400, "height": 860})
    sent, failed, errors = [], [], []
    pg.on("request", lambda r: sent.append(r.url) if "/api/search?" in r.url else None)
    pg.on("requestfailed", lambda r: failed.append(r.url) if "/api/search?" in r.url else None)
    pg.on("pageerror", lambda e: errors.append(str(e)))
    # Every search answers slowly, as a cold media server would (a delay
    # in the page's fetch that an abort still cuts short).
    pg.add_init_script("""(() => {
      const f = window.fetch;
      window.fetch = (u, o = {}) => String(u).includes('/api/search?')
        ? new Promise((ok, no) => {
            const t = setTimeout(() => f(u, o).then(ok, no), 700);
            if (o.signal) o.signal.addEventListener('abort', () => { clearTimeout(t); window.__off = (window.__off || 0) + 1; no(new DOMException('Aborted', 'AbortError')); });
          })
        : f(u, o);
    })();""")
    called_off = []
    pg.on("console", lambda m: None)
    pg.goto(f"http://127.0.0.1:{A.port}/#/")
    pg.wait_for_selector("#q")
    pg.click("#q")
    for ch in "keeper's log":
        pg.keyboard.type(ch)
        pg.wait_for_timeout(350)
    pg.wait_for_timeout(3000)
    qs = [parse_qs(urlparse(u).query) for u in sent]
    seqs = [int(q["seq"][0]) for q in qs if "seq" in q]
    sids = {q["sid"][0] for q in qs if "sid" in q}
    check(len(sent) + pg.evaluate("window.__off || 0") >= 3, f"searches started while typing: {len(sent) + pg.evaluate('window.__off || 0')}")
    check(len(sids) == 1 and len(seqs) == len(sent), f"each carries the page id and a count ({sids})")
    check(seqs == sorted(seqs) and len(set(seqs)) == len(seqs), f"counts rise: {seqs}")
    n_off = pg.evaluate("window.__off || 0")
    check(n_off >= 1, f"older searches called off: {n_off}")
    last = parse_qs(urlparse(sent[-1]).query)["q"][0]
    check(last == "keeper's log", f"the last search is the full line ({last!r})")
    txt = pg.inner_text("body")
    check("DIALOGUE" in txt and "Searching" not in txt and "Can't reach" not in txt, "the last search's results are drawn")
    check(not errors, f"no page errors {errors}")
    b.close()
sys.exit(0 if ok else 1)
