"""The show and movie title list, and title search."""
import threading
import time
import clipper as c
import search as SR
import libaccess as LA
import vocab as VOC
from web import common as CM
from web import plex as PX


# ---------- search: titles and dialogue ----------
# One search box on the home screen (docs/spec/search.md). Titles come from
# a cached list of the library's shows and movies (_title_search; Plex's own
# search only as a fallback); dialogue from the index (search.py), with the
# spoiler rules applied before anything leaves (web/dialogue.py): lines past
# where this account stopped are left out (counted in "hidden"), or sent
# masked (no text) with override=1, or shown with override=2.

SEARCH_PAGE = 30               # results (items or show outlines) per page
SEARCH_MAX_CHARS = 200         # a longer query is searched by its first 200 characters
TITLE_TRIES = 4                # title pill candidates tried (longest first) before giving up


_TITLE_KEEP = ("ratingKey", "title", "originalTitle", "year", "childCount", "leafCount")
_titles_lock = threading.Lock()     # one Plex fetch at a time (a cold start, or a refresh)
_titles_busy = [False]              # a background refresh is running
_title_vocab = [None, set()]        # [the list it came from, every word in its titles]


def _fetch_titles():
    """Every show and movie in the movie and show libraries, trimmed to
    what a title row needs, with the section ID set (for library access)
    and the normalized title and original title (for matching)."""
    out = []
    for d in PX._plex_json("/library/sections").get("MediaContainer", {}).get("Directory") or []:
        kind = {"movie": 1, "show": 2}.get(d.get("type"))
        if not kind:
            continue
        for m in PX._plex_json(f"/library/sections/{d['key']}/all?type={kind}").get("MediaContainer", {}).get("Metadata") or []:
            if not (m.get("title") and m.get("ratingKey")):
                continue
            e = {k: m[k] for k in _TITLE_KEEP if k in m}
            e.update(ratingKey=str(m["ratingKey"]), type="show" if kind == 2 else "movie",
                     librarySectionID=str(d["key"]),
                     _norm=list(dict.fromkeys(SR.title_norm(x) for x in (m["title"], m.get("originalTitle")) if x)))
            out.append(e)
    return out


def _refresh_titles():
    with _titles_lock:
        try:
            t0 = time.perf_counter()
            out = _fetch_titles()
            PX._lib_titles[:] = [time.time(), out]
            CM.log.info("title cache: %d shows and movies in %d ms", len(out), CM._ms(t0))
        except Exception as e:      # keep serving the old list; the next search tries again
            CM.log.warning("title cache: refresh failed: %s", e)
        finally:
            _titles_busy[0] = False


def _refresh_titles_soon():
    if not _titles_busy[0]:
        _titles_busy[0] = True
        threading.Thread(target=_refresh_titles, name="title-cache", daemon=True).start()


def _title_cache():
    """The show and movie list (_fetch_titles), refreshed every 10 minutes
    in the background: a search never waits on Plex for it except the very
    first one after a start, if the warm-up hasn't finished (Plex's own
    title search costs ~0.6 s a query; this is a few ms). New
    titles show up within 10 minutes. Raises ClipError when there's no list
    and Plex can't be reached."""
    t, cached = PX._lib_titles
    if cached is not None:
        if time.time() - t >= 600:
            _refresh_titles_soon()
        return cached
    with _titles_lock:
        if PX._lib_titles[1] is None:
            PX._lib_titles[:] = [time.time(), _fetch_titles()]
    return PX._lib_titles[1]


def _library_titles():
    """Every show and movie title, for spotting a title typed along with
    dialogue: (rating key, kind, title, section ID)."""
    return [(e["ratingKey"], e["type"], e["title"], e["librarySectionID"]) for e in _title_cache()]


def _title_rank(e, qn, words, close=None):
    """How well a cached title matches the typed words: 0 the whole title,
    1 its first whole words ("harbor" in "Harbor Lights"), 2 its start
    ("harbor" in "Harbormaster Down"), 3 every typed word starts a word of it
    (any order), 4 the same within a typo or two (close: for each typed
    word, the title words within its typos); None: no match."""
    best = None
    qg, gcap = qn.replace(" ", ""), SR.glue_cap(words) if close is not None else 0
    for n in e["_norm"]:
        tw = n.split()
        if n == qn:
            r = 0
        elif n.startswith(qn + " "):
            r = 1
        elif n.startswith(qn):
            r = 2
        elif n.replace(" ", "") == qn.replace(" ", "") or (len(qn) >= 6 and n.replace(" ", "").startswith(qn.replace(" ", ""))):
            r = 2                               # a space missed or added: "keeper ofthe"
        elif all(any(x.startswith(w) for x in tw) for w in words):
            r = 3
        elif close and all(any(x in cl for x in tw) for cl in close):
            r = 4
        elif close is not None and gcap and (SR.osa(qg, n.replace(" ", ""), gcap) <= gcap
                                             or (len(n) > len(qn) and SR.osa(qg, n.replace(" ", "")[:len(qg)], gcap) <= gcap)):
            r = 5                               # spaces wrong and a typo or two ("keepar ofthe")
        else:
            continue
        best = r if best is None else min(best, r)
    return best


def _title_hits(entries, qn, words, acct, close=None):
    hits = []
    for e in entries:
        r = _title_rank(e, qn, words, close)
        if r is not None and (acct is None or LA.ok(acct, e)):
            hits.append((r, len(e["_norm"][0]), e["title"].casefold(), e))
    return hits


def _title_search(q, limit=10, acct=None):
    """Shows and movies whose title matches q, from the title cache, no
    Plex call: {"show": [...], "movie": [...]}, best first (closest match,
    then shortest title). Punctuation-blind, a leading "the" ignored, the
    last word may be partly typed; typo matches only when nothing matches
    as typed. Falls back to Plex's own search when the list can't be had."""
    try:
        entries = _title_cache()
    except c.ClipError:
        found = PX._search(q, limit, acct)
        return {"show": found["show"], "movie": found["movie"]}
    qn = SR.title_norm(q)
    words = qn.split()
    found = {"show": [], "movie": []}
    if not words:
        return found
    hits = _title_hits(entries, qn, words, acct)
    if not hits and len(words) <= 4:
        # Typos (short queries only: a long one is a line of dialogue, not a
        # title; and never for a word the library's dialogue knows): first the title words each typed word could be (one pass
        # over the distinct words, not every title); any word with none
        # ends it, which is where most lines of dialogue stop.
        if _title_vocab[0] is not entries:
            _title_vocab[:] = [entries, {x for e in entries for n in e["_norm"] for x in n.split()}]
        vocab = _title_vocab[1]
        close = [{x for x in vocab if SR._close(w, x, prefix=True, known=VOC.VOCAB.known)} for w in words]
        # Every word has a near title word: the word-by-word typo pass; else
        # (a space wrong too: "keepar ofthe") the space-blind one alone.
        hits = _title_hits(entries, qn, words, acct, close if all(close) else [])
    for *_, e in sorted(hits, key=lambda h: h[:3]):
        if len(found[e["type"]]) < limit:
            found[e["type"]].append(e)
    return found
