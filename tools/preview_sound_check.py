"""Dev-only: preview sound at End, against tools/mock_server.py.

    python3 tools/mock_server.py &
    python3 tools/preview_sound_check.py

With H.264 and AAC, as a real server sends (needs a browser that plays
them: Google Chrome, not Playwright's Chromium):

    python3 tools/mock_server.py --h264 --port 8766 --tmp /tmp/mc-mock-h264 &
    python3 tools/preview_sound_check.py --chrome /usr/bin/google-chrome --port 8766

A. Sound trimmed at End (browsers with Media Source Extensions):
1. The preview loads as two parts into the one video element: the player
   holds the sound up to End and no further, the picture past it.
2. ↺ and Check ending play with sound, never muted, the volume untouched,
   and stop on End. While one plays the player holds no picture from End
   on (a late stop can't show the next shot); stopped, it holds it again.
3. End nudged in, then out (inside the 2 s pad): no new render, and at the
   next play the sound held ends at the new End each time.
4. The fallback lead isn't in use.
B. The fallback (no MediaSource, as on iPhone), Lead override 0.8 s:
5. The one file plays; about 0.8 s before End the video is muted with the
   cover up (the picture held), and it stops at End; the fallback lead
   is in use.
C. Which player a Safari gets (the choice only; this isn't Safari):
6. An iPhone with Managed Media Source: trimmed. Only a plain MediaSource
   (Safari before 17.1 on Mac and iPad): the one file.
(Not checked here: the sound as heard over a real output. Headless Chrome
has no output delay, so that needs a recording of a real phone.)
"""
import sys
from playwright.sync_api import sync_playwright

import argparse
_ap = argparse.ArgumentParser()
_ap.add_argument("--chrome", help="path of a browser to use in place of Playwright's Chromium")
_ap.add_argument("--port", type=int, default=8765)
ARGS = _ap.parse_args()
URL = f"http://127.0.0.1:{ARGS.port}/#/clip/lib/700?at=60-63.5&ns=64&from=search"
ok = True


def check(cond, msg):
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + msg)


SAMPLE = """(async () => {
  const {st} = await import('/js/clip/clip.js');
  const v = document.getElementById('vpVid'), c = document.getElementById('vpCover');
  const out = [];
  const t0 = performance.now();
  await new Promise(done => {
    const tick = () => {
      const ap = st.ap;
      out.push({ms: performance.now() - t0, t: ap && ap.audio ? ap.base + ap.audio.currentTime : null,
                end: ap ? ap.end : null, playing: !!(ap && ap.playing), muted: v.muted, vol: v.volume,
                cover: !c.hidden, paused: v.paused,
                pic: st.vpLoaded && st.vpLoaded.trim && st.vpLoaded.trim.vb.buffered.length ? st.vpLoaded.trim.vb.buffered.end(0) + st.vpLoaded.start : null});
      if (performance.now() - t0 > 9000 || (out.length > 20 && ap && !ap.playing && !ap.loading && v.paused && !out[out.length - 2].playing && out.some(o => o.playing))) {
        setTimeout(() => { out.push({after: true, cover: !c.hidden, muted: v.muted, paused: v.paused,
                                     t: ap.base + ap.audio.currentTime, end: ap.end}); done(); }, 700);
        return;
      }
      requestAnimationFrame(tick);
    };
    tick();
  });
  return out;
})()"""


def run(pg, btn, label, from_start, mute):
    pg.click(btn)
    rows = pg.evaluate(SAMPLE)
    after = rows[-1]
    live = [r for r in rows[:-1] if r.get("playing")]
    check(len(live) > 10, f"{label}: it played ({len(live)} samples)")
    if not live:
        return
    end = live[0]["end"]
    if from_start:
        early = [r for r in live if r["t"] is not None and r["t"] < end - 1.2]
        check(early and all(not r["muted"] and abs(r["vol"] - 1) < 1e-6 for r in early), f"{label}: sound on")
    first = next((r for r in live if r["muted"]), None)
    if mute:
        check(first is not None, f"{label}: muted before End")
        if first:
            lead = end - first["t"]
            check(.6 <= lead <= 1.0, f"{label}: muted {lead:.2f} s before End (override 0.8 + 0.02)")
            check(first["cover"], f"{label}: the picture held (cover up) at the mute")
    else:
        check(first is None, f"{label}: never muted")
        # While it plays the player holds no picture from End on (from 0.3 s in: taking it out isn't waited for).
        late = [r for r in live[len(live) // 4:] if r.get("pic") is not None]
        # What's held ends where its last frame ends. The picture is cut a quarter frame before End when End is
        # between frames or on a cut (not on a tenth), a quarter frame after it when it's on a tenth.
        tenth = abs(end * 10 - round(end * 10)) < 1e-6
        lim = end + (1.25 if tenth else .75) / 24 + .002   # the cut point (End ± a quarter frame) plus one frame's length
        check(late and all(r["pic"] <= lim for r in late), f"{label}: nothing past the clip's last frame held while playing (held to {max(r['pic'] for r in late):.3f}, End {end:.3f})" if late else f"{label}: picture samples")
    check(all(abs(r["vol"] - 1) < 1e-6 for r in rows[:-1]), f"{label}: the volume never turned down")
    check(after["paused"] and after["t"] < end + .001 and after["t"] > end - .12, f"{label}: stopped at End ({after['t']:.3f} / {end:.3f})")
    check(not after["cover"], f"{label}: the cover is down after the stop")


STATE = """(async () => {
  const {st} = await import('/js/clip/clip.js');
  const v = st.vpLoaded, t = v && v.trim, vid = document.getElementById('vpVid');
  const ends = b => (b.length ? b.end(b.length - 1) : 0);
  return {trim: !!t, id: v && v.id, base: v && v.start, vend: v && v.end, end: st.end,
          sound: t ? ends(t.ab.buffered) + v.start : null, picture: ends(vid.buffered) + (v ? v.start : 0),
          blob: vid.src.startsWith('blob:')};
})()"""


def open_clip(cx, errs):
    pg = cx.new_page()
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto(URL)
    pg.wait_for_timeout(4000)
    pg.click("button:text-is('Refine')")
    pg.wait_for_timeout(1200)
    return pg


def trimmed(b, errs):
    cx = b.new_context(viewport={"width": 412, "height": 915}, color_scheme="dark")
    pg = open_clip(cx, errs)
    pg.evaluate("(async () => { const {MotionTokens} = await import('/js/devpanel.js'); MotionTokens.setPanel(true); })()")
    asks = []
    pg.on("request", lambda r: asks.append(r.url) if r.method == "POST" and "/api/video-preview" in r.url else None)
    run(pg, "#chkS", "A ↺", True, mute=False)
    s0 = pg.evaluate(STATE)
    check(s0["trim"] and s0["blob"], f"A: loaded in parts into the one player (trim {s0['trim']})")
    check(abs(s0["sound"] - s0["end"]) < .03, f"A: the player's sound ends at End ({s0['sound']:.3f} / {s0['end']:.3f})")
    check(s0["picture"] > s0["end"] + 1, f"A: the picture is held past End, for edge frames ({s0['picture']:.3f})")
    pg.wait_for_timeout(400)
    run(pg, "#chkE", "A Check ending", False, mute=False)
    n = len(asks)
    prev = s0["end"]
    for label, k in (("in", 1), ("out", 2), ("out again", 2)):   # Refine's arrow bar: |‹ ‹ › ›|
        t = pg.evaluate("(() => { const r = document.querySelector('#hEnd .tab').getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; })()")
        pg.mouse.click(*t)
        pg.wait_for_timeout(700)
        q = pg.evaluate(f"(() => {{ const r = document.querySelectorAll('#stepBar button')[{k}].getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; }})()")
        for _ in range(3):
            pg.mouse.click(*q)
            pg.wait_for_timeout(250)
        pg.wait_for_timeout(300)
        pg.mouse.click(10, 10)
        pg.wait_for_timeout(700)
        sx = pg.evaluate(STATE)
        check(abs(sx["sound"] - sx["end"]) < .03, f"A End nudged {label}: the sound is fed to the new End before any play ({sx['sound']:.3f} / {sx['end']:.3f})")
        run(pg, "#chkS", f"A End nudged {label}, ↺", True, mute=False)
        s1 = pg.evaluate(STATE)
        check(s1["trim"] and abs(s1["sound"] - s1["end"]) < .03, f"A End nudged {label}: the sound held ends at the new End ({s1['sound']:.3f} / {s1['end']:.3f})")
        check(s1["id"] == s0["id"], f"A End nudged {label}: the same render")
        check(abs(s1["end"] - prev) > .05, f"A End nudged {label}: End moved ({prev:.3f} → {s1['end']:.3f})")
        prev = s1["end"]
        pg.wait_for_timeout(300)
    check(len(asks) == n or pg.evaluate(STATE)["id"] == s0["id"], "A: no new render for the nudges")
    probe = pg.evaluate("(async () => { const {SoundFallback} = await import('/js/devpanel.js'); return SoundFallback.needed; })()")
    check(probe is False, "A: the fallback lead isn't in use")
    log = pg.evaluate("(async () => { const {FrameLog} = await import('/js/devpanel.js'); return FrameLog.text(); })()")
    check("sound trimmed at End" in log and "muted, picture held" not in log, "A: frame log says 'sound trimmed at End', no mute")
    pg.evaluate("(async () => { const {MotionTokens} = await import('/js/devpanel.js'); MotionTokens.setPanel(false); })()")
    cx.close()


def fallback(b, errs):
    cx = b.new_context(viewport={"width": 412, "height": 915}, color_scheme="dark")
    cx.add_init_script("delete window.MediaSource; delete window.ManagedMediaSource;")
    pg = open_clip(cx, errs)
    pg.evaluate("(async () => { const {MotionTokens} = await import('/js/devpanel.js'); MotionTokens.setPanel(true); MotionTokens.setDelay(0.8); })()")
    run(pg, "#chkS", "B ↺", True, mute=True)
    s = pg.evaluate(STATE)
    check(not s["trim"] and not s["blob"], "B: the one file plays")
    pg.wait_for_timeout(400)
    run(pg, "#chkE", "B Check ending", False, mute=True)
    probe = pg.evaluate("(async () => { const {SoundFallback} = await import('/js/devpanel.js'); return SoundFallback.needed; })()")
    check(probe is True, "B: the fallback lead is in use")
    pg.evaluate("(async () => { const {MotionTokens} = await import('/js/devpanel.js'); MotionTokens.setDelay(0); MotionTokens.setPanel(false); })()")
    cx.close()


IPHONE_UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"


def safari(b, errs):
    """The choice of player only (this isn't Safari): with Managed Media
    Source the sound is trimmed; with a plain MediaSource alone, as an older
    Safari, the one file plays."""
    for managed in (True, False):
        cx = b.new_context(viewport={"width": 390, "height": 844}, color_scheme="dark", user_agent=IPHONE_UA)
        cx.add_init_script("Object.defineProperty(navigator, 'platform', {get: () => 'iPhone'});"
                           + ("window.ManagedMediaSource = window.MediaSource;" if managed else "delete window.ManagedMediaSource;"))
        pg = open_clip(cx, errs)
        pg.click("#chkS")
        pg.wait_for_function("!document.getElementById('vpVid').paused", timeout=60000)
        pg.wait_for_timeout(4500)
        s = pg.evaluate(STATE)
        if managed:
            check(s["trim"] and abs(s["sound"] - s["end"]) < .03, f"C iPhone with Managed Media Source: sound trimmed at End ({s['sound']})")
        else:
            check(not s["trim"] and not s["blob"], "C Safari with only a plain MediaSource: the one file plays")
        cx.close()


def main():
    errs = []
    with sync_playwright() as p:
        b = p.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"],
                              **({"executable_path": ARGS.chrome} if ARGS.chrome else {}))
        trimmed(b, errs)
        fallback(b, errs)
        safari(b, errs)
        check(not errs, f"no page errors {errs[:2]}")
        b.close()
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
