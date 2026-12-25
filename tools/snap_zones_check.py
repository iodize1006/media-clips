"""Dev-only: Dev panel → Snap zones draws while an edge is
dragged in Refine and goes away on release, against tools/mock_server.py.

    python3 tools/mock_server.py &
    python3 tools/snap_zones_check.py

/api/cuts is faked with one cut at 61.0 s; Start (60.0) is dragged onto
it, then past where it lets go (1.5 zones): the magnet holds it until then,
the overlay marks that line, the readout says so. Screenshots in /tmp.
"""
from playwright.sync_api import sync_playwright
from snap_bump_check import URL, cuts


def main():
    errs = []
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 412, "height": 880})
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.route("**/api/cuts?*", cuts)
        pg.add_init_script("globalThis.__holdLongOnly = true")   # these slow drags measure the resting scale
        pg.add_init_script("localStorage.setItem('motionTuning', JSON.stringify({panel: true, panelOpen: false, snapZones: true, snapTune: {zone: 14}}))")
        pg.goto(f"{URL}/#/clip/now/55?range=60-64")
        pg.wait_for_timeout(3500)
        if not pg.locator("#dpanel").is_hidden():
            pg.click('#modeseg [data-mode="timeline"]')
            pg.wait_for_timeout(1200)
        pg.wait_for_timeout(1500)
        hs, he = pg.locator("#hStart").bounding_box(), pg.locator("#hEnd").bounding_box()
        pps = (he["x"] - hs["x"]) / 4.0
        x0, y = hs["x"] + hs["width"] / 2, hs["y"] + hs["height"] - 20
        X = lambda t: x0 + (t - 60.0) * pps
        state = lambda: pg.evaluate("""(() => { const z = document.querySelector('.snapzones');
            if (!z || z.hidden) return null;
            return {cls: [...z.querySelectorAll('.z')].map(i => i.className.split(' ')[1]), lg: z.querySelectorAll('.lg').length, txt: z.querySelector('.zt').innerText}; })()""")
        pg.mouse.move(x0, y); pg.mouse.down()
        seen = []
        t = 60.0
        for t in [60.2 + i * .05 for i in range(17)]:            # slowly up to the cut
            pg.mouse.move(X(t), y); pg.wait_for_timeout(60)
        s1 = state(); seen.append(s1)
        pg.screenshot(path="/tmp/zones_hold.png")
        for k in range(1, 23):                                     # past the zone (14 px): free
            pg.mouse.move(X(61.0) + k, y); pg.wait_for_timeout(60)
        s2 = state(); seen.append(s2)
        pg.screenshot(path="/tmp/zones_off.png")
        pg.mouse.up(); pg.wait_for_timeout(400)
        s3 = state()
        b.close()
    print(s1, s2, s3, sep="\n")
    assert s1 and s1["txt"].startswith("zone 14 · lets go at 21 px"), s1  # the Dev panel's width applies; 1.5 zones to let go
    assert s1 and "hold" in s1["cls"] and "on Cut" in s1["txt"] and s1["lg"] == 2, s1
    assert s2 and "hold" not in s2["cls"] and "on Cut" not in s2["txt"], s2
    assert s3 is None, "gone on release"
    assert not errs, errs
    print("snap zones check: ok")


if __name__ == "__main__":
    main()
