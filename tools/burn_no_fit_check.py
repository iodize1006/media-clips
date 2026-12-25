"""Dev-only: burn-in when no text is written for the voices heard (as in
some anime episodes), against tools/mock_server.py.

    python3 tools/mock_server.py &
    python3 tools/burn_no_fit_check.py

The now-playing item's details are rewritten to such an episode's layout:
Japanese and English audio, an English translation (Full Subtitles) and an
English Signs & Songs track.

1. English dub with a signs track: burn-in on Signs & Songs; Japanese audio
   moves it to the translation; English again back to the signs.
2. No signs track in English (start_off from the server): burn-in starts
   Off and Set as default doesn't offer "Subtitles off"; Japanese audio
   turns it on with the translation; English again turns it Off.
3. Off picked by hand stays Off when the audio changes.
4. A translation whose voices aren't known stays on under either audio.
5. A draft of a clip that started Off reopens Off, and Set as default still
   doesn't offer "Subtitles off".
"""
import json
from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:8765"
errs = []


def check(ok, msg):
    print(("ok   " if ok else "FAIL ") + msg)
    if not ok:
        errs.append(msg)


def layout(signs_lang, voices="jpn"):
    def patch(route):
        r = route.fetch()
        d = r.json()
        d["audio"] = {"index": 1, "desc": "eng", "tracks": [
            {"index": 0, "lang": "jpn", "codec": "aac", "channels": 2, "title": "", "kind": "voices", "dub": False},
            {"index": 1, "lang": "eng", "codec": "aac", "channels": 2, "title": "", "kind": "voices", "dub": False}]}
        subs = d["subtitles"]
        subs["tracks"] = [
            {"pos": 0, "id": 31, "lang": "eng", "codec": "ass", "forced": False, "selected": True, "title": "Full Subtitles", "external": False},
            {"pos": 1, "id": 32, "lang": "eng", "codec": "ass", "forced": False, "selected": False, "title": "Signs & Songs", "external": False}]
        subs["analysis"] = {"lang": "eng", "dialogue": 31, "tracks": {
            "31": {"role": "full", "lang": "eng", "script": "translation", "voices": voices, "kept": 300},
            "32": {"role": "partial", "lang": signs_lang, "kept": 0}}}
        subs["dialogue"] = 31
        subs["default_on"] = True
        subs["pinned"] = False
        no_signs = signs_lang != "eng" and voices != ""
        subs["track"] = dict(subs["tracks"][0 if signs_lang != "eng" else 1])
        subs["start_off"] = no_signs
        route.fulfill(response=r, body=json.dumps(d), headers={**r.headers, "content-type": "application/json"})
    return patch


STATE = """async () => { const {st} = await import('/js/clip/clip.js'); const T = await import('/js/clip/tracks.js');
  return {on: T.subsOn(), id: String(st.subId), audio: st.audio, auto: !!st.burnOffAuto}; }"""
AUDIO = """async v => { const s = document.getElementById('audioSel'); s.value = String(v);
  s.dispatchEvent(new Event('change', {bubbles: true})); }"""
ROW = "() => { const r = document.getElementById('defRow'); return !r || r.hidden ? '' : r.innerText.replace(/\\s+/g, ' ').trim(); }"


def open_(b, signs_lang, voices="jpn", page=None):
    pg = page or b.new_page(viewport={"width": 390, "height": 844})
    if page is None:
        pg.on("pageerror", lambda e: errs.append(f"page error: {e}"))
        pg.add_init_script("try { localStorage.clear(); } catch {}")
        pg.route(lambda u: "/api/now-playing/55" in u and "/frame/" not in u, layout(signs_lang, voices))
    pg.goto(f"{URL}/#/clip/now/55?range=60-63")
    pg.wait_for_timeout(4000)
    return pg


with sync_playwright() as p:
    b = p.chromium.launch()
    pg = open_(b, "eng")
    s = pg.evaluate(STATE)
    check(s["on"] and s["id"] == "32", f"1. English dub: Signs & Songs burned in: {s}")
    pg.evaluate(AUDIO, 0); pg.wait_for_timeout(300); s = pg.evaluate(STATE)
    check(s["on"] and s["id"] == "31", f"1. Japanese audio: the translation: {s}")
    pg.evaluate(AUDIO, 1); pg.wait_for_timeout(300); s = pg.evaluate(STATE)
    check(s["on"] and s["id"] == "32", f"1. English again: the signs: {s}")
    pg.close()

    pg = open_(b, "jpn")
    s = pg.evaluate(STATE)
    check(not s["on"] and s["auto"], f"2. no English signs: starts Off: {s}")
    pg.click("#advSum"); pg.wait_for_timeout(600)
    r = pg.evaluate(ROW)
    check("Subtitles off" not in r, f"2. Set as default doesn't offer Subtitles off: {r!r}")
    pg.evaluate(AUDIO, 0); pg.wait_for_timeout(300); s = pg.evaluate(STATE)
    check(s["on"] and s["id"] == "31", f"2. Japanese audio: on with the translation: {s}")
    pg.evaluate(AUDIO, 1); pg.wait_for_timeout(300); s = pg.evaluate(STATE)
    check(not s["on"], f"2. English again: Off: {s}")
    pg.evaluate(AUDIO, 0); pg.wait_for_timeout(300)
    pg.evaluate("() => { const s = document.getElementById('trackSel'); s.value = 'off'; s.dispatchEvent(new Event('change', {bubbles: true})); }")
    pg.wait_for_timeout(300)
    pg.evaluate(AUDIO, 1); pg.wait_for_timeout(300); pg.evaluate(AUDIO, 0); pg.wait_for_timeout(300)
    s = pg.evaluate(STATE)
    check(not s["on"], f"3. Off by hand stays Off across audio changes: {s}")
    pg.close()

    # 4. Whose voices the translation is for can't be told:
    # not known to be missing, so burn-in keeps its track under English.
    pg = open_(b, "jpn", voices="")
    s = pg.evaluate(STATE)
    check(s["on"] and s["id"] == "31", f"4. unknown voices: stays on: {s}")
    pg.evaluate(AUDIO, 0); pg.wait_for_timeout(300); pg.evaluate(AUDIO, 1); pg.wait_for_timeout(300)
    s = pg.evaluate(STATE)
    check(s["on"] and s["id"] == "31", f"4. unknown voices, audio back to English: still on: {s}")
    pg.close()

    # 5. An auto-Off open left as a draft keeps the auto-Off.
    pg = open_(b, "jpn")
    pg.evaluate("""async () => { const C = await import('/js/clip/clip.js'); const R = await import('/js/clip/range.js');
      C.st.end = C.st.end + 1; C.drafts.add(C.st.key); R.remember(); }""")
    pg.goto(f"{URL}/#/"); pg.wait_for_timeout(1500)
    open_(b, "jpn", page=pg)
    s = pg.evaluate(STATE)
    check(not s["on"] and s["auto"], f"5. draft reopened: still auto-Off: {s}")
    pg.click("#advSum"); pg.wait_for_timeout(600)
    r = pg.evaluate(ROW)
    check("Subtitles off" not in r, f"5. draft: Set as default doesn't offer Subtitles off: {r!r}")
    b.close()

print("\n" + ("All passed." if not errs else f"{len(errs)} failed:\n  " + "\n  ".join(errs)))
