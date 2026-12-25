"""Dev-only: the Clip screen must not stay in memory after it's left.

    python3 tools/mock_server.py &
    python3 tools/clip_leak_check.py [visits] [reset]

Opens the Clip screen on item 700 (lines, frames, preview), goes back to
History, and repeats. After a forced garbage collection it counts the page's
DOM nodes and JS event listeners (Chrome DevTools Protocol) after the 2nd
visit and after the last. Without the screen's leave hook each visit keeps
~2,000 nodes and ~100 listeners alive (document keydown / pointerdown and
window resize listeners that remove themselves only when their event next
fires).

Passes when the last count is within a small margin of the 2nd one.
"""
import sys
from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8765"
VISITS = int(next((a for a in sys.argv[1:] if a.isdigit()), 12))
RESET = "reset" in sys.argv[1:]   # also tap Reset once a visit: it rebuilds the screen in place


def main():
    errs = []
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 412, "height": 900})
        pg.on("pageerror", lambda e: errs.append(f"pageerror: {e}"))
        cdp = pg.context.new_cdp_session(pg)
        cdp.send("HeapProfiler.enable")

        def counts():
            for _ in range(3):
                cdp.send("HeapProfiler.collectGarbage")
            pg.wait_for_timeout(200)
            d = cdp.send("Memory.getDOMCounters")
            doc = cdp.send("Runtime.evaluate", {"expression": "document"})["result"]["objectId"]
            win = cdp.send("Runtime.evaluate", {"expression": "window"})["result"]["objectId"]
            ls = {}
            for name, oid in (("document", doc), ("window", win)):
                for l in cdp.send("DOMDebugger.getEventListeners", {"objectId": oid})["listeners"]:
                    k = f"{name}.{l['type']}"
                    ls[k] = ls.get(k, 0) + 1
            return d["nodes"], d["jsEventListeners"], ls

        pg.goto(f"{URL}/#/")
        pg.wait_for_timeout(1500)
        base = None
        for i in range(1, VISITS + 1):
            pg.evaluate("location.hash = '#/clip/lib/700?at=60-66'")
            # A boolean, not wait_for_selector: its element handle would keep
            # each visit's list alive and the check would find its own leak.
            pg.wait_for_function("!!document.querySelector('#dlist li.line')", timeout=60000)
            pg.wait_for_timeout(700)
            if RESET:
                pg.evaluate("document.getElementById('freshBtn').click()")
                pg.wait_for_timeout(700)
            pg.keyboard.press("Shift")          # a key press: a preview listener that waits for one gets its chance to go
            pg.evaluate("location.hash = '#/'")
            pg.wait_for_timeout(700)
            if i == 2:
                base = counts()
        last = counts()
        b.close()

    n0, l0, ls0 = base
    n1, l1, ls1 = last
    print(f"after visit 2: {n0:,} nodes, {l0:,} listeners")
    print(f"after visit {VISITS}: {n1:,} nodes, {l1:,} listeners")
    grew = {k: (ls0.get(k, 0), v) for k, v in ls1.items() if v > ls0.get(k, 0)}
    if grew:
        print("document/window listeners that grew:", grew)
    per_n = (n1 - n0) / (VISITS - 2)
    per_l = (l1 - l0) / (VISITS - 2)
    print(f"per visit: {per_n:+.0f} nodes, {per_l:+.1f} listeners")
    ok = per_n < 150 and per_l < 5 and not grew
    for e in errs:
        print("FAIL", e)
    print("ok   the Clip screen is let go on leaving" if ok and not errs else "FAIL the Clip screen stays in memory")
    sys.exit(0 if ok and not errs else 1)


if __name__ == "__main__":
    main()
