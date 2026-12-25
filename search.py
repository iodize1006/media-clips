"""search.py - dialogue search over the index (no Plex, no spoiler rules).

    hits = find(con, "keeper's log", lang="eng", kinds={"episode"}, show_key="500")
    items = group(hits, order="rank")

Plain typing, no syntax (docs/spec/search.md):
  tier 0  the typed words as a phrase ("keeper's log"), in one line or
          running over 2-3 neighbouring lines ("Yes." / "Yes." / "Yes.")
  tier 1  a close phrase, when tier 0 finds nothing: the same words in the
          same order with a word or two one letter off ("the boat is
          leaving" finds "the boat is leaking"); needs near(), vocab.py's
          word list
  tier 2  every word, any order
  tier 3  when nothing else matched: lines with most of the words (3+)
Whole words (matching inside words would make "laying" find "playing"):
the index splits lines into words, and every typed word must be a whole
word, except the last, which may be the start of one while typing
(`lightho` finds "lighthouse"). Punctuation-blind: lines are searched in a
cleaned copy (plain(): no apostrophes, other punctuation a space, no
accents) and the query is cleaned the same way, so "dont" finds "don't"
and "wait what" finds "Wait... what?". Quotes force an exact phrase (no
prefix, no close matches).

Order inside a tier and between results: score() (whole words over a word
still being typed, lines that are mostly the query over long lines that
only contain it), then bm25. Spoiler rules are applied by the caller
(web/dialogue.py), which knows the account.

Also here: typo correction's hook (fix_words, with vocab.py's word list) and
spotting a show or movie title typed along with a line (title_candidates).
"""
import functools
import math
import re
import time
import unicodedata
from collections import OrderedDict

MAX_LINES = 3000       # hits read per tier: enough for a common word library-wide
RANK_CAP = 20000       # a tier matching more lines than this (library-wide) is read unranked
MAX_ITEMS = 300        # items kept after grouping (best first)
MOST_LINES = 20000     # lines read for "most of the words" (unranked)
RUN_GAP_MS = 2000      # neighbouring lines closer than this can carry one phrase
RUN_MAX_WORDS = 12     # phrases looked for over a line break up to this many words
RUN3_MAX_WORDS = 5     # ... and over three lines up to this many
RUN_BUDGET_S = 0.3     # cuts not tried once this much time has gone (the log shows "runs")
RUN_PIECE_CAP = 20000  # a piece in more lines (in scope) than this doesn't narrow anything down
RUN_SKIP_AT = 50       # the phrase already in this many single lines: no look over line breaks
RUN_PAIRS_CAP = 20000  # a cut with more candidate pairs than this is skipped
RUN_SCAN_MAX = 30000   # a show, movie or title pill with up to this many lines: read them all instead

_CURLY = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "′": "'"})
_PUNCT = re.compile(r"[^\w\s]|_")


def straight(text):
    """Curly quotes made straight (stored that way, so "don't" finds "don’t")."""
    return (text or "").translate(_CURLY)


def norm(text):
    """Straight quotes, one space (the display text's own form)."""
    return " ".join((text or "").translate(_CURLY).split())


def plain(text):
    """A line as search sees it (lines.plain, and the query): lower case,
    accents dropped, apostrophes dropped ("don't" -> "dont"), every other
    punctuation mark a space ("part-time" -> "part time"), one space
    between words."""
    t = straight(text).replace("'", "").replace("`", "")
    return deaccent(" ".join(_PUNCT.sub(" ", t).lower().split()))


def deaccent(t):
    """Accents dropped (most lines are plain ASCII: returned as is)."""
    if t.isascii():
        return t
    t = unicodedata.normalize("NFKD", t)
    return "".join(ch for ch in t if not unicodedata.combining(ch))


def fold(text):
    """plain() (kept as a name for comparisons made here in Python)."""
    return plain(text)


def parse(q):
    """{"phrase": whole query (cleaned), "quoted": [phrases in quotes],
    "words": [words outside quotes, any length], "prefix": the last word,
    which may still be being typed (None after a closing quote), "marks":
    [what the page highlights: the phrase and words of 3+ letters]}. All
    cleaned with plain(); the page's highlighting is punctuation-blind too,
    so "dont" marks "don't"."""
    q = straight(q)
    quoted = [plain(p) for p in re.findall(r'"([^"]+)"', q)]
    quoted = [p for p in quoted if p]
    rest = re.sub(r'"[^"]*"?', " ", q)
    words = []
    for w in plain(rest).split():
        if w not in words:
            words.append(w)
    phrase = plain(q)
    toks = phrase.split()
    prefix = toks[-1] if toks and not q.rstrip().endswith('"') else None
    long_words = [w for w in words if len(w) >= 3] or [w for w in words if len(w) >= 2]
    if quoted:
        marks = quoted + long_words
    elif len(toks) > 1:
        marks = [phrase] + long_words
    else:
        marks = [phrase] if phrase else []
    return {"phrase": phrase, "quoted": quoted, "words": words, "prefix": prefix, "marks": marks}


def _term(w, prefix=False):
    """One word or phrase for MATCH; prefix: its last word may be the start of a word."""
    return _lit(w) + (" *" if prefix else "")


def _lit(s):
    return '"' + s.replace('"', '""') + '"'


def _scope_sql(lang, kinds, show_key, season, rating_key, commentary=False, keys=None):
    """keys: [(kind, rating key)] a title pill searches inside (shows by
    show key, movies by their own key)."""
    where, args = ["m.language = ?"], [lang]
    if not commentary:
        where.append("(m.script IS NULL OR m.script != 'commentary')")
    if kinds and set(kinds) != {"movie", "episode"}:
        where.append(f"m.kind IN ({','.join('?' * len(kinds))})")
        args += sorted(kinds)
    if show_key is not None:
        where.append("m.show_key = ?")
        args.append(str(show_key))
    if season is not None:
        where.append("m.season_index = ?")
        args.append(int(season))
    if rating_key is not None:
        where.append("m.rating_key = ?")
        args.append(str(rating_key))
    if keys:
        shows = [str(k) for kind, k in keys if kind == "show"]
        movies = [str(k) for kind, k in keys if kind != "show"]
        ors = []
        if shows:
            ors.append(f"m.show_key IN ({','.join('?' * len(shows))})")
            args += shows
        if movies:
            ors.append(f"(m.kind = 'movie' AND m.rating_key IN ({','.join('?' * len(movies))}))")
            args += movies
        where.append("(" + " OR ".join(ors) + ")")
    return " AND ".join(where), args


_KEYS = ("id", "media_id", "rating_key", "kind", "show_key", "season", "episode", "title", "script",
         "script_name", "start_ms", "end_ms", "text", "plain", "rank")
_COLS = ("l.id, l.media_id, m.rating_key, m.kind, m.show_key, m.season_index, m.episode_index,"
         " m.title, m.script, m.script_name, l.start_ms, l.end_ms, l.text, l.plain")


def _many(con, match, cap):
    """True when the match is in more than cap lines (any scope): a quick
    count of the index's own list, capped, so it costs little either way."""
    try:
        return con.execute("SELECT count(*) FROM (SELECT rowid FROM lines_fts WHERE lines_fts MATCH ? LIMIT ?)",
                           (match, cap + 1)).fetchone()[0] > cap
    except Exception:
        return False


def _run(con, match, where, args, limit=MAX_LINES, ranked=True, cap=None):
    """ranked=False: no bm25 ordering (it scores every match before the
    LIMIT, slow for very common words); rank 0 for all. cap: read unranked
    when the match is in more lines than this (on a 12.7M-line index "th"
    took 5.8 s and "the" 2.8 s ranked, since bm25 scores every match before
    the LIMIT; a word that common has no meaningful best line anyway)."""
    if ranked and cap and _many(con, match, cap):
        ranked = False
    if ranked:
        sql = (f"SELECT {_COLS}, bm25(lines_fts) AS r"
               " FROM lines_fts JOIN lines l ON l.id = lines_fts.rowid JOIN media m ON m.id = l.media_id"
               f" WHERE lines_fts MATCH ? AND {where} ORDER BY r LIMIT ?")
    else:
        sql = (f"SELECT {_COLS}, 0.0 AS r"
               " FROM lines_fts JOIN lines l ON l.id = lines_fts.rowid JOIN media m ON m.id = l.media_id"
               f" WHERE lines_fts MATCH ? AND {where} LIMIT ?")
    try:
        rows = con.execute(sql, [match, *args, limit]).fetchall()
    except Exception:
        return []
    return [dict(zip(_KEYS, r)) for r in rows]


def exists(con, text, lang="eng", kinds=("movie", "episode"), show_key=None, season=None, rating_key=None,
           commentary=False, keys=None, prefix=False):
    """True when the cleaned text is in some line in scope, as whole words
    (a word or a phrase); prefix: its last word may be the start of one."""
    t = plain(text)
    if not t:
        return False
    where, args = _scope_sql(lang, kinds, show_key, season, rating_key, commentary, keys)
    try:
        return con.execute("SELECT 1 FROM lines_fts JOIN lines l ON l.id = lines_fts.rowid"
                           f" JOIN media m ON m.id = l.media_id WHERE lines_fts MATCH ? AND {where} LIMIT 1",
                           [_term(t, prefix), *args]).fetchone() is not None
    except Exception:
        return False


def find(con, q, lang="eng", kinds=("movie", "episode"), show_key=None, season=None, rating_key=None,
         commentary=False, keys=None, stats=None, near=None):
    """Matching lines, best first, each with "tier" (0 phrase, 1 close
    phrase, 2 every word, 3 most words), "rank" (bm25, lower is better) and
    "score" (score()). Lines of a phrase over neighbouring lines carry
    "run": (start_ms, end_ms) of the whole run; close phrases carry
    "close": [the line's words that differ from the typed ones].
    Commentary tracks (script "commentary") only with
    commentary=True. near(word) -> [library words a letter off] enables
    close phrases. stats: a dict that gets "runs_ms" and "close_ms"."""
    p = parse(q)
    where, args = _scope_sql(lang, kinds, show_key, season, rating_key, commentary, keys)
    narrow = show_key is not None or rating_key is not None or bool(keys)
    cap = None if narrow else RANK_CAP     # one show or item: ranking only scores the lines in it, cheap
    seen, out = {}, []

    def add(rows, tier):
        for r in rows:
            had = seen.get(r["id"])
            if had is None:
                seen[r["id"]] = r
                r["tier"] = tier
                out.append(r)
            elif r.get("run") and not had.get("run"):
                had["run"] = r["run"]       # also part of a phrase over lines: keep the run whole
                had["tier"] = min(had["tier"], tier)

    words = p["words"]
    last = p["prefix"]
    # Library-wide, a last word of one or two letters is a whole word, not
    # the start of any word (a second word "m" or "my" would read every word
    # starting m / my across the library, 0.75-1.6 s each, while the word is
    # still being typed). Inside one show or item it stays a prefix (cheap
    # there). Quotes never take one.
    pfx = narrow or not last or len(last) >= 3
    if p["quoted"]:
        add(_run(con, " AND ".join([_lit(x) for x in p["quoted"]]
                                   + [_term(w, w == last and pfx) for w in words]), where, args, cap=cap), 0)
        if len(p["quoted"]) == 1 and not words:
            if len(out) < RUN_SKIP_AT:
                _add_runs(con, p["quoted"][0], where, args, add, stats, narrow, prefix=False)
    elif p["phrase"]:
        multi = len(p["phrase"].split()) > 1
        add(_run(con, _term(p["phrase"], pfx), where, args, cap=cap), 0)
        # Over line breaks: not library-wide with a one-letter last word
        # (a four-word phrase ending in "i" spent 5.1 s there, "i" matching
        # nearly every line); the phrase within one line is still found.
        if multi and len(out) < RUN_SKIP_AT and (narrow or len(last or "") != 1):
            _add_runs(con, p["phrase"], where, args, add, stats, narrow, prefix=pfx)
        if multi and not out and near:
            t0 = time.perf_counter()
            add(_close_phrase(con, p["phrase"], where, args, near), 1)
            if stats is not None:
                stats["close_ms"] = stats.get("close_ms", 0) + round((time.perf_counter() - t0) * 1000)
        if multi and not out:
            _drop_one(con, p["phrase"], where, args, add, stats, narrow)
        if multi and len(out) < MAX_LINES:   # a full page of phrase hits: enough
            add(_run(con, " AND ".join(_term(w, w == last and pfx) for w in words), where, args, cap=cap), 2)
        long_words = [w for w in words if len(w) >= 3]
        if not out and len(long_words) >= 3:
            need = max(2, math.ceil(len(long_words) / 2))
            # A line with `need` of the words has one of the (n - need + 1)
            # rarest: only those are looked up, unranked (common words make
            # this take seconds).
            def freq(w):
                try:
                    return con.execute("SELECT count(*) FROM (SELECT rowid FROM lines_fts WHERE lines_fts MATCH ?"
                                       " LIMIT 100000)", (_term(w, w == last),)).fetchone()[0]
                except Exception:
                    return 0
            rare = sorted(long_words, key=freq)[:len(long_words) - need + 1]
            # Each word's lines on their own, rarest first: one OR query with
            # one limit would be filled by the commonest of them in index
            # order, so a film indexed late would never be looked at.
            rows, got = [], set()
            for w in rare:
                for r in _run(con, _term(w, w == last), where, args, limit=MOST_LINES, ranked=False):
                    if r["id"] not in got:
                        got.add(r["id"])
                        rows.append(r)
            for r in rows:
                toks = deaccent(r["plain"] or "").split()
                r["count"] = sum(1 for w in long_words
                                 if w in toks or (w == last and any(t.startswith(w) for t in toks)))
            rows = [r for r in rows if r["count"] >= need]
            rows.sort(key=lambda r: (-r["count"], len(r["plain"] or "")))
            add(rows[:MAX_LINES], 3)
    for r in out:
        r["score"] = score(r, p)
    out.sort(key=lambda r: (r["tier"], r["score"], r["rank"]))
    return out


# ---------- a word too many (a misremembered line) ----------

DROP_MIN_WORDS = 4     # typed words needed before one may be left out
DROP_BUDGET_S = 0.4    # looking over line breaks stops once this much time has gone


def _drop_one(con, phrase, where, args, add, stats=None, narrow=False):
    """The typed phrase with any one word left out, as a phrase ("should
    somebody move those boxes off the stairs" finds "Somebody move those
    boxes off the stairs!"). Only asked when nothing matched the phrase as
    typed or as a close phrase. Tier 1 (a close match), each hit's "close"
    the phrase that matched, for the page to mark. Whole lines first; over
    neighbouring lines only when no single line has it, within
    DROP_BUDGET_S."""
    toks = phrase.split()
    n = len(toks)
    if n < DROP_MIN_WORDS or n > RUN_MAX_WORDS:
        return
    cuts = []
    for k in range(n):
        rest = toks[:k] + toks[k + 1:]
        if sum(1 for w in rest if len(w) >= 3) >= 2:
            cuts.append((" ".join(rest), k != n - 1))     # the last typed word may be half-typed, when it's still last
    found = False
    for ph, prefix in cuts:
        rows = _run(con, _term(ph, prefix), where, args)
        for r in rows:
            r["close"], r["drop"] = [ph], True
        if rows:
            found = True
            add(rows, 1)
    if found:
        return
    t0 = time.perf_counter()

    def over(ph):
        def add_run(rows, _tier):
            for r in rows:
                r["close"], r["drop"] = [ph], True
            add(rows, 1)
        return add_run
    for ph, prefix in cuts:
        if time.perf_counter() - t0 > DROP_BUDGET_S:
            break
        _add_runs(con, ph, where, args, over(ph), stats, narrow, prefix=prefix)


# ---------- a close phrase (a misremembered line) ----------

CLOSE_ALTS = 8         # library words tried in place of each typed word


def _close_phrase(con, phrase, where, args, near):
    """Lines with the typed words in the same order, where a word or two
    (one per four words) is swapped for a library word a letter off:
    "the boat is leaving" finds "Look, the boat is leaking." The last
    typed word may also be the start of a word. Each line gets "close":
    the words that differ."""
    toks = phrase.split()
    n = len(toks)
    if n < 2 or n > RUN_MAX_WORDS:
        return []
    # 3-letter words too (near() takes only those the library doesn't use),
    # not the last word: it may be one still being typed.
    alts = []
    for k, w in enumerate(toks):
        ask = allowed(w) or (len(w) == 3 and k < n - 1)
        alts.append([a for a in (near(w) if ask else []) if a != w][:CLOSE_ALTS])
    if not any(alts):
        return []
    match = " AND ".join("(" + " OR ".join(_term(x, k == n - 1) for x in [toks[k], *alts[k]]) + ")"
                         for k in range(n))
    sets = [set(a) for a in alts]
    most = max(1, n // 4)
    out = []
    for r in _run(con, match, where, args):
        tt = deaccent(r["plain"] or "").split()
        best = None
        for s0 in range(len(tt) - n + 1):
            swaps = []
            for k in range(n):
                t = tt[s0 + k]
                if t == toks[k] or (k == n - 1 and t.startswith(toks[k])):
                    continue
                if t in sets[k]:
                    swaps.append(t)
                    continue
                swaps = None
                break
            if swaps and len(swaps) <= most and (best is None or len(swaps) < len(best)):
                best = swaps
        if best:
            r["close"] = best
            out.append(r)
    out.sort(key=lambda r: (len(r["close"]), r["rank"]))
    return out


# ---------- a phrase over neighbouring lines ----------

def _add_runs(con, phrase, where, args, add, stats=None, narrow=False, prefix=True):
    """prefix: the phrase's last word may be the start of a word (not for quotes)."""
    t0 = time.perf_counter()
    try:
        runs = _runs_scan(con, phrase, where, args, prefix) if narrow else None
        if runs is None:
            runs = _runs(con, phrase, where, args, prefix)
        for run in runs:
            for r in run:
                r["run"] = (run[0]["start_ms"], run[-1]["end_ms"])
            add(run, 0)
    finally:
        if stats is not None:
            stats["runs_ms"] = stats.get("runs_ms", 0) + round((time.perf_counter() - t0) * 1000)


def _runs_scan(con, phrase, where, args, prefix=True):
    """_runs() for a small scope (one show, one movie, a title pill): every
    line in scope read and checked in order, so a phrase of common words
    ("Yes." / "Yes." / "Yes.") is found, which the index lookup can't narrow
    down. None when the scope has more than RUN_SCAN_MAX lines."""
    target = fold(phrase)
    if len(target.split()) < 2:
        return []
    try:
        rows = con.execute(f"SELECT {_COLS} FROM lines l JOIN media m ON m.id = l.media_id WHERE {where}"
                           " ORDER BY l.media_id, l.start_ms, l.id LIMIT ?", [*args, RUN_SCAN_MAX + 1]).fetchall()
    except Exception:
        return None
    if len(rows) > RUN_SCAN_MAX:
        return None
    lines = [dict(zip(_KEYS, r + (0.0,))) for r in rows]
    texts = [deaccent(l["plain"] or "") for l in lines]
    found, out = set(), []
    pat = re.compile(r"(?<!\w)" + re.escape(target) + ("" if prefix else r"(?!\w)"))
    first = target.split()[0]
    for i in range(len(lines)):
        if first not in texts[i]:
            continue                    # the phrase has to start in this line
        for span in (2, 3):
            seg = lines[i:i + span]
            if len(seg) < span or seg[-1]["media_id"] != seg[0]["media_id"]:
                break
            if any(b["start_ms"] - a["end_ms"] > RUN_GAP_MS for a, b in zip(seg, seg[1:])):
                break
            text, bounds = "", []
            for k in range(span):
                if text:
                    text += " "
                bounds.append((len(text), len(text) + len(texts[i + k])))
                text += texts[i + k]
            for m in pat.finditer(text):
                # Starts in the first line and ends in the last: really over the breaks.
                if m.start() < bounds[0][1] and m.end() > bounds[-1][0]:
                    ids = tuple(l["id"] for l in seg)
                    if ids not in found:
                        found.add(ids)
                        out.append([dict(l) for l in seg])
                    break
    return out[:MAX_LINES]


def _runs(con, phrase, where, args, prefix=True):
    """Runs of 2-3 neighbouring lines of one track (gaps <= RUN_GAP_MS)
    that carry the phrase across a line break, as lists of hit dicts.

    One track's lines are written together in time order
    (IX.insert_lines), so neighbours are neighbouring ids. For each way to
    cut the phrase into a head and a tail (and, for short phrases, a head,
    a middle line and a tail), the ids of lines holding each piece are
    intersected (head at id, tail at id + 1); only those pairs are read and
    checked: the head ends its line, the tail starts the next."""
    target = fold(phrase)
    words = target.split()
    n = len(words)
    if n < 2 or n > RUN_MAX_WORDS:
        return []
    cache = {}

    # Where a piece must sit in its line: the head ends it, a middle is all
    # of it, the tail starts it (plain has no % or _, so LIKE is literal).
    PLACE = {"head": "(l.plain = ?2 OR l.plain LIKE '% ' || ?2)", "mid": "l.plain = ?2",
             "tail": "(l.plain LIKE ?2 || '%')" if prefix else "(l.plain = ?2 OR l.plain LIKE ?2 || ' %')"}

    def ids(i, j, role):
        """Ids of lines holding words[i:j] in that place; None when it
        can't narrow anything down (under 3 characters, or too common)."""
        key = (i, j, role)
        if key not in cache:
            piece = " ".join(words[i:j])
            got = None
            # Too common to narrow anything down? A count that stops at the
            # cap is cheap; the placed and scoped lookup below reads every match.
            common = len(piece) < 3 or (j - i == 1 and common_piece(piece))   # a phrase is rarely that common
            if not common:
                try:
                    rows = con.execute("SELECT l.id FROM lines_fts JOIN lines l ON l.id = lines_fts.rowid"
                                       " JOIN media m ON m.id = l.media_id"
                                       f" WHERE lines_fts MATCH ? AND {PLACE[role]} AND {where} LIMIT ?",
                                       (_term(piece, prefix and role == "tail"), piece, *args, RUN_PIECE_CAP + 1)).fetchall()
                    if len(rows) <= RUN_PIECE_CAP:
                        got = {r[0] for r in rows}
                except Exception:
                    got = set()
            cache[key] = got
        return cache[key]

    def common_piece(piece):
        try:
            n = con.execute("SELECT count(*) FROM (SELECT rowid FROM lines_fts WHERE lines_fts MATCH ? LIMIT ?)",
                            (_lit(piece), RUN_PIECE_CAP + 1)).fetchone()[0]
        except Exception:
            return False
        return n > RUN_PIECE_CAP

    def chains(sets):
        """Starting ids x with x + k in sets[k] for every narrowing set."""
        known = [(k, st) for k, st in enumerate(sets) if st is not None]
        if not known:
            return set()
        k0, s0 = min(known, key=lambda x: len(x[1]))
        return {x - k0 for x in s0 if all(x - k0 + k in st for k, st in known)}

    cuts = [(k,) for k in range(1, n)]
    if n <= RUN3_MAX_WORDS:
        cuts += [(i, j) for i in range(1, n - 1) for j in range(i + 1, n)]
    todo = []                       # (first id, cut)
    deadline = time.perf_counter() + RUN_BUDGET_S
    for cut in cuts:
        if time.perf_counter() > deadline:
            break                   # two-line cuts (the likelier ones) come first
        bounds = (0, *cut, n)
        last = len(bounds) - 2
        starts = chains([ids(bounds[x], bounds[x + 1], "head" if x == 0 else "tail" if x == last else "mid")
                         for x in range(len(bounds) - 1)])
        if len(starts) > RUN_PAIRS_CAP:
            continue                # every piece is everywhere: nothing to narrow it down
        todo += [(x, cut) for x in starts]
    if not todo:
        return []
    want = sorted({x + d for x, cut in todo for d in range(len(cut) + 1)})
    rows = {}
    for k in range(0, len(want), 30000):
        part = want[k:k + 30000]
        for r in con.execute(f"SELECT {_COLS} FROM lines l JOIN media m ON m.id = l.media_id"
                             f" WHERE l.id IN ({','.join('?' * len(part))}) AND {where}", [*part, *args]):
            rows[r[0]] = dict(zip(_KEYS, r + (0.0,)))
    found, out = set(), []
    for x, cut in todo:
        run = [rows.get(x + d) for d in range(len(cut) + 1)]
        if any(r is None for r in run) or len({r["media_id"] for r in run}) != 1:
            continue
        if any(b["start_ms"] < a["start_ms"] or b["start_ms"] - a["end_ms"] > RUN_GAP_MS for a, b in zip(run, run[1:])):
            continue
        bounds = (0, *cut, n)
        pieces = [" ".join(words[bounds[k]:bounds[k + 1]]) for k in range(len(run))]
        texts = [deaccent(r["plain"] or "") for r in run]
        tail_ok = texts[-1].startswith(pieces[-1]) if prefix else (texts[-1] == pieces[-1] or texts[-1].startswith(pieces[-1] + " "))
        ok = (texts[0] == pieces[0] or texts[0].endswith(" " + pieces[0])) and tail_ok \
            and all(t == p for t, p in zip(texts[1:-1], pieces[1:-1]))
        ids_ = tuple(r["id"] for r in run)
        if ok and ids_ not in found:
            found.add(ids_)
            out.append([dict(r) for r in run])
    out.sort(key=lambda run: (run[0]["media_id"], run[0]["start_ms"]))
    return out[:MAX_LINES]


# ---------- best lines first ----------

def score(hit, p):
    """Lower is better, inside a tier: (parts of words, how much of the line
    isn't the query). "log" in "the log" beats "logical"; a line that is
    mostly the query beats a long one that only contains it."""
    line = deaccent(hit["plain"]) if hit.get("plain") is not None else fold(hit.get("text"))
    if not line:
        return (1, 1.0)
    if p.get("quoted"):
        terms = p["quoted"] + p["words"]
    elif hit.get("tier") == 0 and len(p["phrase"].split()) > 1:
        terms = [p["phrase"]]
    else:
        terms = p["words"] or [p["phrase"]]
    terms = [fold(t) for t in terms if t]
    if hit.get("run"):
        return (0, 0.0)             # a phrase over lines: as good as a whole-line phrase
    if hit.get("close"):            # fewest swapped words first
        return (len(hit["close"]), round(max(0.0, 1 - len(p["phrase"]) / len(line)), 3))
    whole = 0
    for t in terms:
        if not re.search(r"(?<!\w)" + re.escape(t) + r"(?!\w)", line):
            whole += 1
    covered = sum(len(t) for t in terms if t in line)
    rest = max(0.0, 1 - covered / len(line))
    return (whole, round(rest, 3))


def group(hits, order="rank", limit=MAX_ITEMS, lines="best"):
    """Hits grouped per item (rating key). Lines: "best" (score order,
    so the first ones shown are the best match) or "time". Items: order
    "rank" (best line's tier and score, then bm25; library-wide) or
    "episode" (season and episode order, inside one show). Returns a list
    of {rating_key, kind, show_key, season, episode, title, tier, rank,
    best, scripts, hits}."""
    items = OrderedDict()
    for h in hits:
        it = items.get(h["rating_key"])
        if it is None:
            it = items[h["rating_key"]] = {
                "rating_key": h["rating_key"], "kind": h["kind"], "show_key": h["show_key"],
                "season": h["season"], "episode": h["episode"], "title": h["title"],
                "tier": h["tier"], "rank": h["rank"], "best": (h["tier"], h.get("score", (0, 0.0))),
                "scripts": set(), "variants": set(), "hits": []}
        it["tier"] = min(it["tier"], h["tier"])
        it["rank"] = min(it["rank"], h["rank"])
        it["best"] = min(it["best"], (h["tier"], h.get("score", (0, 0.0))))
        it["scripts"].add(h["script"])
        if h["script"] not in (None, "commentary"):
            it["variants"].add((h["script"], h.get("script_name")))   # two translations count as two
        it["hits"].append(h)
    out = list(items.values())
    for it in out:
        if lines == "time":
            it["hits"].sort(key=lambda h: (h["start_ms"], h["id"]))
        else:
            # A run stays together, in time order, at its place.
            it["hits"].sort(key=lambda h: (h["tier"], h.get("score", (0, 0.0)), h.get("run") or (h["start_ms"],),
                                           h["start_ms"], h["id"]))
    if order == "episode":
        out.sort(key=lambda it: (it["season"] is None, it["season"] or 0, it["episode"] or 0))
    else:
        out.sort(key=lambda it: (it["best"], it["rank"]))
    return out[:limit]


# ---------- typos ----------

def osa(a, b, cap=2):
    """Edit distance (a swap of two neighbours counts as one), or cap + 1
    as soon as it must be more than cap."""
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if abs(la - lb) > cap:
        return cap + 1
    prev2, prev = None, list(range(lb + 1))
    for i in range(1, la + 1):
        cur = [i] + [0] * lb
        lo = cur[0]
        for j in range(1, lb + 1):
            cost = a[i - 1] != b[j - 1]
            v = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                v = min(v, prev2[j - 2] + 1)
            cur[j] = v
            lo = min(lo, v)
        if lo > cap:
            return cap + 1
        prev2, prev = prev, cur
    return prev[lb]


def allowed(word):
    """Typos tolerated in a word: none under 4 letters, one up to 7, two from 8."""
    n = len(word)
    return 0 if n < 4 else 1 if n < 8 else 2


FIX_MAX = 3            # words corrected per query at most


def fix_words(q, has, suggest):
    """A query with its words that find nothing swapped for the closest
    library word. has(word) -> bool (in scope); suggest(word) -> word or
    None (vocab.py). Returns (new query, [(typed, used)]); the query is
    unchanged when nothing was swapped. Only words of 4+ letters, outside
    quotes."""
    if '"' in q:
        return q, []
    toks = plain(q).split()
    swaps, out = [], []
    for i, w in enumerate(toks):
        last = i == len(toks) - 1           # may still be being typed: the start of a word is enough
        if len(swaps) < FIX_MAX and allowed(w) and not w.isdigit() and not has(w, last):
            s = suggest(w)
            if s and s != w and has(s, False):
                swaps.append((w, s))
                out.append(s)
                continue
        out.append(w)
    return (" ".join(out), swaps) if swaps else (q, [])


# ---------- a show or movie title typed along with the dialogue ----------
# "northbound we missed the turn", "we missed the turn northbound", "mimi
# the kettle is cold" (for "Mimi's Long Winter"), "wren calloway who left
# the gate open" (for every Wren Calloway film): the title's words come off
# and the rest is searched inside that title (or every title that matches,
# as a group).

def title_norm(text):
    """Lower case, straight quotes, apostrophes dropped ("Mimi's" -> "mimis"),
    "&" read as "and" ("salt pepper and marjorie" finds "Salt, Pepper &
    Marjorie"; typed or in the title, both are the same word), other
    punctuation a space, a leading "the" dropped."""
    t = fold((text or "").replace("&", " and "))
    return t[4:] if t.startswith("the ") else t


# Everyday words a line of dialogue often starts with: a shortened title
# ("mimi") is only guessed from a word that isn't one of these, so "where
# were you" never becomes a search inside "Where the Lanterns Go". A
# whole title ("Over There Again", "Northbound") is matched whatever its words.
COMMON = set("""about after again all also always and any are around away back been before being better
both but call came can come could day did does done down each even ever every first from gave get give
going gone good got great had has have hear heard here him his how into just keep know last leave left
let life like little long look made make man many may maybe mean might more most much must need never
new nice night nothing now off old once one only other our out over people please put really right said
same say see seen she should show since some something still stop sure take tell than thank thanks that
the their them then there these they thing think this those though thought through time today told too
took two under until very wait want was way well went were what when where which while who why will
with without wont work world would yeah year yes yet you your""".split())

GROUP_MAX = 30          # more titles than this share the typed words: no pill
_TAIL = {"and", "the", "of", "a", "an", "in", "to", "&"}


def _close(typed, real, prefix=False, known=None):
    """typed word vs a title's word: equal, a prefix of it (prefix=True),
    or within allowed() typos (of its start, for a prefix). No typo guess
    for an everyday word or one the library's dialogue knows (known):
    "last" is a word, not a typo of the "Mast" in "Mast & Rudder"."""
    if typed == real or (prefix and real.startswith(typed)):
        return True
    cap = allowed(typed)
    if not cap or typed in COMMON or (known and known(typed)):
        return False
    if prefix and len(real) > len(typed):
        return min(osa(typed, real[:len(typed) + d], cap) for d in (-1, 0, 1) if len(typed) + d > 0) <= cap
    return osa(typed, real, cap) <= cap


_ROMAN = {"ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x", "part", "chapter", "episode", "vol", "volume"}


def _family(t, n, joined):
    """The same name with a subtitle or a sequel number after it ("marsh
    ferry mind the step" searches "The Marsh Ferry", and also "The Marsh
    Ferry: A Night on the River!" and "Marsh Ferry 2½"): the title's first n
    words are the typed ones, then a colon or dash in the title as written,
    or a word that's a number or a roman numeral. "Garden Shed" for "garden"
    and "Kettles" for "kettle" stay out."""
    tw = t[4]
    if len(tw) <= n or " ".join(tw[:n]) != joined:
        return False
    nxt = tw[n]
    if nxt[0].isdigit() or nxt in _ROMAN:
        return True
    head = re.split(r"\s*[:\u2013\u2014]\s*|\s+-\s+", t[2], maxsplit=1)[0]
    return title_norm(head) == joined


def _match(pre, titles, partial, known=None):
    """Titles matching the typed words pre (a list), best level only:
    exact whole title, exact start, whole with typos, start with typos.
    An exact whole title brings its family along (_family): one group."""
    full, start, ffull, fstart, gfull, gstart, sub, inner = [], [], [], [], [], [], [], []
    n = len(pre)
    # A run of words inside a title needs a distinctive one (5+ letters, not
    # an everyday word): "marisol", never "of the".
    marked = any(len(w) >= 5 and w not in COMMON for w in pre)
    joined = " ".join(pre)
    glued = "".join(pre)                        # spaces dropped: "ofthe" is "of the"
    # Spaces dropped and a typo or two on top ("keeprs ofthe distant
    # harbour"): one typo per ten letters, at most three, 8+ letters, and
    # not a run of everyday words.
    gcap = glue_cap(pre)
    for t in titles:
        tw = t[4]
        # Not the title's start ("end of marisol pass the salt" for "Silver
        # Comet Marisol: The End of Marisol"): its subtitle, the part after a
        # colon or dash, typed whole; or the typed words in a row anywhere
        # in it.
        if len(tw) > n and t[3] != joined and not t[3].startswith(joined + " "):
            parts = re.split(r"\s*[:\u2013\u2014]\s*|\s+-\s+", t[2])
            if len(parts) > 1 and any(title_norm(x) == joined for x in parts[1:]):
                sub.append(t)
            elif marked and any(tw[k:k + n] == pre for k in range(1, len(tw) - n + 1)):
                inner.append(t)
        if gcap and not (full or start or ffull or fstart):
            tg = t[3].replace(" ", "")
            if osa(glued, tg, gcap) <= gcap:
                gfull.append(t)
            elif partial and len(tg) > len(glued) and len(pre[-1]) >= 4 and \
                    min(osa(glued, tg[:k], gcap) for k in _word_ends(tw, len(glued))) <= gcap:
                gstart.append(t)       # cut at a word of the title near the typed length, the last typed word 4+ letters
        if t[3] == joined or t[3].replace(" ", "") == glued:
            full.append(t)
            continue
        if partial and t[3].startswith(joined) and (len(tw) == n or tw[n - 1].startswith(pre[-1])):
            start.append(t)
            continue
        if partial and len(glued) >= 6 and t[3].replace(" ", "").startswith(glued):
            start.append(t)
            continue
        if len(tw) == n and all(_close(a, b, known=known) for a, b in zip(pre, tw)):
            ffull.append(t)
            continue
        if partial and len(tw) >= n and all(_close(a, b, known=known) for a, b in zip(pre[:-1], tw)) \
                and _close(pre[-1], tw[n - 1], prefix=True, known=known):
            fstart.append(t)
    if full:
        return full + [t for t in titles if t not in full and _family(t, n, joined)]
    if start:
        # Whole words typed: titles that hold them further in ride along
        # ("marisol": the films that start with it and the series that doesn't).
        whole = all(tw[n - 1] == pre[-1] for tw in (t[4] for t in start) if len(tw) >= n)
        return start + ([t for t in sub + inner if t not in start] if whole else [])
    for level in (ffull, fstart, gfull, gstart, sub + inner):
        if level:
            return level
    return []


def _word_ends(tw, n):
    """Lengths of the title's glued text at its word ends within 2 letters of n (else n itself)."""
    ends, k = [], 0
    for w in tw:
        k += len(w)
        if abs(k - n) <= 2:
            ends.append(k)
    return ends or [n]


def glue_cap(words):
    """Typos tolerated across typed words with their spaces dropped: one per
    ten letters (at most three), from 8 letters, never for everyday words only."""
    glued = "".join(words)
    if len(glued) < 8 or all(w in COMMON or len(w) < 4 for w in words):
        return 0
    return min(3, max(1, len(glued) // 10))


def _label(ts, typed):
    """A group's name: the words its titles share (as the first one writes
    them), trailing "and", "the"... dropped; else what was typed."""
    words = [re.findall(r"\S+", t[2]) for t in ts]
    if not all(w and w[0].lower() == "the" for w in words):        # "The Marsh Ferry" beside "Marsh Ferry 2½"
        words = [w[1:] if w and w[0].lower() == "the" else w for w in words]
    common = []
    for col in zip(*words):
        k = {title_norm(w) for w in col}
        if len(k) != 1:
            break
        common.append(col[0])
    while common and (title_norm(common[-1]) in _TAIL or not title_norm(common[-1])):
        common.pop()
    name = " ".join(common).rstrip(":-–—,")
    return name if title_norm(name) else typed


@functools.lru_cache(maxsize=50000)
def _title_words(title):
    n = title_norm(title)
    return n, tuple(n.split())


def _prepared(titles):
    """titles with each title's normal form and words. Cached per title
    (_title_words), not per list: with one list kept module-wide, two
    searches at once could get each other's list (a user a title from a
    library not shared with them), and as each search passes a new list it
    would be rebuilt every time anyway."""
    rows = []
    for t in titles:
        n, words = _title_words(t[2])
        if n:
            rows.append((t[0], t[1], t[2], n, list(words)))
    return rows


def title_candidates(q, titles, known=None):
    """titles: [(key, kind, title, ...)]. Every way the query could start
    with a title (or its first words, 4+ letters, e.g. "mimi") or end with
    a whole one, longest first: [{"keys": [(key, kind, title)], "label",
    "rest", "where": "start" | "end", "typed"}]. Several titles matching
    one piece are one candidate (a group). The rest must still have a word
    of 3+ characters to search for. The caller keeps the first whose rest
    has hits inside. known(word): True for a word the library's dialogue
    uses a lot, never taken for a typo of a title."""
    raw = straight(q).split()
    if len(raw) < 2:
        return []
    rows = _prepared(titles)
    out = []

    def ok(rest):
        return any(len(plain(w)) >= 3 for w in rest)

    def cand(piece, partial):
        pre = title_norm(" ".join(piece)).split()
        if not pre:
            return None
        if partial and (len("".join(pre)) < 4 or pre[0] in COMMON):
            partial = False                     # too short, or an everyday word: whole titles only
        if len(pre) == 1 and (pre[0] in COMMON or len(pre[0]) <= 3):
            return None                         # "show me...", "it was you": the first word is speech, not a one-word title
        ts = _match(pre, rows, partial, known)
        if not ts or len(ts) > GROUP_MAX:
            return None
        typed = " ".join(piece)
        keys = [(t[0], t[1], t[2]) for t in ts]
        joined = " ".join(pre)
        return {"keys": keys, "label": keys[0][2] if len(keys) == 1 else _label(ts, typed), "typed": typed,
                # A whole title typed exactly (its family, _family, rides along).
                "exact": any(t[3] == joined or t[3].replace(" ", "") == joined.replace(" ", "") for t in ts)}

    for k in range(min(len(raw) - 1, 8), 0, -1):
        if ok(raw[k:]):
            c = cand(raw[:k], True)
            if c:
                out.append(dict(c, rest=" ".join(raw[k:]), where="start"))
    for k in range(min(len(raw) - 1, 8), 0, -1):
        if ok(raw[:-k]):
            c = cand(raw[-k:], False)
            if c:
                out.append(dict(c, rest=" ".join(raw[:-k]), where="end"))
    return out
