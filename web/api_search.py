"""Routes: the one search box, title status."""
import threading
import time
from fastapi import Depends, Query
import clipper as c
import index_db as IX
import search as SR
import spoilers as SP
import libaccess as LA
import seen as SN
import watchstate as WS
from fastapi import APIRouter
from web import common as CM
from web import access as AC
from web import plex as PX
from web import titles as TT
from web import library as LB
from web import readopen as RO
from web import dialogue as DL


router = APIRouter()


# Library-wide dialogue search starts at this many characters: two letters
# across a whole library are too vague to find anything, and every search
# typed passes through them. Titles still match from two (some titles are
# that short); inside one show or episode, two still search. The page
# (search.js SHORT_DLG) mirrors it.
DIALOGUE_MIN_CHARS = 3

# The newest search each page has sent: sid is a random id per page load,
# seq counts up per search typed. A search with an older seq than its
# page's newest stops at the next step (the page has dropped it anyway), so
# steps nobody waits for don't slow the one they do.
_newest = {}
_newest_lock = threading.Lock()
NEWEST_CAP = 2000


def _mark_newest(acct, sid, seq):
    """Records this search; returns gone() for it (always False without a sid)."""
    if not sid or not seq:
        return lambda: False
    k = (acct, sid)
    with _newest_lock:
        if len(_newest) > NEWEST_CAP:
            _newest.clear()
        if _newest.get(k, 0) < seq:
            _newest[k] = seq
    return lambda: _newest.get(k, 0) > seq


@router.get("/api/search")
def search_all(q: str = Query(min_length=1), titles: bool = True, dialogue: bool = True,
               movies: bool = True, shows: bool = True, show: int | None = None, season: int | None = None,
               offset: int = Query(0, ge=0), hide: str | None = None, counts_as_watched: str | None = None,
               override: int = Query(0, ge=0, le=2), reveal: str = "", lang: str = "eng",
               commentary: bool = False, notitle: bool = False, keep: str | None = Query(None, max_length=200),
               sid: str | None = Query(None, max_length=40), seq: int = Query(0, ge=0),
               acct: str = Depends(AC.account)):
    """Titles and dialogue for the one search box (docs/spec/search.md).
    show (+ season): search inside one show (titles = its episode titles).
    hide: spoilers.Prefs ("thumbs,titles,dialogue"); counts_as_watched: its
    rule (finished / stop / furthest). override: 0 lines past
    where the account stopped are left out and counted, 1 sent masked (reveal: rating
    keys shown anyway), 2 shown. offset pages the dialogue results.
    commentary: include commentary tracks (gear setting, off by default).
    notitle: don't look for a show or movie title in the query (the
    title pill's X). keep: the last pill's title words while only the end
    of the query changes (_title_pill). sid + seq: the page and its search
    count (_mark_newest): a search overtaken by a newer one from the same
    page answers {"stale": true} at its next step. Timing per stage goes in
    "timing" and the log."""
    t_all = time.perf_counter()
    gone = _mark_newest(acct, sid, seq)
    timing = {}
    prefs = SP.Prefs.from_query(hide, counts_as_watched)
    reveal_set = {x for x in reveal.split(",") if x}
    want = RO._page_lang(lang)
    # A pasted line past SEARCH_MAX_CHARS is searched by its start, not
    # refused: the page would show a 422 as "String should have at most 200
    # characters".
    q = q.strip()[:TT.SEARCH_MAX_CHARS].strip()
    out = {"q": q, "server": CM.SERVER_NAME, "titles": None, "dialogue": None, "scope": None}
    if show:
        meta = (PX._md_list(f"/library/metadata/{show}") or [{}])[0]
        if meta.get("type") != "show":
            raise c.ClipError("not a show", status=404)
        LA.require(acct, meta)
        seasons = [int(x.get("index") or 0) for x in LB._seasons(show)]
        out["scope"] = {"show": {"rating_key": str(show), "title": meta.get("title"),
                                 "seasons": sorted((x for x in seasons if x > 0)) + ([0] if 0 in seasons else [])},
                        "season": season}
    t0 = time.perf_counter()
    if titles and offset == 0:
        if show:
            qn = q.casefold()
            rows = []
            for m in PX._show_leaves(show):
                if season is not None and LB._plex_index(m.get("parentIndex")) != season:
                    continue
                if qn not in (m.get("title") or "").casefold():
                    continue
                w = LB._watch(acct, m)
                if "titles" in prefs.hide and override < 2 and SP.episode_hidden(w, prefs.rule, LB._reached(acct, m, prefs)):
                    continue            # an unwatched episode's title never matches while hiding
                rows.append(LB._lib_row(m, acct, prefs if override < 2 else SP.Prefs(rule=prefs.rule, hide=frozenset())))
            out["titles"] = {"rows": rows, "jump": None}
        else:
            found = TT._title_search(q, acct=acct)
            rows = ([LB._lib_row(m, acct, prefs) for m in found["show"]] if shows else []) + \
                   ([LB._lib_row(m, acct, prefs) for m in found["movie"]] if movies else [])
            jump = None
            if shows:
                try:
                    jump = LB._episode_jump(q, acct, prefs) or LB._season_jump(q, acct)
                except c.ClipError:
                    jump = None
            if jump:
                rows = [r for r in rows if r["rating_key"] != jump["rating_key"]]
            out["titles"] = {"rows": rows, "jump": jump}
    if titles and offset == 0:
        timing["titles"] = CM._ms(t0)
    if dialogue and not show and len(q) < DIALOGUE_MIN_CHARS:
        dialogue = False                # library-wide: too vague to be worth a search (the page says so)
    if dialogue:
        kinds = {"episode"} if show else ({"movie"} if movies else set()) | ({"episode"} if shows else set())
        if kinds:
            base = {"lang": want, "kinds": kinds, "show_key": show, "season": season, "commentary": commentary}
            con = IX.open_index()
            try:
                items, used, swaps = DL._find(con, q, base, timing)
                # A title typed with the line lights its pill and searches the
                # rest inside it. Not when the whole query, as typed, is a
                # phrase (or a close phrase) somewhere: then it's a line, not a
                # title + line.
                pill = None
                # (A match with a typed word left out doesn't count: the
                # word left out may be the title.)
                whole = bool(items and items[0]["tier"] <= 1 and not swaps
                             and not any(h.get("drop") for h in items[0]["hits"][:1]))
                if not show and not notitle and not whole:
                    pill = DL._title_pill(con, q, kinds, acct, base, timing, keep=keep)
                elif not show and not notitle and len(items) <= 2:
                    # The whole query is a phrase in a line or two ("harlow
                    # lamp needs oil": one SDH line "[Harlow] Lamp needs
                    # oil", the show being named after the character), but it
                    # starts with a title typed exactly: the line inside that
                    # title wins when it's found in more items there.
                    pill = DL._title_pill(con, q, kinds, acct, base, timing, exact_only=True)
                    if pill and not (pill[1] and pill[1][0]["tier"] <= 1 and len(pill[1]) > len(items)):
                        pill = None
                if pill:
                    pill, items, used, swaps = pill
            finally:
                con.close()
            library_wide = not show and not (pill and pill["kind"] == "show")
            parsed = SR.parse(used)
            try:
                if gone():
                    raise DL.Abandoned()
                d = DL._dialogue_results(acct, items, parsed["marks"], prefs, override, reveal_set, offset,
                                      library_wide, timing, gone=gone)
            except DL.Abandoned:
                CM.log.info("search dropped after %d ms (a newer one from the same page)", CM._ms(t_all))
                return {"stale": True}
            # The word maybe still being typed: highlighted as a word start
            # (library-wide only from 3 letters, as search.find matches it).
            pf = parsed["prefix"]
            d["prefix"] = pf if pf and (not library_wide or len(pf) >= 3 or show) else None
            d["title"] = pill
            d["corrected"] = [{"from": a, "to": b} for a, b in swaps]
            try:
                d["coverage"] = DL._coverage(want, show)
            except c.ClipError:
                d["coverage"] = None
            out["dialogue"] = d
    timing["total"] = CM._ms(t_all)
    out["timing"] = timing
    me = acct == str(c.OWNER_PLEX_ID)
    CM.log.info("search %d ms (%s) %s", timing["total"],
             ", ".join(f"{k} {v}" for k, v in timing.items() if k != "total"),
             f"q={q!r}" if me else f"q=<{len(q)} chars>")
    return AC.granted(acct, out)


def _item_status(acct, m, marks, con, lang):
    """A movie or episode row's status: watched (Plex / Tautulli), a Seen
    mark, and whether its dialogue was read: "full", "none" (read, no
    text) or "unread" (a read that failed too)."""
    w = LB._watch_base(acct, m).watched
    keys = {str(m["ratingKey"])}
    if m.get("type") == "episode" and m.get("grandparentRatingKey") and LB._part_file(m):
        # Two episodes in one file: the index keeps one rating key for it.
        f = LB._part_file(m)
        keys |= {str(x["ratingKey"]) for x in PX._show_leaves(str(m["grandparentRatingKey"])) if LB._part_file(x) == f}
    states = {r[0] for r in con.execute(f"SELECT state FROM files WHERE language = ? AND rating_key IN "
                                        f"({','.join('?' * len(keys))})", (lang, *keys))} - {"error"}
    return {"kind": m.get("type"), "watched": w, "seen": bool(not w and marks.how(m)),
            "dialogue": "full" if "indexed" in states else "none" if states else "unread"}


def _show_status(acct, m, marks, con, lang):
    """A show row's status: episodes watched (Plex or Tautulli, or a Seen
    mark), of all; episodes whose dialogue was read with text, of those
    with a file. By file, so two episodes in one file both count."""
    k = str(m["ratingKey"])
    leaves = PX._show_leaves(k)
    mine = acct == str(c.OWNER_PLEX_ID)
    if mine:
        plays = {str(x["ratingKey"]) for x in leaves if SP.from_plex(x).watched}
    else:
        tw = LB._tautulli_watched(acct, k, "grandparent_rating_key")
        plays = {rk for rk, v in tw.items() if rk != "seasons" and v[0]}
    on_server = sum(1 for x in leaves if str(x["ratingKey"]) in plays)
    seen = sum(1 for x in leaves if str(x["ratingKey"]) in plays or marks.how(x))
    if not mine and WS.enabled():
        # Watch-state sync: their own Plex count (marked watched by hand,
        # plays from before Tautulli), per show; Tautulli only adds.
        pm = WS.meta(acct, k)
        n = int((pm or {}).get("viewedLeafCount") or 0)
        on_server, seen = max(on_server, n), max(seen, n)
    files = {}
    for x in leaves:
        f = LB._part_file(x)
        if f:
            files.setdefault(f, set()).add(str(x["ratingKey"]))
    keys = [rk for ks in files.values() for rk in ks]
    indexed, read = set(), set()
    for i in range(0, len(keys), 500):
        part = keys[i:i + 500]
        for rk, state in con.execute(f"SELECT rating_key, state FROM files WHERE language = ? AND rating_key IN "
                                     f"({','.join('?' * len(part))})", (lang, *part)):
            if state != "error":            # a read that failed isn't one with no text
                read.add(rk)
            if state == "indexed":
                indexed.add(rk)
    total = len(leaves)
    return {"kind": "show", "episodes": total, "watched_n": min(seen, total), "watched": total > 0 and on_server >= total,
            "server_n": min(on_server, total),
            "dialogue_n": sum(len(ks) for ks in files.values() if ks & indexed),
            "dialogue_of": sum(len(ks) for ks in files.values()),
            "read_n": sum(len(ks) for ks in files.values() if ks & read)}


@router.get("/api/search/title-status")
def title_status(keys: str = Query(pattern=r"^\d{1,12}(,\d{1,12}){0,29}$"), lang: str = Query("eng", max_length=8),
                 acct: str = Depends(AC.account)):
    """Search title rows' status, asked for once the rows are on screen so it
    doesn't slow the title search: per show or movie (or an episode in a
    show search), how much is watched as this account and whether its
    dialogue can be searched."""
    ks = list(dict.fromkeys(keys.split(",")))
    metas = PX._metas(ks, stale_ok=True)
    if WS.enabled() and acct != str(c.OWNER_PLEX_ID):
        WS.prefetch(acct, list(metas), stale_ok=True)     # one call, not one per row
    marks = SN.marks(acct)
    out = {}
    con = IX.open_index()
    try:
        for k in ks:
            m = metas.get(k)
            if not m or not LA.ok(acct, m):
                continue
            t = m.get("type")
            try:
                if t == "show":
                    out[k] = _show_status(acct, m, marks, con, lang)
                elif t in ("movie", "episode"):
                    out[k] = _item_status(acct, m, marks, con, lang)
            except c.ClipError as e:
                CM.log.warning("search: title status %s: %s", k, e)
    finally:
        con.close()
    return {"rows": out}
