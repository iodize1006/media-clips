"""ingest.py - the rules that turn subtitle tracks into dialogue lines.

Pure functions, no file or network I/O (indexer.py reads the tracks):

    t = analyse_track(meta, ass_text)          # one track: clean lines, language
    pick = choose(tracks, want="eng", audio_langs=["eng", "jpn"], duration_s=1380)
    pick["index"]       # tracks to index (one per distinct script)
    pick["dialogue"]    # the one Dialogue mode lists

Every text track arrives as ASS (ffmpeg converts SRT/VTT/mov_text to ASS,
which keeps styles and positioning for the rules below).

The rules:
1. Language comes from the text, not the tag. On dual-audio anime the tag
   names the audio a track goes with (a track tagged jpn can be the full
   English translation, and the `eng` one beside it only the ED's lyrics).
   2-letter codes of every language with a word list are understood.
2. Clean, then classify. Songs (OP/ED styles, karaoke, lyrics), on-screen
   text (sign-named styles, typesetting, lines positioned outside the
   subtitle band, credits), drawings and stacked duplicates are dropped;
   every other line is dialogue. A line is a leftover drawing only in a
   drawing's shape ("m 0 0 l ..."), so "42." and "3... 2... 1..." are
   dialogue. In a cue of two speakers ("- Hi.\\N- ♪ La la ♪") only the sung
   speaker is dropped. Speaker labels ("ANNA:") are left out of indexed and
   listed lines (speakerless).
3. A track left with few lines is signs/songs ("partial") and isn't
   indexed. A language with no full track by that measure gets a second
   look: a track not marked forced counts as full with 1 line a minute, or
   200 lines whatever the runtime, so films that barely talk are still
   searchable. A text track with events but no dialogue left after the
   rules is "partial" too, not "empty" (typeset signs built from one-letter
   slices), so burn-in can start on it under a dub with no script. "empty"
   is a track with no events at all, an OCR'd image track that kept
   nothing, or one labelled so by hand.
4. Near-duplicate full tracks (SDH vs plain, honorifics or not, SRT and ASS
   copies) keep one: a track inside the file over a sidecar (a downloaded
   .srt may be timed for another release), then plain over SDH, then Plex's
   selected track, then the longest. When a language's dialogue comes only
   from sidecars, indexer.py OCRs the file's image tracks.
5. Each indexed track gets a script: original, translation or dub.
6. Commentary tracks are found and set apart (script "commentary": indexed,
   left out of search unless asked for, never Dialogue mode's pick). By
   title, or by content for untitled ones (a disc can hold four untitled
   English commentaries beside the film's track; all are read and indexed,
   and by length alone Dialogue mode would take a commentary): see
   find_commentary. Marks set on /admin (track_roles) steer it.

INGEST_VERSION goes up whenever a rule changes what gets indexed or what is
stored with it (track roles, indexer.file_versions), so stored raw tracks
are cleaned again (indexer.py) instead of re-reading files.
"""
import re
from collections import Counter
from dataclasses import dataclass, field

INGEST_VERSION = 16

MIN_DENSITY = 2.0      # kept lines per minute of runtime for a full dialogue track
MIN_SHARE = 0.25       # ... and at least this share of the best track's lines
MIN_LINES = 10         # ... and never fewer than this
SPARSE_DENSITY = 1.0   # a language with no full track: an unforced track at this many lines a minute
SPARSE_LINES = 200     # ... or this many lines, whatever the runtime
DUP_SIMILARITY = 0.5   # shared 3-word runs over the smaller track: same script
TAG_TRUST = 0.04       # the tagged language's common words, as a share of all words, below which the tag is ignored
# Commentary by content (find_commentary), English tracks only:
COMM_RATIO = 0.5       # at least this share of the reference track's lines (only a floor)
COMM_ALIGN = 3.0       # line starts meeting the reference's no more than this many times chance
COMM_WINDOW_MS = 400   # ... within this much of each other
# A sidecar with the same words as a track inside the file, whose lines
# don't start where the inside track's do: timed for another release (the
# right lines at the wrong times, which would otherwise read "Matches
# audio"). Flagged, never re-timed.
# Measured as the share of the sparser track's line starts with one of the
# other's nearby (split lines don't dilute it), against the same share with
# the timing moved by a few odd amounts (this file's own chance level, dense
# dialogue included). Same release: ~1; any steady offset past ~0.6 s or a
# drift: about chance.
# Some dialogue is too dense to tell (chance near 1): left unflagged.
SYNC_WINDOW_MS = 600   # a start this close counts (sources timed ~0.5 s early still pass)
SYNC_GAIN = 0.5        # in sync: the share closes at least half the gap from chance to all
SYNC_BLIND = 0.9       # chance this high (dialogue too dense for the window): not judged
SYNC_PROBES_MS = (7300, 13100, 29700, 61300)   # chance: the share with the timing moved this far (both ways)
SYNC_LINES = 30        # judged only with at least this many lines on each side
COMM_TALK = 0.03       # and filmmaking words in at least this share of its lines
COMM_TALK_X = 3.0      # ... and this many times the lean track's share
COMM_TALK_LOW = 0.015  # in-character commentary: a little filmmaking talk...
COMM_ALIGN_LOW = 1.5   # ... with timing plainly unrelated (no more than this times chance)
COMM_RATIO_LOW = 0.8   # ... and talking most of the way through (this share of the reference's lines)

# ---------- parsing ----------


@dataclass
class Event:
    style: str
    start_ms: int
    end_ms: int
    raw: str


def _ass_ms(t):
    h, m, s = t.strip().split(":")
    return round((int(h) * 3600 + int(m) * 60 + float(s)) * 1000)


class Events(list):
    """parse_ass() result: the events, plus the script's canvas (PlayResX/Y;
    ASS's default 384x288 when unset) for reading \\pos coordinates."""
    res = (384, 288)


def parse_ass(text):
    """Dialogue events of an ASS file (Comment events skipped), in file order."""
    out, fmt, section = Events(), None, ""
    rx = ry = None
    for line in text.replace("\r", "").split("\n"):
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            section, fmt = s.lower(), None
            continue
        if section == "[script info]":
            k, _, v = s.partition(":")
            if k.strip().lower() in ("playresx", "playresy") and v.strip().isdigit():
                if k.strip().lower() == "playresx":
                    rx = int(v)
                else:
                    ry = int(v)
            continue
        if section != "[events]":
            continue
        if s.lower().startswith("format:"):
            fmt = [x.strip().lower() for x in s[7:].split(",")]
            continue
        kind, _, rest = s.partition(":")
        if kind != "Dialogue" or not fmt:
            continue
        parts = rest.lstrip().split(",", len(fmt) - 1)
        if len(parts) != len(fmt):
            continue
        r = dict(zip(fmt, parts))
        try:
            out.append(Event(r.get("style", "").strip(), _ass_ms(r["start"]), _ass_ms(r["end"]),
                             r.get("text", "")))
        except (KeyError, ValueError, OverflowError):     # "inf" / "Infinity": one line, not the file
            continue
    if rx or ry:
        # One of the two set: ASS players scale the other to 4:3 (VSFilter).
        out.res = (rx or round(ry * 4 / 3), ry or round(rx * 3 / 4))
    return out


# ---------- cleaning ----------

_OVERRIDE = re.compile(r"\{[^}]*\}")
_HTML = re.compile(r"</?[a-zA-Z][^>]*>")
_KARAOKE = re.compile(r"\\[kK][fo]?\d")
_POSITIONED = re.compile(r"\\(?:pos|move)\s*\(")
_POS = re.compile(r"\\pos\s*\(\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)")
# Typesetting: scaled, rotated, clipped, moving or re-fonted text. Colour,
# italics and alignment are left out: dialogue uses those (some
# scripts colour off-screen speakers blue).
_TYPESET = re.compile(r"\\(?:fs\d|fn|fr[xyz]?\s*-?\d|fa[xy]|i?clip|org|t\s*\(|move)")
_SCALE = re.compile(r"\\fsc[xy]\s*([\d.]+)")   # alone and near 100: a long line squeezed to fit
_CREDIT = re.compile(r"@anidb|^(?:(?:lead\s+)?vocals?|lyrics|composition|composer|arrange(?:ment|d by)|music"
                     r"|(?:english\s+)?translation|translat(?:or|ed by)|timing|time editing|(?:additional\s+)?editing"
                     r"|typesett?ing|encod(?:e|ing)|qc|karaoke)\s*:|^(?:opening|ending|end|insert)\s+(?:theme|song)$",
                     re.I)
_CAST = re.compile(r"^(?:[^\n:]{1,30}:\s*\n)+[^\n:]{1,30}:\s*$")    # "Anna:\nMark:" (credit roll)
_DRAW_MODE = re.compile(r"\\p[1-9]")
# Vector drawing commands left as text: a move to a point, then more
# commands and coordinates (a plain character class would also take "42.",
# "911.", "3... 2... 1..." and "mmm." for drawings).
_NUM = r"-?\d+(?:\.\d+)?"
_DRAWING = re.compile(rf"m\s+{_NUM}\s+{_NUM}(?:\s+(?:[mnlbspc]|{_NUM}))*")
_MUSIC = re.compile(r"[♪♫]")
_SPEAKER_DASH = re.compile(r"^\s*[-‐‑–—]")             # a row that starts another speaker's line
_TL_NOTE = re.compile(r"^\s*(?:tl\s*note|t/n|tn:|translator'?s? note)", re.I)

# Song styles: OP/ED and their variants (EDE, EDR, OP_Romaji, ED English, op1),
# or a song word anywhere in the name.
_SONG_START = re.compile(r"^(?:op|ed)(?:[^a-z]|[a-z]?$)")
_SONG_WORDS = ("opening", "ending", "song", "lyric", "insert", "karaoke", "romaji", "kanji", "kfx")
# On-screen text styles: titles, signs, notes, typesetting. Word-bounded so
# "Subtitle" or "Signature" styles stay dialogue.
_SIGN_STYLE = re.compile(r"(?:^|[\W_\d])(?:(?:ep(?:isode)?[\W_]*)?titles?|signs?|(?:tl)?notes?|ts)(?:$|[\W_\d])")
_SIGN_WORDS = ("typeset", "screen", "logo", "credit", "staff", "eyecatch")


def style_kind(name):
    """'song', 'sign' or None (dialogue) for an ASS style name."""
    n = (name or "").strip().lower()
    if _SONG_START.match(n) or any(w in n for w in _SONG_WORDS):
        return "song"
    if re.search(r"titles?$", n) and not re.search(r"subtitles?$", n):     # "showtitle", "mactitle"
        return "sign"
    if _SIGN_STYLE.search(n) or any(w in n for w in _SIGN_WORDS):
        return "sign"
    return None


def plain_text(raw):
    """Display text of an event: overrides and tags gone, \\N as a newline."""
    t = _OVERRIDE.sub("", raw)
    t = _HTML.sub("", t)
    t = t.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
    lines = [" ".join(l.split()) for l in t.split("\n")]
    return "\n".join(l for l in lines if l)


def _dialogue_like_styles(events):
    """(wide, main). wide: styles spread like dialogue, 20+ events over at
    least 40% of the track; a song-like name there is a character ("Ed"),
    since songs cluster at the OP and ED. Sign names are never exempt:
    signs are spread over an episode too (styles named "Signs" or "signs").
    main: the style with the most events among those with no song or sign
    name, the track's dialogue style."""
    if not events:
        return set(), None
    t0 = min(e.start_ms for e in events)
    t1 = max(e.end_ms for e in events)
    span = max(1, t1 - t0)
    by = {}
    for e in events:
        st = by.setdefault(e.style, [0, e.start_ms, e.end_ms, 0])
        st[0] += 1
        st[1] = min(st[1], e.start_ms)
        st[2] = max(st[2], e.end_ms)
        st[3] += bool(_POSITIONED.search(e.raw))
    wide = {k for k, (n, a, b, _) in by.items() if n >= 20 and (b - a) >= 0.4 * span}
    plain = [k for k in by if not style_kind(k)]
    main = max(plain, key=lambda k: by[k][0]) if plain else None
    return wide, main


def _in_subtitle_band(raw, res):
    """A \\pos inside the band where subtitles sit: lower 30% of the
    canvas, away from the side edges. Some scripts lift overlapping
    speakers there; others nudge speakers left or right."""
    m = _POS.search(raw)
    if not m:
        return False
    w, h = res
    x, y = float(m.group(1)), float(m.group(2))
    return y >= 0.7 * h and 0.1 * w <= x <= 0.9 * w


def _unsung(text):
    """text without its sung speakers, or "" when it's all song. A cue of
    two speakers, each row starting with a dash ("- Hello, John.\\N- ♪ La la
    la ♪"), keeps the speaker who talks; any other cue with a note anywhere
    is a song, as a song's middle rows often carry none."""
    if not _MUSIC.search(text):
        return text
    rows = text.split("\n")
    parts = []
    for row in rows:
        if not parts or _SPEAKER_DASH.match(row):
            parts.append([row])
        else:
            parts[-1].append(row)
    if len(parts) < 2:
        return ""
    return "\n".join(r for part in parts if not any(_MUSIC.search(r) for r in part) for r in part)


def kept_text(ev, styles=True):
    """The text an event is indexed and listed with (clean())."""
    text = plain_text(ev.raw)
    return _unsung(text) if styles else text


def line_drop_reason(ev, styles=True, wide=frozenset(), main=None, res=(384, 288)):
    """Why an event isn't dialogue, or None. styles=False skips the style and
    positioning rules (a track picked by hand still lists everything).
    wide / main: from _dialogue_like_styles(); res: the canvas (Events.res)."""
    raw = ev.raw
    if _DRAW_MODE.search(raw):
        return "drawing"
    text = plain_text(raw)
    if not text or _DRAWING.fullmatch(text):
        return "empty"
    if not styles:
        return None
    if _KARAOKE.search(raw) or not _unsung(text):
        return "song"
    kind = style_kind(ev.style)
    if kind == "sign" or (kind == "song" and ev.style not in wide):
        return kind
    if _CREDIT.search(text) or _CAST.match(text) or _TL_NOTE.match(text):
        return "sign"
    positioned = bool(_POSITIONED.search(raw))
    scale = [float(v) for v in _SCALE.findall(raw)]
    typeset = bool(_TYPESET.search(raw)) or bool(scale and (positioned or any(not 70 <= v <= 130 for v in scale)))
    if typeset and (positioned or ev.style != main):
        return "sign"
    if positioned and not _in_subtitle_band(raw, res):
        return "sign"
    return None


def clean(events, styles=True):
    """(lines, dropped): lines as (start_ms, end_ms, text) sorted by start,
    dropped as Counter(reason -> events)."""
    wide, main = _dialogue_like_styles(events) if styles else (set(), None)
    res = getattr(events, "res", Events.res)
    kept, dropped = [], Counter()
    for ev in events:
        why = line_drop_reason(ev, styles, wide, main, res)
        if why:
            dropped[why] += 1
            continue
        kept.append((ev.start_ms, ev.end_ms, kept_text(ev, styles)))
    kept.sort(key=lambda l: (l[0], l[1]))
    out = []
    for l in kept:
        # Stacked copies (layers, outlines, a line repeated across a split):
        # same text overlapping or touching the previous copy.
        j = next((j for j in range(len(out) - 1, max(-1, len(out) - 5), -1) if out[j][2] == l[2]), None)
        if j is not None and l[0] <= out[j][1] + 50:
            dropped["duplicate"] += 1
            if l[1] > out[j][1]:
                out[j] = (out[j][0], l[1], out[j][2])
            continue
        out.append(l)
    return out, dropped


def drop_samples(ass_text, per_reason=3):
    """{reason: [(start_ms, style, text)]}: a few events per reason clean()
    drops, spread over the track, for checking the rules by eye
    (tools/index_try.py). Stacked duplicates are only counted by clean()."""
    events = parse_ass(ass_text)
    wide, main = _dialogue_like_styles(events)
    by = {}
    for ev in events:
        why = line_drop_reason(ev, True, wide, main, events.res)
        if why and why != "empty":
            by.setdefault(why, []).append((ev.start_ms, ev.style, plain_text(ev.raw).replace("\n", " / ")))
    out = {}
    for why, evs in by.items():
        evs.sort()
        step = max(1, len(evs) // per_reason)
        out[why] = evs[::step][:per_reason]
    return out


# ---------- language from the text ----------

# A dozen-odd short, frequent words per language; scored on the whole track,
# so a few hundred lines decide it clearly. Scripts with their own alphabet
# are decided by the alphabet.
_STOP = {
    "eng": "the you i to and it is that what of me this in no be not we have are your don't i'm it's on",
    "spa": "que de no la el es y en lo un por qué me una te los se con para está mi",
    "fre": "je de est pas le la tu vous que et les un une ce il qui ne en c'est ça",
    "ger": "ich du nicht die der und das ist zu ein es sie was mir wir mich auf sich den",
    "ita": "che non di è il la un per mi ti sono ho cosa questo ma lo una io ci",
    "por": "que não de o a é eu um você e do da se para uma me isso está com",
    "dut": "ik je het de een niet is dat van wat en we zijn hij dit maar er heb",
    "swe": "jag du det är inte att och en som på har vi med för vad den till",
    "dan": "jeg du det er ikke at og en har til på vi med som hvad den for",
    "nor": "jeg du det er ikke å og en har til på vi med som hva den for",
    "fin": "on en ja se ei minä sinä että mitä olen tämä hän me oli no kun",
    "pol": "nie to się że jest w na co i ja z mi jak tak ty mnie do",
    "cze": "to je se že ne na v a jsem co jak by mi já ty tak",
    "hun": "a az nem hogy ez és egy is van mi meg csak de már te",
    "tur": "bir ve bu ne de da ben sen için mi değil çok o ama var",
    "rum": "nu că și de e în eu ce un o pe mai să ai la",
    "ind": "aku kau ini itu tidak yang dan apa kamu di ada saya akan dengan",
    "tgl": "ang ng sa na mga ko mo ka ako siya hindi ito ba lang at kung kayo tayo ikaw naman",
    "may": "aku awak ini itu tak tidak yang dan apa kau di ada saya akan dengan",
    "vie": "không tôi là anh có một cô của và này em được đi cái đó chúng",
    "hrv": "je da se ne i to u sam što si na a ti ja mi li",
    "bul": "и не да се на е за той ти ще това аз ли от как",
    "rus": "и не что я ты это в он на как мне с так все она мы",
    "ukr": "і не що я ти це в він на як мені з так та вона ми",
}
_STOP = {k: set(v.split()) for k, v in _STOP.items()}
_WORD = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)?")


def _script_lang(letters):
    n = len(letters)
    count = lambda lo, hi: sum(1 for ch in letters if lo <= ch <= hi)
    kana = count("\u3040", "\u30ff")
    han = count("\u4e00", "\u9fff")
    for code, share in (("jpn", kana / n if kana else 0),
                        ("kor", count("\uac00", "\ud7af") / n),
                        ("chi", han / n if not kana else 0),
                        ("ara", count("\u0600", "\u06ff") / n),
                        ("heb", count("\u0590", "\u05ff") / n),
                        ("tha", count("\u0e00", "\u0e7f") / n),
                        ("gre", count("\u0370", "\u03ff") / n),
                        ("hin", count("\u0900", "\u097f") / n)):
        if share > (0.05 if code == "jpn" else 0.3):
            return code
    if kana + han > 0.3 * n:
        return "jpn"
    return None


_FAMILIES = [{"dan", "nor", "swe"}, {"spa", "por"}, {"rus", "ukr"}, {"cze", "slo"}]


def detect_language(texts, hint=None):
    """ISO 639-2 (B) code of a track's text, or 'und' when it can't tell
    (too little text, or no clear winner). hint: the track's tag, which
    settles a near-tie between close languages (Danish/Norwegian)."""
    joined = " ".join(texts)
    letters = [ch for ch in joined if ch.isalpha()]
    if len(letters) < 40:
        return "und"
    lang = _script_lang(letters)
    if lang:
        return lang
    words = [w.lower() for w in _WORD.findall(joined)]
    if not words:
        return "und"
    scores = {k: sum(1 for w in words if w in v) / len(words) for k, v in _STOP.items()}
    (top, a), (second, b) = sorted(scores.items(), key=lambda kv: -kv[1])[:2]
    if a < 0.08:
        return "und"
    if a < b * 1.15:
        family = next((f for f in _FAMILIES if top in f and second in f), None)
        if not family:
            return "und"
        hint = lang_norm(hint)
        return hint if hint in family else top
    return top


def tag_contradicted(texts, tag):
    """True when the text plainly isn't the tagged language: a language with
    a word list that barely shows up in a track long enough to tell (a
    Filipino track tagged English)."""
    words = [w.lower() for w in _WORD.findall(" ".join(texts))]
    stop = _STOP.get(lang_norm(tag))
    if not stop or len(words) < 200:
        return False
    return sum(1 for w in words if w in stop) / len(words) < TAG_TRUST


# ---------- one track ----------

_HI_TITLE = re.compile(r"\b(?:sdh|cc|hi|hoh|hearing|closed caption)", re.I)
_FORCED_TITLE = re.compile(r"forced|foreign", re.I)
# Commentary tracks ("Commentary with the director"): never dialogue. Plex
# has no commentary flag for subtitles, so the title decides (commentary,
# Kommentar, commentaire, commento).
_COMMENTARY_TITLE = re.compile(r"comment|kommentar", re.I)
# Audio description (a narrator over the film, for blind viewers): never
# anyone's voices. By title; the Clip screen also reads the file's
# visual-impaired flag (web/api_play.py's audio_roles).
_DESCRIBED_TITLE = re.compile(r"descri(?:bed|ptive|ption)|audiodeskription|audiodescri", re.I)
_DUB_TITLE = re.compile(r"dub|\bcc\b|closed caption|sdh", re.I)
_TRANSLATION_TITLE = re.compile(r"full|subtitle|\bsubs?\b|honorific|translat|japanese|\bjpn\b|\bja\b", re.I)
_CUE = re.compile(r"\[[^\]]+\]|\([^)]*\)|^[A-Z][A-Z .'-]{1,20}:", re.M)

_LANG_ALIASES = {"fra": "fre", "deu": "ger", "zho": "chi", "nld": "dut", "ces": "cze", "ell": "gre",
                 "ron": "rum", "isl": "ice", "msa": "may", "slk": "slo", "eus": "baq", "nob": "nor",
                 "en": "eng", "ja": "jpn", "es": "spa", "fr": "fre", "de": "ger",
                 "fil": "tgl", "tl": "tgl", "vi": "vie", "hr": "hrv", "bg": "bul", "ms": "may",
                 "scr": "hrv",
                 # ISO 639-1 for the rest of the word lists and scripts above
                 # (an .idx names its languages so).
                 "it": "ita", "pt": "por", "nl": "dut", "sv": "swe", "da": "dan", "no": "nor", "nb": "nor",
                 "fi": "fin", "pl": "pol", "cs": "cze", "hu": "hun", "tr": "tur", "ro": "rum", "id": "ind",
                 "ru": "rus", "uk": "ukr", "ko": "kor", "zh": "chi", "ar": "ara", "he": "heb", "th": "tha",
                 "el": "gre", "hi": "hin", "sk": "slo", "is": "ice", "eu": "baq"}


def lang_norm(code):
    c = (code or "").strip().lower()
    return _LANG_ALIASES.get(c, c)


@dataclass
class Track:
    id: str
    tag_lang: str = ""
    title: str = ""
    codec: str = ""
    forced: bool = False
    selected: bool = False
    external: bool = False
    events: int = 0
    lines: list = field(default_factory=list)       # (start_ms, end_ms, text)
    density: float = 0.0                             # kept lines per minute of runtime (assign_roles)
    dropped: Counter = field(default_factory=Counter)
    lang: str = "und"                                # from the text; the tag if the text can't tell
    lang_from: str = "text"                          # "text" or "tag"
    cue_share: float = 0.0
    role: str = ""                                   # full | partial | empty (choose() sets it)
    script: str = ""                                 # original | translation | dub (indexed tracks)
    name: str = ""                                   # the script's own name ("Netflix dub"), when known
    audio: int = None                                # the audio track (0:a:N) a dub script goes with
    label_audio: int = None                          # the label's audio track (dub: goes with; translation: voices of)
    voices: str = ""                                 # whose voices the text was written for (choose; "" unknown or a dub's)
    same_as: str = ""                                # a near-duplicate of this indexed track (choose)
    labelled: bool = False                           # script and name set by hand (track_labels)
    label: str = ""                                  # the label set by hand, any kind (commentary, signs too)
    matched: bool = False                            # script (and audio) from listening (listen.py), not a hand label
    audio_also: list = field(default_factory=list)   # a matched dub's script: the same dub on these audio tracks too
    out_of_sync: bool = False                        # a sidecar copy of an inside track, timed for another release
    note: str = ""                                   # why it was or wasn't picked

    @property
    def hi(self):
        return bool(_HI_TITLE.search(self.title)) or self.cue_share > 0.08

    def summary(self):
        return {"id": self.id, "tag_lang": self.tag_lang, "title": self.title, "codec": self.codec,
                "forced": self.forced, "external": self.external, "events": self.events,
                "kept": len(self.lines), "dropped": dict(self.dropped), "lang": self.lang,
                "lang_from": self.lang_from, "role": self.role, "script": self.script,
                "name": self.name, "audio": self.audio,
                "hi": self.hi, "note": self.note}


def analyse_track(meta, ass_text):
    """One track's clean lines and language. meta: id, lang (tag), title,
    codec, forced, selected, external (as clipper.subtitle_tracks gives)."""
    events = parse_ass(ass_text)
    lines, dropped = clean(events)
    t = Track(id=str(meta.get("id")), tag_lang=lang_norm(meta.get("lang")),
              title=meta.get("title") or "", codec=(meta.get("codec") or "").lower(),
              forced=bool(meta.get("forced")), selected=bool(meta.get("selected")),
              external=bool(meta.get("external")), events=len(events), lines=lines, dropped=dropped)
    texts = [l[2] for l in lines] or [plain_text(e.raw) for e in events]
    lang = detect_language(texts, t.tag_lang)
    if lang == "und" and t.tag_lang not in ("", "und") and not tag_contradicted(texts, t.tag_lang):
        t.lang, t.lang_from = t.tag_lang, "tag"
    else:
        t.lang = lang
    if lines:
        t.cue_share = sum(1 for l in lines if _CUE.search(l[2])) / len(lines)
    return t


def display_lines(ass_text, styles=True):
    """Lines for Dialogue mode as [{s, e, t}] in seconds. styles=False keeps
    signs and songs (a track picked by hand that the rules would empty)."""
    lines, _ = clean(parse_ass(ass_text), styles=styles)
    names = speaker_names(lines)
    return [{"s": round(a / 1000, 3), "e": round(b / 1000, 3), "t": speakerless(t, names)} for a, b, t in lines]


# ---------- choosing ----------

# Speaker labels at a line's start ("ANNA: Close the door", "MARK: It's
# open"): kept in the stored raw track, left out of what's indexed and listed.
# Only names that label several lines of the track (speaker_names), so a
# one-off "NOTE:" or "WARNING:" on screen stays.
_SPEAKER = re.compile(r"(?m)^([A-Z][A-Z.'-]{1,15}(?: [A-Z][A-Z.'-]{1,15})?):\s+(?=\S)")
SPEAKER_REPEATS = 3


def speaker_names(lines):
    """Labels that start at least SPEAKER_REPEATS lines of a track
    (lines: (start, end, text) tuples or plain strings)."""
    c = Counter(m.group(1) for l in lines for m in _SPEAKER.finditer(l if isinstance(l, str) else l[2]))
    return {n for n, k in c.items() if k >= SPEAKER_REPEATS}


def speakerless(text, names=None):
    """text without leading speaker labels; with names, only those labels."""
    if names is None:
        return _SPEAKER.sub("", text)
    return _SPEAKER.sub(lambda m: "" if m.group(1) in names else m.group(0), text)


# Filmmaking talk, the commentary tell (English): the share of lines with
# one of these words. A film's own dialogue almost never has them.
_FILM_TALK = re.compile(r"\b(?:scenes?|shots?|shooting|filming|filmed|films?|movies?|cameras?|actors?|actress(?:es)?|"
                        r"directors?|directing|script|screenplay|cgi|crew|casting|editing|editor|footage|stunts?|"
                        r"prosthetics?|costumes?|miniatures?|storyboards?|takes|reshoots?|lens|dolly)\b", re.I)


def film_talk(t):
    return sum(1 for l in t.lines if _FILM_TALK.search(l[2])) / len(t.lines) if t.lines else 0.0


def timing_match(a, b, window_ms=COMM_WINDOW_MS):
    """How often a's line starts meet one of b's (within window_ms), as a
    multiple of chance (b's lines spread evenly). Called with b the sparser
    track (the lean one), so chance stays low and a real match can score
    high. Two scripts of the same speech meet often (well over 2); a
    commentary and the film's track about as often as chance (~1)."""
    import bisect
    sb = sorted(l[0] for l in b.lines)
    if len(sb) < 2 or not a.lines:
        return 0.0
    hits = 0
    for l in a.lines:
        i = bisect.bisect_left(sb, l[0] - window_ms)
        hits += i < len(sb) and sb[i] <= l[0] + window_ms
    span = sb[-1] - sb[0]
    chance = min(1.0, len(sb) / span * 2 * window_ms) if span > 0 else 1.0
    return hits / len(a.lines) / chance


def pick_reference(eng, talk, roles=None):
    """The track find_commentary compares against: the film's own dialogue,
    as best the tracks can tell. A track marked dialogue on /admin first;
    tracks marked commentary never. Then, within each step, a track timed
    with another full track (a film and its SDH: proof it's speech, so a
    quiet in-character commentary can't take the film's place), then the
    lowest filmmaking talk (ties: fewer lines):
    1. a full track under COMM_TALK;
    2. else a partial one under COMM_TALK (a quiet film's own track can fall
       under assign_roles' share-of-the-longest bar next to a long commentary);
    3. else the full track with the least talk (a film that talks about
       films: 3.1% against its commentary's 14.5%)."""
    roles = roles or {}
    marked = [t for t in eng if roles.get(t.id) == "dialogue"]
    if marked:
        return min(marked, key=lambda t: len(t.lines))
    eng = [t for t in eng if roles.get(t.id) != "commentary"]
    full = [t for t in eng if t.role == "full"]
    paired = {id(t) for t in full if any(o is not t and timing_match(o, t) > COMM_ALIGN for o in full)}
    key = lambda t: (id(t) not in paired, talk[id(t)], len(t.lines))
    for pool in ([t for t in eng if t.role == "full" and talk[id(t)] < COMM_TALK],
                 [t for t in eng if t.role == "partial" and talk[id(t)] < COMM_TALK],
                 [t for t in eng if t.role == "full"]):
        if pool:
            return min(pool, key=key)
    return None


def find_commentary(tracks, roles=None):
    """Sets role "commentary" on commentary tracks and returns the reference
    track it compared against (None when there was none). By title
    (commentary, Kommentar), any language. By content, English tracks of
    MIN_LINES or more, not forced, against pick_reference(), when the track
    isn't the same script (similarity) and either:
    A. talks about filmmaking (scene, shot, camera, director: COMM_TALK of
       its lines and COMM_TALK_X times the reference's) and its line starts
       meet the reference's no more than COMM_ALIGN times chance (people
       talking over the film, not timed to its speech); or
    B. talks a little about it (COMM_TALK_LOW, still COMM_TALK_X times the
       reference) and its timing is plainly unrelated (COMM_ALIGN_LOW) with
       at least COMM_RATIO_LOW of the reference's lines: in-character
       commentaries say "scene" and "shot" rarely but talk the whole way
       through.
    Thresholds measured over 719 files: film and SDH pairs time at 3.4-9.9x
    chance (anime scripts split differently down to 2.0x), commentaries at
    0.5-2.6x; film tracks hold 0-1.6% filmmaking talk (a film that talks
    about films 3.8%; titles about show business 5-13% with no 3x gap),
    commentaries 2-24%.
    roles: marks from /admin; marked tracks are never flagged here (choose
    applies them) and steer the reference."""
    for t in tracks:
        if t.role in ("full", "partial") and _COMMENTARY_TITLE.search(t.title):
            t.role, t.note = "commentary", "commentary (title)"
    eng = [t for t in tracks if t.role in ("full", "partial") and t.lang == "eng" and len(t.lines) >= MIN_LINES
           and not t.forced and not _FORCED_TITLE.search(t.title)]
    if len(eng) < 2:
        return None
    roles = {str(k): v for k, v in (roles or {}).items()}
    talk = {id(t): film_talk(t) for t in eng}
    lean = pick_reference(eng, talk, roles)
    if lean is None:
        return None
    base = talk[id(lean)]
    for t in eng:
        if t is lean or t.id in roles:
            continue
        k, ratio = talk[id(t)], len(t.lines) / len(lean.lines)
        if k < COMM_TALK_X * base or ratio < COMM_RATIO:
            continue
        loud, low = k >= COMM_TALK, k >= COMM_TALK_LOW and ratio >= COMM_RATIO_LOW
        if not (loud or low):
            continue
        if similarity(lean, t) >= DUP_SIMILARITY:
            continue
        m = timing_match(t, lean)
        if (loud and m <= COMM_ALIGN) or (low and m <= COMM_ALIGN_LOW):
            t.role = "commentary"
            t.note = (f"commentary: timing unrelated to track {lean.id} ({m:.1f}x chance), "
                      f"filmmaking talk in {k:.1%} of lines")
    return lean


def _norm_line(text):
    t = _CUE.sub(" ", text).lower()
    return " ".join(re.findall(r"[^\W_]+", t))


def _shingles(t):
    words = " ".join(_norm_line(l[2]) for l in t.lines).split()
    return {" ".join(words[i:i + 3]) for i in range(len(words) - 2)}


def similarity(a, b):
    """Share of the smaller track's 3-word runs that the other has too.
    Runs across the whole track, so two transcripts of the same audio match
    however their lines are split, while two different translations share
    only common phrases."""
    sa, sb = _shingles(a), _shingles(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / min(len(sa), len(sb))


def _start_share(b, a_starts, shift=0, window_ms=SYNC_WINDOW_MS):
    """Share of b's line starts (moved by shift) with one of a_starts within window_ms."""
    import bisect
    hits = 0
    for l in b.lines:
        x = l[0] + shift
        i = bisect.bisect_left(a_starts, x - window_ms)
        hits += i < len(a_starts) and a_starts[i] <= x + window_ms
    return hits / len(b.lines)


def out_of_sync(side, inside):
    """A sidecar copy of a track inside the file whose timing doesn't
    follow it: the sparser track's line starts meet the other's no more
    often than they do with the timing moved (offset or drift; which one
    isn't told). Only a sidecar against an inside track: the file's own
    track is this release's timing, two sidecars or two inside tracks
    can't say which is right."""
    if not side.external or inside.external:
        return False
    if len(side.lines) < SYNC_LINES or len(inside.lines) < SYNC_LINES:
        return False
    a, b = (side, inside) if len(side.lines) >= len(inside.lines) else (inside, side)
    starts = sorted(l[0] for l in a.lines)
    share = _start_share(b, starts)
    chance = sum(_start_share(b, starts, d * p) for p in SYNC_PROBES_MS for d in (1, -1)) / (2 * len(SYNC_PROBES_MS))
    if chance >= SYNC_BLIND:
        return False
    return share < chance + (1 - chance) * SYNC_GAIN


_IMAGE_CODECS = {"pgs", "hdmv_pgs_subtitle", "vobsub", "dvd_subtitle", "dvdsub"}


def assign_roles(tracks, duration_s=None):
    best = max((len(t.lines) for t in tracks), default=0)
    for t in tracks:
        n = len(t.lines)
        span = (duration_s or 0) / 60
        if span <= 0 and t.lines:
            span = (t.lines[-1][1] - t.lines[0][0]) / 60000
        density = n / span if span > 0 else 0
        if n == 0 and t.events and t.codec not in _IMAGE_CODECS:
            # Events, none of them dialogue: signs or songs, which
            # burn in fine (typeset signs read as one letter a line). Not
            # image tracks: OCR that kept nothing is a misread, not signs.
            t.role = "partial"
            t.note = "no dialogue left after the rules: signs or songs only"
        elif n == 0:
            t.role = "empty"
            t.note = "empty subtitle track"
        elif n >= MIN_LINES and n >= MIN_SHARE * best and density >= MIN_DENSITY:
            t.role = "full"
        else:
            t.role = "partial"
            t.note = f"only {n} dialogue lines ({density:.1f}/min): signs, songs or forced"
        t.density = density
    # A film that barely talks: its only real track can fall under the
    # density bar (two measured 1.4/min and 1.3/min). In a language with no
    # full track, an unforced track counts as full at half the density, or at
    # 200 lines whatever the runtime. Forced tracks (only the
    # foreign-language parts: 9 lines in one film, 124 lines at 0.7/min in
    # another) stay partial.
    full_langs = {t.lang for t in tracks if t.role == "full"}
    for t in tracks:
        if (t.role == "partial" and t.lang not in full_langs and not t.forced
                and not _FORCED_TITLE.search(t.title) and len(t.lines) >= MIN_LINES
                and (t.density >= SPARSE_DENSITY or len(t.lines) >= SPARSE_LINES)):
            t.role = "full"
            t.note = f"{len(t.lines)} dialogue lines ({t.density:.1f}/min): little dialogue, counted as full"


def _script(t, audio, audio_list=(), dubbed=frozenset()):
    """dubbed: languages with an audio track titled as a dub: never the
    original language, whatever the track order (a file can put the dub
    first, and two English dubs can outnumber the Japanese)."""
    others = audio - {t.lang}
    if not audio or not others:
        return "original"
    counts = Counter(audio_list)
    if (t.lang not in dubbed and audio_list and audio_list[0] == t.lang
            and counts[t.lang] > max(counts[o] for o in others)):
        # First audio track and most of them (four English tracks beside a
        # Spanish and a French dub): the original language.
        return "original"
    if t.lang not in audio:
        return "translation"
    if _DUB_TITLE.search(t.title):
        return "dub"
    if _TRANSLATION_TITLE.search(t.title) or (t.tag_lang in others):
        return "translation"
    return "dub" if t.hi else "translation"


_DUBBED_AUDIO = re.compile(r"\bdub", re.I)
_NAME_NOISE = re.compile(r"\b(?:english|eng|en|audio|track|stereo|mono|surround|\d\.\d|\d+ch|flac|aac|ac-?3|e-?ac-?3|"
                         r"dts(?:-hd)?(?: ma)?|truehd|atmos|opus|lpcm|pcm|dd\+?)\b", re.I)
_NAME_WORDS_SKIP = set("english eng en dub dubbed dubtitles dubtitle sub subs subtitle subtitles full dialogue dialogues "
                       "sdh cc closed captions caption forced signs songs song and the of for original stereo mono surround "
                       "flac ac3 eac3 aac dts hd ma truehd atmos opus lpcm pcm audio track default us uk".split())


def dub_name(title):
    """A dub audio track's title as the script's name: "English (Netflix
    Dub)" -> "Netflix dub", "Bandai English dub (2001)" -> "Bandai dub
    (2001)". "" when the title doesn't name a dub."""
    t = title or ""
    if not _DUBBED_AUDIO.search(t):
        return ""
    t = _NAME_NOISE.sub(" ", t)
    t = re.sub(r"\bdub(?:bed)?\b", "dub", t, flags=re.I)
    t = re.sub(r"[()\[\]]", " ", t)
    t = re.sub(r"\s+", " ", t).strip(" -·:,")
    year = re.search(r"\b(19|20)\d\d\b", t)
    t = re.sub(r"\b(19|20)\d\d\b", "", t).strip()
    t = re.sub(r"\s+", " ", t)
    if t.lower() == "dub" or not t:
        return ""
    if not t.lower().endswith("dub"):
        t = re.sub(r"\s*\bdub\b\s*", " ", t, flags=re.I).strip() + " dub"
    return t[0].upper() + t[1:] + (f" ({year.group(0)})" if year else "")


def _words(title):
    return {w for w in re.findall(r"[a-z0-9]+", (title or "").lower()) if w not in _NAME_WORDS_SKIP and not w.isdigit()}


def name_scripts(index, want, audio_tracks):
    """Name each dub script and pair it with its audio track, from the
    audio titles. audio_tracks: [{"pos", "lang", "title"}] in file order.
    One dub script and one English audio track (bar commentary): they go
    together, named after the audio when its title names a dub. Two or
    more dubs: a script goes with the one audio track whose title shares a
    distinctive word with its own ("Manga Dub Signs" / "English (Manga
    Entertainment Dub)"); otherwise it stays unnamed and unpaired."""
    dubs = [a for a in audio_tracks or () if lang_norm(a.get("lang")) == want
            and not _COMMENTARY_TITLE.search(a.get("title") or "")]
    # A matched script (listen.py) is paired already: named after its
    # audio track's title when that names a dub, its audio claimed.
    by_pos = {a["pos"]: a for a in dubs}
    for t in index:
        if t.matched and t.script == "dub" and t.audio in by_pos and not t.name:
            t.name = dub_name(by_pos[t.audio].get("title"))
    scripts = [t for t in index if t.script == "dub" and not t.labelled and not t.matched]
    taken = {a for t in index if (t.labelled or t.matched) and t.audio is not None
             for a in [t.audio, *t.audio_also]}                                 # claimed by a label or a match
    dubs = [a for a in dubs if a["pos"] not in taken]
    if not scripts or not dubs:
        return
    if len(scripts) == 1 and len(dubs) == 1 and not taken:
        scripts[0].audio = dubs[0]["pos"]
        scripts[0].name = dub_name(dubs[0].get("title"))
        return
    for t in scripts:
        w = _words(t.title)
        hits = [a for a in dubs if w and w & _words(a.get("title"))]
        if len(hits) == 1 and hits[0]["pos"] not in taken:
            taken.add(hits[0]["pos"])
            t.audio = hits[0]["pos"]
            t.name = dub_name(hits[0].get("title"))


LABEL_SCRIPTS = ("translation", "dub", "commentary", "signs", "empty")


def voices_lang(audio_tracks=None, audio_list=()):
    """Whose voices a translation was written for: the first audio track's
    language that isn't titled as a dub, commentary or audio description
    (one file puts its titled dub first; another has Japanese first beside
    two Spanish tracks).
    audio_tracks: [{"lang", "title"}] in file order; audio_list (languages
    only) when there are no titles. None when no track qualifies."""
    rows = ([(lang_norm(a.get("lang")), a.get("title") or "") for a in audio_tracks] if audio_tracks
            else [(lang_norm(l), "") for l in audio_list or ()])
    dubbed = {l for l, ti in rows if _DUBBED_AUDIO.search(ti) and not _COMMENTARY_TITLE.search(ti)}
    for l, ti in rows:
        if l and l != "und" and l not in dubbed and not _COMMENTARY_TITLE.search(ti) and not _DESCRIBED_TITLE.search(ti):
            return l
    return None


def _voices(t, guess, audio, dubbed=frozenset()):
    """The voices language a full text track was written for, for the
    pill's left side ("JPN Voices → ENG text"); "" when it can't be told or
    the track is a dub's script (the page names its audio track, or a
    letter while unpaired). Never a guess: a translation whose likely
    voices are in its own language reads "ENG text"."""
    if t.role != "full" or t.script in ("dub", "commentary"):
        return ""
    if t.script == "original":
        # No tagged audio at all reads as "original" too: can't tell then.
        return t.lang if t.lang in audio else ""
    if t.script == "translation" and guess and guess == t.lang:
        # Read as a translation, yet the likely voices speak its language:
        # the film's own text only when every other language heard is
        # titled as a dub (an English film beside "French Dub"); else
        # can't tell (English untitled first beside Japanese: a dub, maybe).
        return t.lang if audio - {t.lang} and audio - {t.lang} <= set(dubbed) else ""
    if t.script == "translation" or (not t.script and t.lang not in audio):
        return guess if guess and guess != t.lang else ""
    if not t.script and t.lang == guess:
        return t.lang
    return ""


def choose(tracks, want="eng", audio_langs=(), duration_s=None, viewing_audio=None, prefer_id=None, roles=None,
           audio_tracks=None, labels=None):
    """Which tracks to index and which one Dialogue mode lists.

    tracks: analyse_track() results for one file. want: the wanted language.
    audio_langs: the file's audio track languages. viewing_audio: the audio
    language of this viewing (Dialogue mode prefers a script matching what
    was heard). prefer_id: the viewing's subtitle track, preferred for
    Dialogue mode when it qualifies; never changes what is indexed.
    roles: {track ID: "dialogue" | "commentary"} marked on /admin (a
    commentary report): they win over find_commentary.
    audio_tracks: [{"pos", "lang", "title"}]: dub scripts named and
    paired with their audio. labels: {track ID: {"script", "name", "audio"}}
    set by hand (track_labels): they win over everything here.

    Returns {"index": [Track], "dialogue": Track or None, "tracks": [Track]}.
    """
    want = lang_norm(want) or "eng"
    audio_list = [lang_norm(a) for a in audio_langs if lang_norm(a) not in ("", "und")]
    audio = set(audio_list)
    dubbed = {lang_norm(a.get("lang")) for a in audio_tracks or () if _DUBBED_AUDIO.search(a.get("title") or "")
              and not _COMMENTARY_TITLE.search(a.get("title") or "")}
    # Each audio track's own result from listening ("_audio": {pos: "pair" | "none" | "unreadable"}).
    unheard = {}
    for k, v in ((labels or {}).get("_audio") or {}).items():
        try:
            unheard[int(k)] = v
        except (TypeError, ValueError):
            pass
    labels = {str(k): v for k, v in (labels or {}).items() if (v or {}).get("script") in LABEL_SCRIPTS}
    # What listening found (listen.py): below a hand label, above the rules.
    # Only a track the rules already index as dialogue is touched; it isn't a
    # label (no role mark, the form doesn't show it).
    heard = {k: v for k, v in labels.items() if v.get("matched") and v["script"] in ("translation", "dub")}
    labels = {k: v for k, v in labels.items() if not v.get("matched")}
    # A dub's audio track a hand label has claimed: no match pairs another script with it.
    hand_audio = {v.get("audio") for v in labels.values() if v["script"] == "dub" and v.get("audio") is not None}
    assign_roles(tracks, duration_s)
    roles = {str(k): v for k, v in (roles or {}).items()}
    # A label set by hand is a role mark too: commentary is commentary, a
    # script is dialogue (indexed whatever its line count).
    for t in tracks:
        if t.id in labels:
            t.label = labels[t.id]["script"]
            t.label_audio = labels[t.id].get("audio")
    for tid, lb in labels.items():
        if lb["script"] == "commentary":
            roles[tid] = "commentary"
        elif lb["script"] in ("translation", "dub"):
            roles[tid] = "dialogue"
    find_commentary(tracks, roles)
    for t in tracks:
        mark = roles.get(t.id)
        if mark == "commentary" and t.role in ("full", "partial"):
            t.role, t.note = "commentary", "commentary (marked on /admin)"
        elif mark == "dialogue" and t.role == "commentary":
            t.role = "full"
    if any(t.role == "commentary" for t in tracks):
        # Again without them: the share bar is measured against the longest
        # dialogue track, not a commentary.
        assign_roles([t for t in tracks if t.role != "commentary"], duration_s)
    for t in tracks:
        if roles.get(t.id) == "dialogue" and t.role != "commentary" and t.lines:
            t.role, t.note = "full", "dialogue (labelled)" if t.id in labels else "dialogue (marked on /admin)"
        if labels.get(t.id, {}).get("script") == "signs" and t.role in ("full", "commentary"):
            t.role, t.note = "partial", "signs (labelled)"
        if labels.get(t.id, {}).get("script") == "empty":
            t.role, t.note = "empty", "no text (labelled)"
    full = [t for t in tracks if t.role == "full" and t.lang == want]
    for t in tracks:
        if t.role == "full" and t.lang != want:
            t.note = f"{t.lang} text"
    # Group near-duplicates; one representative each.
    groups = []
    for t in full:
        g = next((g for g in groups if any(similarity(t, o) >= DUP_SIMILARITY for o in g)), None)
        (g.append(t) if g else groups.append([t]))
    index = []
    for g in groups:
        # Inside the file first: a sidecar of the same words may be timed
        # for another release.
        g.sort(key=lambda t: (t.external, t.hi, not t.selected, -len(t.lines)))
        rep = g[0]
        rep.script = _script(rep, audio, audio_list, dubbed)
        rep.note = "indexed"
        index.append(rep)
        for o in g[1:]:
            o.note = f"same script as track {rep.id}"
            o.same_as = rep.id
            if out_of_sync(o, rep):
                o.out_of_sync = True
                o.note += ", out of sync with it"
    if len(index) > 1 and want in audio and not any(t.script == "dub" for t in index):
        # Two scripts beside a dub in this language and neither says dub: the
        # one not titled as the translation is the dub's script (of "Full
        # Subtitles Signs [Group]" and "Signs [Group]", the latter was
        # checked to match the dub).
        untitled = [t for t in index if not _TRANSLATION_TITLE.search(t.title)]
        if len(untitled) == 1:
            untitled[0].script = "dub"
    for t in index:
        lb = labels.get(t.id)
        if lb and lb["script"] in ("translation", "dub"):
            t.script, t.name, t.labelled = lb["script"], (lb.get("name") or "").strip()[:40], True
            t.audio = lb.get("audio") if lb["script"] == "dub" else None
        elif (t.id in heard and t.script not in ("commentary", "original")
              and not (heard[t.id]["script"] == "dub" and heard[t.id].get("audio") in hand_audio)):
            # Never over the film's own text (another rip may have been heard).
            m = heard[t.id]
            t.script, t.matched = m["script"], True
            t.audio = m.get("audio") if m["script"] == "dub" else None
            t.audio_also = [int(a) for a in m.get("also") or () if a is not None] if m["script"] == "dub" else []
            t.name = ""
    # A voices track that can't be listened to (ffmpeg can't decode it: some
    # TrueHD), beside one of the same language that listening paired with the
    # file's only script in that language: the same words (otherwise the
    # film's main audio says "No dialogue for ENG Voices 1"). With two scripts
    # it could be either's: left alone.
    if len(index) == 1 and index[0].script == "dub" and index[0].matched and index[0].audio is not None:
        t = index[0]
        for a in audio_tracks or ():
            p = a.get("pos")
            if (unheard.get(p) == "unreadable" and p != t.audio and p not in (t.audio_also or [])
                    and lang_norm(a.get("lang")) == t.lang and not _COMMENTARY_TITLE.search(a.get("title") or "")
                    and not _DESCRIBED_TITLE.search(a.get("title") or "")):
                t.audio_also = sorted([*(t.audio_also or []), p])
    name_scripts(index, want, audio_tracks)
    # Whose voices each text is for (the pill's left side). A translation
    # labelled for one audio track (the Label track form's "For voices")
    # takes that track's language.
    guess = voices_lang(audio_tracks, audio_list)
    pos_lang = {a.get("pos"): lang_norm(a.get("lang")) for a in audio_tracks or ()}
    for t in tracks:
        t.voices = _voices(t, guess, audio, dubbed)
        lb = labels.get(t.id)
        if t.role == "full" and lb and lb["script"] == "translation" and lb.get("audio") is not None:
            v = pos_lang.get(lb["audio"]) or ""
            t.voices = v if v not in ("", "und") and v != t.lang else ""
        elif t.role == "full" and t.matched and t.script == "translation" and t.voices in ("", t.lang):
            # Listening found it isn't any of its language's voices tracks'
            # words, so it was written for the other voices: the one other
            # voices language in the file, when there is just one (with an
            # untitled English dub first, the guess above takes English for
            # the original, and the translation would read "ENG text" instead
            # of "JPN Voices").
            others = {lang_norm(a.get("lang")) for a in audio_tracks or ()
                      if not _COMMENTARY_TITLE.search(a.get("title") or "")
                      and not _DESCRIBED_TITLE.search(a.get("title") or "")} - {"", "und", t.lang}
            t.voices = others.pop() if len(others) == 1 else ""
    by_id = {t.id: t for t in tracks}
    for t in tracks:
        if t.same_as and t.same_as in by_id:
            t.voices = by_id[t.same_as].voices
    index.sort(key=lambda t: (t.script == "dub", -len(t.lines)))
    # Commentary in the wanted language: indexed too, last, script
    # "commentary" (search leaves it out unless asked; never Dialogue mode's pick).
    kept = []
    for t in sorted((t for t in tracks if t.role == "commentary" and t.lang == want and len(t.lines) >= MIN_LINES),
                    key=lambda t: (t.hi, -len(t.lines))):
        same = next((k for k in kept if similarity(t, k) >= DUP_SIMILARITY), None)
        if same:                               # "Commentary" and "Commentary SDH": one
            t.note = f"same commentary as track {same.id}"
            continue
        t.script = "commentary"
        kept.append(t)
        index.append(t)
    dialogue = None
    talk = [t for t in index if t.script != "commentary"]
    if talk:
        pref = next((t for t in full if t.id == str(prefer_id)), None) if prefer_id is not None else None
        if pref and pref.external and pref.same_as:
            # Watched with a sidecar that copies a track inside the file: the
            # same words, timed for this release. Never another sidecar.
            rep = next((t for t in index if t.id == pref.same_as), None)
            if rep and not rep.external:
                pref = rep
        if pref:
            dialogue = pref
        else:
            heard = lang_norm(viewing_audio)
            if heard and heard == want:
                dialogue = next((t for t in talk if t.script in ("dub", "original")), talk[0])
            else:
                dialogue = next((t for t in talk if t.script != "dub"), talk[0])
    return {"index": index, "dialogue": dialogue, "tracks": tracks}
