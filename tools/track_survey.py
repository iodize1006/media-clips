"""Survey for naming dialogue scripts (subtitles vs "dubtitles").

For every movie and episode with English audio beside another language (a
dub), or with two or more English audio tracks: its audio and English
subtitle tracks as the media server titles them, and what the dialogue index
made of each English text track (Subtitles, Dub script, Commentary, or not
indexed). It shows how far track titles can name and pair the scripts on
their own (e.g. an "English (Netflix Dub)" audio track) and how much needs
labels set by hand.

Read-only: Plex listings (50 items per call) and the index opened with
mode=ro. Nothing is read from the media files. Run in the running container:

    docker exec media-clips python3 /app/tools/track_survey.py > track-survey.txt

Options: --all also lists files whose English text is a
single indexed script with plain titles (the common case, left out by
default to keep the report short); --grep TEXT only titles or paths with TEXT.
"""
import argparse
import json
import os
import re
import sqlite3
import sys
import urllib.request
from collections import Counter, defaultdict

sys.path.insert(0, "/app")
sys.path.insert(0, os.getcwd())

import clipper as c          # noqa: E402  PLEX_URL, PLEX_TOKEN from the app's env
import index_db as IX        # noqa: E402
import worker as W           # noqa: E402

TEXT = {"srt", "subrip", "ass", "ssa", "vtt", "webvtt", "mov_text", "text", "smi"}
IMAGE = {"pgs", "hdmv_pgs_subtitle", "vobsub", "dvd_subtitle", "dvdsub"}
# Words that say nothing about which dub a track belongs to.
GENERIC = set("""english eng en dub dubbed dubtitles dubtitle sub subs subtitle subtitles full dialogue dialogues
    sdh cc closed captions caption forced signs songs and the of original stereo mono surround 2 0 1 5 7 6 ch
    flac ac3 eac3 aac dts hd ma truehd atmos opus lpcm pcm audio track default commentary hi hearing impaired
    us uk american british version""".split())
DUB_WORD = re.compile(r"\bdub|dubtitle|\bsdh\b|\bcc\b|closed caption", re.I)
COMMENT = re.compile(r"comment", re.I)
DUBBED = re.compile(r"\bdub", re.I)


def title_class(title):
    """What an image track's title says: "dub" (SDH, CC, dub), "other"
    (full subtitles, signs, forced: not a dub script) or "unknown"."""
    t = title or ""
    if DUB_WORD.search(t):
        return "dub"
    if re.search(r"full|subtitle|\bsubs?\b|sign|song|forced|commentary|translat|official|retail|dialog", t, re.I):
        return "other"
    return "unknown"


TRANSLATION_WORD = re.compile(r"\bfull\b|\bsubs?\b|subtitle|translat|honorific|literal", re.I)


def plex_json(path, timeout=60):
    req = urllib.request.Request(f"{c.PLEX_URL}{path}", headers={
        "X-Plex-Token": c.PLEX_TOKEN, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def words(title):
    """A title's distinctive words: "English (Tidewater Studios Dub)" -> {tidewater, studios}."""
    return {w for w in re.findall(r"[a-z0-9]+", (title or "").lower()) if w not in GENERIC and not w.isdigit()}


def kind(s):
    codec = (s.get("codec") or "").lower()
    return "text" if codec in TEXT else "image" if codec in IMAGE else codec or "?"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--grep", default="")
    a = ap.parse_args()
    src = W.PlexSource(plex_json)
    raw = []
    for s in src.sections():
        k = 1 if s["type"] == "movie" else 4
        raw += src._list(f"/library/sections/{s['key']}/all?type={k}")
    items = [(m, e) for m in raw for e in [W.entry(m)] if e]
    print(f"Movies and episodes with a file: {len(items)}", file=sys.stderr)
    streams = src.streams([e["rating_key"] for _, e in items])

    try:
        con = sqlite3.connect(f"file:{IX.DB_PATH}?mode=ro", uri=True, timeout=10)
        con.execute("SELECT 1 FROM media LIMIT 1")
    except sqlite3.OperationalError:
        con = sqlite3.connect(f"file:{IX.DB_PATH}?mode=ro&immutable=1", uri=True)
    scripts = defaultdict(dict)                  # path -> {stream id: script}
    for path, sid, script in con.execute("SELECT path, stream_id, script FROM media WHERE language = 'eng'"):
        scripts[os.path.realpath(path)][str(sid)] = script or "?"

    totals = Counter()
    shows = defaultdict(set)                     # total line -> show or movie names (episodes inflate counts)
    audio_titles, sub_titles = Counter(), Counter()
    groups = defaultdict(list)                   # (group name, layout) -> [file label]

    def count(k, name):
        totals[k] += 1
        shows[k].add(name)

    for m, e in items:
        st = streams.get(e["rating_key"]) or []
        aud = [s for s in st if s.get("streamType") == 2]
        subs = [s for s in st if s.get("streamType") == 3]
        name = m.get("grandparentTitle") or f"{m.get('title')} ({m.get('year') or '?'})"
        # Commentary tracks aren't a dub (e.g. English + a commentary).
        aud_main = [s for s in aud if not COMMENT.search(s.get("title") or "")]
        alangs = [s.get("languageCode") or "und" for s in aud_main]
        eng_a = [s for s in aud_main if s.get("languageCode") == "eng"]
        foreign = [l for l in alangs if l not in ("eng", "und")]
        if not eng_a or not foreign:
            continue
        # A foreign film or show with an English dub: the first audio isn't
        # English, or an English track calls itself a dub (e.g. a
        # "... Dub" track first). Otherwise English is the original (e.g.
        # a film with a Chinese dub) and its English text is the film's own.
        if alangs[0] == "eng" and not any(DUBBED.search(s.get("title") or "") for s in eng_a):
            count("(English original with a foreign dub: left out)", name)
            continue
        count("files: foreign original with an English dub", name)
        if len(eng_a) >= 2:
            count("  2+ English dub audio tracks", name)
        eng_s = [s for s in subs if s.get("languageCode") in ("eng", None, "")]
        idx = scripts.get(os.path.realpath(e["path"]), {})
        text = [s for s in eng_s if kind(s) == "text"]
        image = [s for s in eng_s if kind(s) == "image"]
        n_scripts = sum(1 for sc in idx.values() if sc in ("translation", "dub", "original"))
        has_dub = any(sc == "dub" for sc in idx.values())
        if not text and not image:
            count("  no English subtitle track at all", name)
        elif not idx:
            count("  English subtitles, none indexed (image only, or not read)", name)
        elif n_scripts >= 2:
            count("  2+ English scripts indexed" + (" (one labelled Dub script)" if has_dub else " (none labelled Dub script)"), name)
        elif has_dub:
            count("  1 English script indexed: Dub script", name)
        elif "original" in idx.values():
            count("  1 English script indexed, labelled as the original language (wrong: it's a dub file)", name)
        else:
            count("  1 English script indexed: Subtitles", name)
        # English image tracks never read (OCR runs only for files with no
        # text), sorted by what their title says they are.
        unread = [s for s in image if str(s.get("id")) not in idx]
        if unread and idx and not has_dub:
            cls = {title_class(s.get("title")) for s in unread}
            if "dub" in cls:
                count("  unread English image track titled SDH / CC / dub (likely the dub script)", name)
            elif "unknown" in cls:
                count("  unread English image track, untitled or unclear (may be the dub script)", name)
            else:
                count("  unread English image track titled full / signs / forced (not a dub script)", name)
        if len(eng_a) >= 2:
            a_words = [words(s.get("title")) for s in eng_a]
            named = [w for w in a_words if w]
            count("  2+ English dubs: told apart by title" if len(set(map(frozenset, named))) == len(eng_a)
                  else "  2+ English dubs: titles don't tell them apart", name)
        a_words = [words(s.get("title")) for s in eng_a]
        pairs = sum(1 for s in text if words(s.get("title")) and any(words(s.get("title")) & aw for aw in a_words))
        if pairs:
            count("  an English text track pairs with an English audio track by title", name)
        if any(DUB_WORD.search(s.get("title") or "") for s in text):
            count("  an English text track's title says dub / SDH / CC", name)
        for s in eng_a:
            audio_titles[(s.get("title") or "(untitled)").strip()] += 1
        for s in eng_s:
            sub_titles[f"{kind(s)}: {(s.get('title') or '(untitled)').strip()}"] += 1

        plain = len(idx) <= 1 and not image and not pairs and len(eng_a) < 2
        if plain and not a.all:
            continue
        show = m.get("grandparentTitle")
        if a.grep and a.grep.lower() not in (name + e["path"]).lower():
            continue
        layout = (tuple(f"{s.get('languageCode') or 'und'} '{s.get('title') or ''}'" for s in aud),
                  tuple(f"{kind(s)} {s.get('codec')} '{s.get('title') or ''}'"
                        f"{' forced' if s.get('forced') else ''}{' SDH' if s.get('hearingImpaired') else ''}"
                        f" -> {idx.get(str(s.get('id')), 'not indexed')}" for s in eng_s))
        label = f"S{int(m.get('parentIndex') or 0):02d}E{int(m.get('index') or 0):02d}" if show else os.path.basename(e["path"])
        groups[(name, layout)].append(label)

    print("== Totals (files · shows and movies) ==")
    for k, v in totals.items():
        print(f"{v:7d} · {len(shows[k]):5d}  {k}")
    print("\n== English audio track titles (top 60) ==")
    for t, n in audio_titles.most_common(60):
        print(f"{n:7d}  {t}")
    print("\n== English subtitle track titles in those files (top 80) ==")
    for t, n in sub_titles.most_common(80):
        print(f"{n:7d}  {t}")
    print(f"\n== Files by track layout{' (all)' if a.all else ' (skipping one plain indexed script)'} ==")
    for (name, (aud, subs)), labels in sorted(groups.items(), key=lambda g: g[0][0].lower()):
        eps = labels[0] if len(labels) == 1 else f"{len(labels)} files: {labels[0]} … {labels[-1]}"
        print(f"\n{name}  [{eps}]")
        print("  audio:     " + " | ".join(aud))
        for s in subs or ("(no English subtitles)",):
            print("  subtitle:  " + s)


if __name__ == "__main__":
    main()
