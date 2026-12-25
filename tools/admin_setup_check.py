"""Dev-only: /admin's Set up card and the task switches on the status card,
on a phone-sized page, against tools/mock_server.py.

    python3 tools/mock_server.py &        (freshly started: it keeps the last estimate)
    python3 tools/admin_setup_check.py [--shots DIR]

Clears the card's stored answers in the mock's settings database first.
Checks: a fresh install shows Set up above Background tasks with three rows
in order (Library-wide dialogue search, Match subtitles to audio, User
limits), each with a bold Recommended line, Match's buttons both grey; the
card says reading pauses while anyone is watching only while Run during
playback is Off; the User limits line follows the default limits; Estimate
runs only when tapped and shows the time for the whole library; Turn on
switches Reading subtitles on and its row goes; Leave off leaves Listening
off and its row goes; Change opens User management at Default limits and the
card goes; reloaded, the card stays gone; the Reading subtitles and
Listening switches sit on their lines and work; Task settings has only Image
subtitles and Run during playback; Read part of the library's estimate
doesn't say "Background index". No page errors.
"""
import argparse
import re
import sqlite3
from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8765"
DB = "/tmp/mc-mock/config/s.db"
H = "{method: 'PUT', headers: {'Content-Type': 'application/json', 'X-Media-Clips': '1'}, body: JSON.stringify(%s)}"
errs = []


def api(pg, method, path, body=None):
    opts = H % body if method == "PUT" else "{method: '%s', headers: {'X-Media-Clips': '1'}}" % method
    return pg.evaluate(f"fetch('{path}', {opts}).then(r => r.json())")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots")
    a = ap.parse_args()
    shot = (lambda pg, n: pg.screenshot(path=f"{a.shots}/{n}.png", full_page=True)) if a.shots else (lambda pg, n: None)
    con = sqlite3.connect(DB)
    con.execute("DELETE FROM meta WHERE key LIKE 'setup_%'")
    con.execute("DELETE FROM settings WHERE key LIKE 'default_%' OR key = 'apply_to_owner'")
    con.commit()
    con.close()
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 412, "height": 915}, color_scheme="dark")
        pg.on("pageerror", lambda e: errs.append(str(e)))
        reqs = []
        pg.on("request", lambda r: reqs.append(r.url))
        pg.goto(f"{URL}/admin")
        api(pg, "POST", "/api/admin/index/stop")
        api(pg, "PUT", "/api/admin/index/match", '{"on": false}')
        api(pg, "PUT", "/api/admin/index/during-playback", '{"run": false}')
        api(pg, "PUT", "/api/admin/settings", '{"values": {}}')
        pg.evaluate("localStorage.removeItem('mc-admin-folds')")
        pg.reload()
        pg.wait_for_selector(".card.setup", timeout=10000)

        # Fresh install: three rows, above Background tasks
        names = pg.locator(".setup .srow .name").all_inner_texts()
        assert names == ["Library-wide dialogue search", "Match subtitles to audio", "User limits"], names
        assert pg.evaluate("document.getElementById('setupCard').nextElementSibling.id") == "bg"
        card = pg.inner_text(".card.setup")
        assert "pauses while anyone is watching" in card, card
        assert "Each user gets up to 720p, clips up to 3:00, and 10 temporary clips at a time, each kept 24 hours." in card, card
        assert pg.locator(".setup .rec").all_inner_texts() == ["Recommended: On", "Recommended: On if your library has English dubs", "Recommended: Keep"]
        assert "Downloads a 480 MB speech model." in pg.locator(".setup .strong-line").inner_text()
        # The accent on the recommended choice; Match's buttons both grey
        assert pg.get_attribute('[data-su="index:on"]', "class") == "btn" and pg.get_attribute('[data-su="limits:keep"]', "class") == "btn"
        assert pg.get_attribute('[data-su="match:on"]', "class") == "gbtn"
        assert not [u for u in reqs if u.endswith("/estimate")], "no estimate until asked"
        shot(pg, "1-fresh")

        # Run during playback On: the pause clause drops
        api(pg, "PUT", "/api/admin/index/during-playback", '{"run": true}')
        pg.reload()
        pg.wait_for_selector(".card.setup")
        assert "pauses while anyone is watching" not in pg.inner_text(".card.setup")
        api(pg, "PUT", "/api/admin/index/during-playback", '{"run": false}')
        pg.reload()
        pg.wait_for_selector(".card.setup")

        # Estimate, only when tapped
        pg.click("#suEst")
        pg.wait_for_function("/titles/.test(document.querySelector('.setup .est').textContent)"
                             " && !/Estimating/.test(document.querySelector('.setup .est').textContent)", timeout=20000)
        est = pg.inner_text(".setup .est")
        assert re.search(r"^(About .+|Under a minute|Nothing to read) for \d+ titles", est), est
        shot(pg, "2-estimate")

        # Turn on: Reading subtitles on, the row goes
        pg.click('[data-su="index:on"]')
        pg.wait_for_function("document.querySelectorAll('.setup .srow').length === 2")
        assert pg.get_attribute('[data-task="bg"]', "aria-checked") == "true"
        assert pg.evaluate("fetch('/api/admin/index').then(r => r.json())")["worker"]["scope"]["scope"] == "all"

        # Leave off: Listening stays off, the row goes
        pg.click('[data-su="match:off"]')
        pg.wait_for_function("document.querySelectorAll('.setup .srow').length === 1")
        assert pg.get_attribute('[data-task="match"]', "aria-checked") == "false"

        # Change: User management opens at Default limits, the card goes
        pg.click('[data-su="limits:change"]')
        pg.wait_for_function("!document.querySelector('.card.setup')")
        assert pg.get_attribute('[data-fold="s-us"]', "aria-expanded") == "true"
        assert pg.is_visible("#defLimits")
        pg.reload()
        pg.wait_for_selector("#ixBody .task")
        assert pg.locator(".card.setup").count() == 0, "answered: no card after a reload"

        # The switches on the status card
        tops = pg.locator("#ixBody .task-top").all_inner_texts()
        assert tops[0].startswith("Reading subtitles") and tops[1].startswith("Listening"), tops
        assert pg.locator("#ixBody .task-top .tog").count() == 2
        pg.click('[data-task="bg"]')
        pg.wait_for_timeout(700)
        assert pg.evaluate("fetch('/api/admin/index').then(r => r.json())")["worker"]["scope"]["scope"] == "off"
        assert pg.get_attribute('[data-task="bg"]', "aria-checked") == "false"
        assert "Switching on downloads a 480 MB speech model." in pg.inner_text("#ixBody .card")
        pg.click("#matchInfo")
        assert "three 40 s stretches" in pg.inner_text("#ixBody .card")
        shot(pg, "3-status")

        # Task settings: the fine-tuning only
        pg.click('[data-fold="c-tasks"]')
        rows = pg.locator("#f-c-tasks .row .name").all_inner_texts()
        assert rows == ["Image subtitles", "Run during playback"], rows
        pg.click('[data-fold="c-tests"]')
        tests = pg.inner_text("#f-c-tests")
        assert "Background index" not in tests and "How long reading the whole library would take" in tests, tests
        shot(pg, "4-task-settings")
        b.close()
    assert not errs, errs
    print("admin setup check: OK")


if __name__ == "__main__":
    main()
