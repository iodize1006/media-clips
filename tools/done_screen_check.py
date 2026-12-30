"""Dev-only: the Done screen, against tools/mock_server.py. Jobs are faked
(the mock can't run the real encoder), so this checks the page, not the
server.

    python3 tools/mock_server.py &
    python3 tools/done_screen_check.py [--shots DIR]

 1. A small clip: Share first (a phone that shares files), no size note, no
    Make smaller; Text row reads the share line; Download beside Keep in vault.
 2. The size notes by tier (grey, amber, red) and Make smaller only from amber.
 3. Make smaller: the sheet lists the targets biggest first, a too-long one
    disabled; a pick posts {target} and opens the new job's Done screen.
 4. Rename: the File row's pencil, a typed name (cleaned), Enter: Download's
    href carries &name= and its download attribute the new name.
 5. Copy: the clipboard gets the share line, or the times; the button reads Copied.
 6. Preparing: the Start still sits where the player will be; the bar is on
    Share's line (within 8 px of the button's middle once done).
 7. No Share (a desktop browser): Download is the primary button, alone on top.
 8. Wide (1280): one centred column: the details under the
    player, the column centred and at most 560 px.
 9. Kept: the header reads In vault, the button In vault, Clip another part.
10. Vault off (no /clips mounted): the owner gets no Keep in vault;
    Download stays.
"""
import argparse
import json
import os
import time
from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8765"
LIMITS = [{"bytes": 3_500_000, "name": "MMS"}, {"bytes": 20_000_000, "name": "Discord"}, {"bytes": 100_000_000, "name": "RCS"}]
CLIP = "/tmp/done-check-clip.webm"


def job(jid="ab12", **kw):
    j = {"id": jid, "state": "done", "dest": "share", "title": "The Long Quiet", "start": 62.0, "end": 84.0,
         "range": "1:02–1:24", "height": 720, "res": "720p", "filename": "The Long Quiet (2019) - 1m02s.mp4",
         "size": 2_800_000, "limits": LIMITS, "smaller": [], "expires": time.time() + 4.5 * 3600, "ttl_hours": 24,
         "file_url": f"/api/jobs/{jid}/file", "format": "mp4", "share_text": "The Long Quiet (2019) · 1:02",
         "kept_job": None, "back": "lib/700", "folder": None, "progress": 1.0, "position": 0, "error": None}
    j.update(kw)
    return j


SMALLER = [{"target": 20_000_000, "name": "Discord", "height": 720, "est": 19_000_000, "fits": True},
           {"target": 3_500_000, "name": "MMS", "height": None, "est": None, "fits": False}]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", default="")
    a = ap.parse_args()
    if a.shots:
        os.makedirs(a.shots, exist_ok=True)
    if not os.path.exists(CLIP):
        os.system(f"ffmpeg -loglevel error -y -f lavfi -i testsrc2=s=1280x720:d=3 -c:v libvpx-vp9 -b:v 300k {CLIP}")
    clip = open(CLIP, "rb").read()
    errs = []

    def check(ok, msg):
        print(("ok   " if ok else "FAIL ") + msg)
        if not ok:
            errs.append(msg)

    with sync_playwright() as p:
        b = p.chromium.launch()

        def page(jobs, w=412, h=915, share=True, posts=None, vault=True):
            ctx = b.new_context(viewport={"width": w, "height": h}, color_scheme="dark",
                                device_scale_factor=2 if w < 600 else 1)
            ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=URL)
            if share:   # a phone that can share files (Chrome on Android)
                ctx.add_init_script("navigator.canShare = () => true; navigator.share = async () => { window.__shared = 1; };")
            pg = ctx.new_page()
            pg.on("pageerror", lambda e: errs.append(f"page error: {e}"))

            def jobs_route(r):
                path = r.request.url.split("?")[0]
                if path.endswith("/file"):
                    return r.fulfill(status=200, content_type="video/webm", body=clip)
                if r.request.method == "POST" and path.endswith("/smaller"):
                    if posts is not None:
                        posts.append(json.loads(r.request.post_data))
                    return r.fulfill(status=202, content_type="application/json",
                                     body=json.dumps(job("cd34", state="queued", position=1)))
                jid = path.rstrip("/").split("/")[-1]
                return r.fulfill(status=200, content_type="application/json",
                                 body=json.dumps(jobs.get(jid) or job(jid, state="queued", position=1)))
            pg.route("**/api/jobs/**", jobs_route)
            if not vault:   # the server's answer with no /clips mounted
                def me_route(r):
                    resp = r.fetch()
                    d = resp.json()
                    d["limits"]["vault"] = False
                    return r.fulfill(response=resp, body=json.dumps(d))
                pg.route("**/api/auth/me", me_route)
            pg.goto(URL + "/")
            pg.wait_for_timeout(800)
            return pg

        def open_done(pg, jid="ab12"):
            pg.evaluate(f"location.hash = '#/done/{jid}/lib/700'")
            pg.wait_for_selector("#done .dcard", timeout=8000)
            pg.wait_for_timeout(500)

        def shot(pg, name):
            if a.shots:
                pg.screenshot(path=os.path.join(a.shots, name), full_page=True)

        # 1. small clip, Share
        pg = page({"ab12": job()})
        open_done(pg)
        order = pg.evaluate("""() => [...document.querySelectorAll('#done > *')].map(n => n.id || n.className)""")
        check(order.index("media") < order.index("btnrow dmain") < order.index("dcard"), f"order: {order}")
        check(pg.locator(".dmain #shareBtn").count() == 1, "Share is the main button")
        check(pg.locator(".dnote").count() == 0, "no size note at 2.8 MB")
        check(pg.locator("#smallBtn").count() == 0, "no Make smaller under 20 MB")
        check(pg.locator(".dtext").first.inner_text() == "The Long Quiet (2019) · 1:02", "Text row reads the share line")
        check(pg.locator(".dlower #dlBtn").count() == 1 and pg.locator(".dlower #keepBtn").count() == 1,
              "Download beside Keep in vault")
        check("Deleted in 4 h" in pg.locator("#dhExp").inner_text(), "header: Deleted in 4 h")
        check(pg.locator(".donehead .l").inner_text().endswith("· 0:22"), "header: range and length")
        check([t.strip() for t in pg.locator(".dquiet .btn").all_inner_texts()] == ["Adjust clip", "Done"], "quiet row")
        shot(pg, "1-small.png")

        # 5. Copy
        pg.click("#copyBtn")
        pg.wait_for_timeout(200)
        check("Copied" in pg.locator("#copyBtn").inner_text(), "Copy reads Copied")
        check(pg.evaluate("navigator.clipboard.readText()") == "The Long Quiet (2019) · 1:02", "clipboard holds the line")

        check(pg.locator("#timesBtn").locator("xpath=..").locator(".dv").inner_text() == "1:02.0–1:24.0", "Times row")
        pg.click("#timesBtn")
        pg.wait_for_timeout(200)
        check(pg.evaluate("navigator.clipboard.readText()") == "1:02.0–1:24.0", "clipboard holds the times")

        # 4. Rename
        pg.click("#renameBtn")
        pg.fill("#dName", "Mara: pier / scene.")
        shot(pg, "4-rename.png")
        pg.press("#dName", "Enter")
        pg.wait_for_timeout(100)
        href, dn = pg.eval_on_selector("#dlBtn", "a => [a.getAttribute('href'), a.download]")
        check(dn == "Mara pier scene.mp4", f"download name cleaned: {dn!r}")
        check("&name=Mara%20pier%20scene" in href, f"href carries the name: {href}")
        check(pg.locator(".dfile").inner_text() == "Mara pier scene.mp4", "File row shows the name")
        pg.click("#shareBtn")
        pg.wait_for_timeout(200)
        check(pg.evaluate("window.__shared") == 1, "Share runs")
        pg.close()

        # 2. tiers
        for size, cls, smaller in [(6_100_000, "dnote", False), (24_600_000, "amber", True), (142_000_000, "red", True)]:
            pg = page({"ab12": job(size=size, smaller=SMALLER if smaller else [])})
            open_done(pg)
            n = pg.locator(".dnote")
            check(n.count() == 1 and (cls == "dnote" or cls in n.get_attribute("class")), f"{size}: note {cls}")
            check((pg.locator("#smallBtn").count() == 1) == smaller, f"{size}: Make smaller {'shown' if smaller else 'hidden'}")
            if cls == "amber":
                check(n.inner_text() == "Over Discord's 20 MB limit · too large for MMS", f"amber copy: {n.inner_text()!r}")
                shot(pg, "2-amber.png")
            if cls == "red":
                check(n.inner_text() == "Too large for most messaging apps (RCS, Discord, MMS)", f"red copy: {n.inner_text()!r}")
            pg.close()

        # 3. Make smaller
        posts = []
        pg = page({"ab12": job(size=24_600_000, smaller=SMALLER)}, posts=posts)
        open_done(pg)
        pg.click("#smallBtn")
        pg.wait_for_selector("dialog.msheet[open]")
        rows = pg.locator(".ms-row")
        check(rows.count() == 2, "two targets")
        check(rows.nth(0).is_enabled() and not rows.nth(1).is_enabled(), "too-long target disabled")
        check("about 19 MB" in rows.nth(0).inner_text() and "Discord · 720p" in rows.nth(0).inner_text(), "row text")
        check("too long to fit" in rows.nth(1).inner_text(), "greyed row says why")
        shot(pg, "3-sheet.png")
        rows.nth(0).click()
        pg.wait_for_function("location.hash.startsWith('#/done/cd34')", timeout=4000)
        check(posts == [{"target": 20_000_000}], f"posted {posts}")
        check(pg.evaluate("location.hash") == "#/done/cd34/lib/700", "new job's Done screen, same route tail")
        pg.close()

        # 6. Preparing, then done: bar on Share's line
        jobs = {"ab12": job(state="encoding", progress=0.43, size=None, file_url=None)}
        pg = page(jobs)
        pg.evaluate("location.hash = '#/done/ab12/lib/700'")
        pg.wait_for_selector("#media.prep img", timeout=8000)
        pg.wait_for_timeout(400)
        check(pg.locator("#cancelBtn").count() == 1, "Cancel export while preparing")
        bar = pg.evaluate("(() => { const r = document.querySelector('.progress').getBoundingClientRect(); return r.top + r.height / 2; })()")
        prep_media = pg.evaluate("document.querySelector('#media').getBoundingClientRect().top")
        shot(pg, "6-preparing.png")
        jobs["ab12"] = job()
        pg.wait_for_selector("#done .dcard", timeout=8000)
        pg.wait_for_timeout(600)
        share = pg.evaluate("(() => { const r = document.querySelector('#shareBtn').getBoundingClientRect(); return r.top + r.height / 2; })()")
        media = pg.evaluate("document.querySelector('#media').getBoundingClientRect().top")
        check(abs(bar - share) <= 8, f"bar on Share's line ({bar:.0f} vs {share:.0f})")
        check(abs(prep_media - media) <= 1, "the still sits where the player plays")
        pg.close()

        # 7. No Share
        pg = page({"ab12": job()}, share=False)
        open_done(pg)
        check(pg.locator(".dmain #dlBtn.primary").count() == 1, "Download primary without Share")
        check(pg.locator(".dlower #dlBtn").count() == 0 and pg.locator(".dlower #keepBtn").count() == 1, "lower row: Keep only")
        shot(pg, "7-noshare.png")
        pg.close()

        # 8. Wide
        pg = page({"ab12": job(size=24_600_000, smaller=SMALLER)}, w=1280, h=800, share=False)
        open_done(pg)
        m = pg.evaluate("(() => { const r = document.querySelector('#media').getBoundingClientRect(); return [r.left, r.right, r.bottom]; })()")
        c = pg.evaluate("(() => { const r = document.querySelector('.dcard').getBoundingClientRect(); return [r.left, r.top]; })()")
        mid = (m[0] + m[1]) / 2
        check(c[1] >= m[2] and abs(mid - 640) < 12 and m[1] - m[0] <= 560, f"one centred column ({m}, {c})")
        shot(pg, "8-wide.png")
        pg.close()

        # 9. Kept
        jobs = {"ab12": job(kept_job="ef56"), "ef56": job("ef56", dest="vault", folder="Movies/The Long Quiet (2019)",
                                                      filename="2024-03-05_10-00-00_The-Long-Quiet_01-02.mp4")}
        pg = page(jobs)
        open_done(pg)
        pg.wait_for_timeout(500)
        check(pg.locator("#dhExp").inner_text() == "In vault", "header In vault")
        check(pg.locator("#keepArea .btn.kept").count() == 1, "In vault button")
        check(pg.locator(".kept-path").count() == 0, "no path without a clash")
        check([t.strip() for t in pg.locator(".dquiet .btn").all_inner_texts()] == ["Clip another part", "Done"], "Clip another part")
        shot(pg, "9-kept.png")
        pg.close()

        # 10. Vault off
        pg = page({"ab12": job()}, vault=False)
        open_done(pg)
        check(pg.locator("#keepBtn").count() == 0 and pg.locator("#keepArea").count() == 0, "vault off: no Keep in vault")
        check(pg.locator("#dlBtn").count() == 1, "vault off: Download stays")
        shot(pg, "10-vault-off.png")
        pg.close()
        b.close()
    print(f"\n{len(errs)} failure(s)" if errs else "\nall passed")
    raise SystemExit(1 if errs else 0)


if __name__ == "__main__":
    main()
