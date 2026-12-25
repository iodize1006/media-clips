"""Dialogue search results: moments, versions, neighbours and coverage."""
import json
import math
import re
import sqlite3
import time
import clipper as c
import index_db as IX
import search as SR
import spoilers as SP
import libaccess as LA
import seen as SN
import vocab as VOC
import watchstate as WS
from web import common as CM
from web import plex as PX
from web import titles as TT
from web import library as LB
from web import indexwork as IW


def _result_item(acct, it, m, lines, prefs, whole, masked, revealed):
    """One item for the results: header (show or movie, S02E04 and title,
    thumbnail at the first visible line), and its lines."""
    kind = m.get("type") or it["kind"]
    rk = str(m["ratingKey"])
    out = {"rating_key": rk, "kind": kind, "lines": lines, "masked": masked,
           "unwatched": bool(whole and not masked), "both_scripts": len(it.get("variants") or ()) > 1,
           "seen": SN.marks(acct).how(m),    # the grey Seen tag (a Seen mark, not Plex)
           "watched": LB._watch_base(acct, m).watched,   # watched in Plex/Tautulli: ⋯ offers no Mark as seen
           "stop_at": PX._stop_at(acct, m)}
    if kind == "episode":
        s, e = int(m.get("parentIndex") or 0), int(m.get("index") or 0)
        row = {"label": f"S{s:02d}E{e:03d} · {m.get('title') or ''}"}
        ep_prefs = SP.Prefs(rule=prefs.rule, hide=frozenset()) if (revealed or (whole and not masked)) else prefs
        row = SP.redact_episode(row, LB._watch(acct, m), ep_prefs, reached=LB._reached(acct, m, prefs))
        code, _, title = row["label"].partition(" · ")
        out.update(show=m.get("grandparentTitle") or "", show_key=str(m.get("grandparentRatingKey") or ""),
                   season_key=str(m.get("parentRatingKey") or ""),
                   season=s, episode=e, code=f"S{s:02d}E{e:03d}",
                   title=None if masked or row["label"].endswith(SP.MASK) else title)
    else:
        out.update(show=m.get("title") or it["title"], year=m.get("year"))
    first = next((l for l in lines if not l.get("masked")), None)
    pid = LB._part_of(m)
    blur = masked or not first
    out["poster"] = f"/api/poster/{rk}?w=192&wide=1" + ("&blur=1" if blur else "")
    if kind == "episode":
        # As _spoil: a blurred episode's thumbnail is served blurred even
        # without &blur=1 (the URL alone must not decide), and one sent plain
        # (revealed, or seen) is plain again.
        keys = LB._hidden_art.setdefault(acct, set())
        (keys.add if blur else keys.discard)(rk)
    if pid and first and not blur:
        out["part_id"] = pid
        out["thumb_t"] = int(first["s"])
    out["t"] = int((first or lines[0])["s"])
    return out


def _buckets(entries, library_wide):
    """Library-wide: a show's episodes together in one outline at its best
    episode's place (3 shown, the rest counted); one result stays plain."""
    if not library_wide:
        return [{"type": "item", "item": e} for e in entries]
    order, by = [], {}
    for e in entries:
        k = f"show:{e['show_key']}" if e["kind"] == "episode" else f"item:{e['rating_key']}"
        if k not in by:
            by[k] = []
            order.append(k)
        by[k].append(e)
    out = []
    for k in order:
        items = by[k]
        if k.startswith("item:") or len(items) == 1:
            out += [{"type": "item", "item": e} for e in items]
        else:
            out.append({"type": "show", "show_key": items[0]["show_key"], "show": items[0]["show"],
                        "count": len(items), "items": items[:3], "more": max(0, len(items) - 3)})
    return out


SEARCH_POOL = 4 * SR.MAX_ITEMS     # items searched through for the SR.MAX_ITEMS shown


CHUNK = 50                  # items whose details are fetched in one call (PX._md_fetch's size)


class Abandoned(Exception):
    """A newer search from the same page started: this one stops."""


def _dialogue_results(acct, items, marks, prefs, override, reveal, offset, library_wide, timing=None, gone=None):
    """The searched items (SR.group) through access and spoiler rules, as
    the page draws them. library_wide: a show's episodes go in outlines.
    The SR.MAX_ITEMS cap counts what's left after those rules (capped
    before them, unwatched items or items in libraries not shared with the
    account could fill it, and the account's own watched matches further
    down would never show). items come from a deeper pool (SEARCH_POOL);
    when no rule can drop anything (the owner, spoilers not hidden) only
    the first SR.MAX_ITEMS are looked at."""
    spoil = "dialogue" in prefs.hide
    if not spoil and acct == str(c.OWNER_PLEX_ID):
        items = items[:SR.MAX_ITEMS]
    # The media server's details (watch state, title, library) are fetched
    # only as far as the page being drawn needs (a half-typed query of
    # common words can match hundreds of items, and fetching all their
    # details cold takes 6-9 s before anything shows).
    # Items go through in rank order, a call's worth (50) at a time; once
    # this page and the one entry after it are filled, the rest use only
    # details already cached and the others are fetched in the background
    # (counts then say "+", and Load more or the next search has them).
    # gone(): a newer search from the same page has started: stop.
    t_rules = time.perf_counter()
    need_entries = offset + TT.SEARCH_PAGE + 1
    keys_seen, partial = set(), False
    pool = list(items)
    every, hidden, hidden_items = [], 0, 0
    # The cap per kind: items with lines the account has seen, and items
    # wholly past where it stopped, each up to SR.MAX_ITEMS, so "show
    # unwatched" adds the second kind without pushing out the first; the
    # hidden counts are of those items only.
    room = {"seen": SR.MAX_ITEMS, "past": SR.MAX_ITEMS}
    metas, filled, spent, bg, skip = {}, False, 0.0, [], set()
    for i, it in enumerate(pool):
        if not (room["seen"] or room["past"]):
            break
        if i % CHUNK == 0:              # the next call's worth of details
            if gone and gone():
                raise Abandoned()
            t0 = time.perf_counter()
            keys = [str(x["rating_key"]) for x in pool[i:i + CHUNK]]
            got = PX._metas(keys, stale_ok=True, fetch=not filled)
            later = got.pop("_later", None)
            if later:
                partial = True
                bg += later
            metas.update(got)
            if WS.enabled() and acct != str(c.OWNER_PLEX_ID):
                # Users' own watch states the same way: after the page is
                # filled, only those already known; the rest later.
                no_ws = WS.prefetch(acct, list(got), stale_ok=True, fetch=not filled)
                if no_ws:
                    partial = True
                    skip |= no_ws
            spent += time.perf_counter() - t0
        m = metas.get(str(it["rating_key"]))
        if not m or str(it["rating_key"]) in skip:
            continue                    # gone from Plex since it was indexed, or not fetched yet (partial)
        if not LA.ok(acct, m):
            continue                    # not shared with this account
        seen = LB._seen_s(acct, m, prefs) if spoil else math.inf
        whole = spoil and seen <= 0
        revealed = str(it["rating_key"]) in reveal
        lines, unseen_n, cut_runs = [], 0, set()
        for h in it["hits"]:
            unseen = spoil and h["end_ms"] / 1000 > seen
            unseen_n += unseen
            if unseen and override == 0:
                if h.get("run"):
                    cut_runs.add(h["run"])  # its seen lines stay, as lines of their own
                continue
            # A script tag only where an item has several (Sub / Dub); commentary always says so.
            # Times to the millisecond: the Clip screen's opening cut is worked
            # out from them and must round exactly like its own.
            line = {"id": h["id"], "s": round(h["start_ms"] / 1000, 3), "e": round(h["end_ms"] / 1000, 3),
                    "_ms": (h["run"][0], h["run"][1]) if h.get("run") else (h["start_ms"], h["end_ms"]),
                    "_mid": h.get("media_id"),
                    "script": h["script"] if h["script"] == "commentary" or len(it.get("variants") or ()) > 1 else None,
                    "script_name": h.get("script_name") if len(it.get("variants") or ()) > 1 else None}
            if h.get("run"):            # a phrase over neighbouring lines: tapping one clips them all
                line["run"] = [round(h["run"][0] / 1000, 3), round(h["run"][1] / 1000, 3)]
                line["_rk"] = h["run"]
            if h.get("close"):          # a close phrase: a tag (its own words go with its text, below)
                line["close"] = True
            if unseen and override == 1 and not revealed:
                line["masked"] = True
            else:
                line["t"] = h["text"]
                if h.get("close"):      # the words to highlight: never on a masked line
                    line["m"] = h["close"]
                if unseen and not whole:
                    line["past_stop"] = True
            lines.append(line)
        past = unseen_n == len(it["hits"]) and unseen_n > 0
        kind = "past" if past else "seen"
        if not room[kind]:
            continue
        room[kind] -= 1
        hidden += unseen_n
        hidden_items += past
        for l in lines:                 # a run reaching past where this account stopped: no run
            if l.pop("_rk", None) in cut_runs:
                l.pop("run", None)
        lines = _merge_runs(lines)
        if not lines:
            continue
        masked = whole and override == 1 and not revealed
        ri = _result_item(acct, it, m, lines, prefs, whole, masked, revealed)
        # Other versions' wordings (_moments) stop where this account may see.
        ri["_seen_ms"] = seen * 1000 if spoil and override != 2 and not revealed and seen != math.inf else None
        every.append(ri)
        keys_seen.add(f"show:{ri['show_key']}" if library_wide and ri["kind"] == "episode" else f"item:{ri['rating_key']}")
        if len(keys_seen) >= need_entries:
            filled = True
    # One list in rank order: shown or masked unwatched results are ranked in
    # by best match with an Unwatched tag, not queued after every watched one.
    # (Hidden ones have no lines here and are only counted.)
    if bg:
        PX._md_refresh_later(bg)        # one background read for all of them (4 calls side by side at most)
    if timing is not None:
        timing["plex"] = timing.get("plex", 0) + round(spent * 1000)
    entries = _buckets(every, library_wide)
    page = entries[offset:offset + TT.SEARCH_PAGE]
    _dress_page(page)
    for e in page:                      # the exact times stay on the server
        for it in (e["items"] if e["type"] == "show" else [e["item"]]):
            it.pop("_seen_ms", None)
            for l in it["lines"]:
                l.pop("_ms", None)
                l.pop("_mid", None)
    if timing is not None:
        timing["spoilers"] = timing.get("spoilers", 0) + CM._ms(t_rules) - round(spent * 1000)
    return {"entries": page, "partial": partial, "next_offset": offset + TT.SEARCH_PAGE if len(entries) > offset + TT.SEARCH_PAGE else None,
            "total": {"lines": sum(len(e["lines"]) for e in every),
                      "episodes": sum(1 for e in every if e["kind"] == "episode"),
                      "movies": sum(1 for e in every if e["kind"] == "movie")},
            "hidden": {"lines": hidden if spoil else 0, "items": hidden_items if spoil else 0},
            "marks": marks}


MOMENT_SHARE = 0.3      # two versions' lines are one moment when they share this much of the shorter


def _shared(a, b):
    """How much of the shorter of two (start, end) spans the other covers."""
    return (min(a[1], b[1]) - max(a[0], b[0])) / max(1, min(a[1] - a[0], b[1] - b[0]))


def _words(t):
    return re.sub(r"[\W_]+", " ", (t or "").lower()).strip()


def _versions_of(con, rks):
    """{media id: (stream id, versions)} for the items' indexed tracks whose
    file has versions (indexer.file_versions), and {(path, stream): media id}."""
    rks = sorted({str(r) for r in rks})
    if not rks:
        return {}, {}
    rows = con.execute(
        "SELECT m.id, m.path, m.stream_id, f.versions FROM media m JOIN files f"
        " ON f.path = m.path AND f.language = m.language"
        f" WHERE m.rating_key IN ({','.join('?' * len(rks))}) AND f.versions IS NOT NULL", rks).fetchall()
    by_mid, by_stream = {}, {}
    for mid, path, sid, v in rows:
        try:
            v = json.loads(v)
        except ValueError:
            continue
        by_mid[mid] = (path, str(sid), v)
        by_stream[(path, str(sid))] = mid
    return by_mid, by_stream


def _moments(page):
    """A search hit is a moment, not a line (docs/spec/search.md, Versions).
    In a file with more than one version (voices with texts of their own: a
    dub's script, the translation),
    the hits of different texts at the same time become one row, the best
    one's line kept, and each line gets "versions": a pill per version that
    has the moment ({pos, tag}, "hit" for the text that matched, "none"
    for voices with no text), and "alts": other wordings ({t, versions}).
    "audio": the version the row opens in. Lines of files without versions
    stay as they were."""
    items = [it for e in page for it in (e["items"] if e["type"] == "show" else [e["item"]])]
    if not any(l.get("_mid") for it in items for l in it["lines"]):
        return
    try:
        con = IX.open_index()
    except Exception:
        return
    try:
        by_mid, by_stream = _versions_of(con, [it["rating_key"] for it in items])
        if not by_mid:
            return
        for it in items:
            it["lines"] = _item_moments(con, it["lines"], by_mid, by_stream, it.get("_seen_ms"))
    except Exception as e:              # the plain lines are still a result
        CM.log.warning("search: versions: %s", e)
    finally:
        con.close()


def _item_moments(con, lines, by_mid, by_stream, seen_ms=None):
    out, moments = [], []
    for l in lines:
        got = by_mid.get(l.get("_mid"))
        if l.get("masked") or "_ms" not in l or not got or got[1] not in got[2].get("texts", {}):
            out.append(l)
            continue
        same = next((m for m in moments if m["path"] == got[0] and l["_mid"] not in m["mids"]
                     and _shared(m["line"]["_ms"], l["_ms"]) >= MOMENT_SHARE), None)
        if same:                         # another version's wording of a moment already shown
            same["mids"].add(l["_mid"])
            same["hits"].setdefault(got[1], l.get("t", ""))
            same["folded"].append(l)
            continue
        m = {"path": got[0], "vers": got[2], "line": l, "mids": {l["_mid"]}, "hits": {got[1]: l.get("t", "")}, "folded": []}
        moments.append(m)
        out.append(l)
    for m in moments:
        if not _dress_moment(con, m, by_stream, seen_ms) and m["folded"]:
            at = out.index(m["line"]) + 1   # no pills after all: the hits folded in are rows again
            out[at:at] = m["folded"]
    return out


def _dress_moment(con, m, by_stream, seen_ms=None):
    """Pills and other wordings for one moment; False when it gets none."""
    l, vers, path = m["line"], m["vers"], m["path"]
    aud = vers.get("audio") or []
    texts = {v["text"] for v in aud if v.get("text")}
    if len(texts) < 2 and not any(v.get("none") for v in aud):
        return False                     # one text for every version: nothing to tell apart
    words = dict(m["hits"])              # text track -> its wording here
    a, b = l["_ms"]
    for t in texts - set(words):
        mid = by_stream.get((path, t))
        if mid is None:
            continue
        rows = con.execute("SELECT start_ms, end_ms, text FROM lines WHERE media_id = ? AND start_ms < ?"
                           " AND start_ms > ? AND end_ms > ? ORDER BY start_ms", (mid, b, a - 60000, a)).fetchall()
        if seen_ms is not None:          # past where this account stopped: not shown
            rows = [r for r in rows if r[1] <= seen_ms]
        got = [r[2] for r in rows if _shared((a, b), (r[0], r[1])) >= MOMENT_SHARE]
        if got:
            words[t] = " ".join(got)
    main = next(iter(m["hits"]))         # the line kept: the best hit's text
    groups = {}                          # wording -> pills, in the file's audio order
    for v in aud:
        t = v.get("text")
        if t in words:
            pill = {"pos": v["pos"], "tag": v["tag"]}
            if t == main:
                pill["hit"] = True
            k = _words(l.get("t")) if t == main or _words(words[t]) == _words(l.get("t")) else _words(words[t])
            groups.setdefault(k, {"t": words[t], "versions": []})["versions"].append(pill)
        elif v.get("none"):
            groups.setdefault(_words(l.get("t")), {"t": l.get("t"), "versions": []})["versions"].append(
                {"pos": v["pos"], "tag": v["tag"], "none": True})
    mine = groups.pop(_words(l.get("t")), None)
    # A hit's own version always gets its pill and opens in it, even when no
    # other version has a line at that moment (a dub line at 14:08 and the
    # translation's at 14:09 can share under 30%: each row then has one pill,
    # and dropping it would open the row in the default audio).
    if not mine or (sum(len(g["versions"]) for g in [mine, *groups.values()]) < 2
                    and not any(p.get("hit") for p in mine["versions"])):
        return False
    l["versions"] = mine["versions"]
    l["alts"] = list(groups.values())
    l["audio"] = next((p["pos"] for p in mine["versions"] if p.get("hit")), mine["versions"][0]["pos"])
    l["script"] = l["script_name"] = None   # the pills say it
    return True


def _dress_page(page):
    """A results page's extras, in this order: each line's neighbours,
    then versions (both read the lines' exact times, _ms)."""
    _add_neighbours(page)
    _moments(page)


def _add_neighbours(page):
    """Each shown line's neighbours in its track: pe, the end
    of the dialogue before it, and ns, the start of the next, in seconds, so
    the page can open the Clip screen on the range it will settle on (its
    padding capped at half the silence either side, Dialogue mode's cut) and
    show that range's first frame in the result. pe is 0 when nothing comes
    before, ns -1 when nothing comes after (the end of the item). Left out
    when a neighbour overlaps the line (the Clip screen's own cut decides
    then). Times from the index's exact milliseconds (a line's rounded times
    could count the line itself)."""
    rows = [l for e in page for it in (e["items"] if e["type"] == "show" else [e["item"]])
            for l in it["lines"] if l.get("id") is not None and not l.get("masked")]
    try:
        if not rows:
            return
        try:
            con = IX.open_index()
        except Exception:               # no index yet: the page falls back to its own guess
            return
        try:
            for l in rows:
                if "_ms" not in l:
                    continue
                s_ms, e_ms = l["_ms"]
                try:
                    mid = con.execute("SELECT media_id FROM lines WHERE id = ?", (l["id"],)).fetchone()
                    if not mid:
                        continue
                    mid = mid[0]
                    pe = con.execute("SELECT max(end_ms) FROM lines WHERE media_id = ? AND start_ms < ?", (mid, s_ms)).fetchone()[0]
                    ns = con.execute("SELECT min(start_ms) FROM lines WHERE media_id = ? AND start_ms >= ?", (mid, e_ms)).fetchone()[0]
                    spill = con.execute("SELECT count(*) FROM lines WHERE media_id = ? AND start_ms >= ? AND start_ms < ?"
                                        " AND end_ms > ?", (mid, s_ms, e_ms, e_ms)).fetchone()[0]
                    if pe is None or pe <= s_ms:
                        l["pe"] = round((pe or 0) / 1000, 3)
                    if not spill:
                        l["ns"] = round(ns / 1000, 3) if ns is not None else -1
                except sqlite3.Error:     # a busy or broken index: this line just goes without
                    continue
        finally:
            con.close()
    finally:
        # _ms stays: _moments, next, needs it (without it every line skips
        # the versions step and no row gets a pill). The search drops it with
        # _mid before sending.
        pass


def _merge_runs(lines):
    """The lines of one phrase over neighbouring lines become one row: its
    texts on separate lines, its time the run's start.
    Runs that overlap ("yes yes" found at lines 1-2 and 2-3) are one row.
    Masked if any of them is."""
    spans = sorted({tuple(l["run"]) for l in lines if l.get("run")})
    merged = []                         # [start, end] after joining overlaps
    for a, b in spans:
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    out, at = [], {}
    for l in lines:
        r = l.get("run")
        if not r:
            out.append(l)
            continue
        k = next(tuple(m) for m in merged if m[0] <= r[0] <= m[1])
        if k not in at:
            row = dict(l, run=list(k), s=k[0], e=k[1], parts=[])
            at[k] = row
            out.append(row)
        at[k]["parts"].append(l)
    for row in at.values():
        parts = sorted(row.pop("parts"), key=lambda x: (x["s"], x["id"]))
        row["id"] = parts[0]["id"]
        if all("_ms" in x for x in parts):
            row["_ms"] = (min(x["_ms"][0] for x in parts), max(x["_ms"][1] for x in parts))
        if any(x.get("masked") for x in parts):
            row.pop("t", None)
            row["masked"] = True
        else:
            row["t"] = "\n".join(x["t"] for x in parts)
        if any(x.get("past_stop") for x in parts):
            row["past_stop"] = True
        else:
            row.pop("past_stop", None)
    return out


def _find(con, q, scope, timing, order="rank", fix=True):
    """One dialogue search (SR.find + SR.group). The query as typed goes
    first, close phrases included (a misremembered word: "the boat is
    leaving" finds "the boat is leaking"). Only when that finds no phrase or
    close phrase is a word that isn't in the library swapped for its closest
    library word (vocab.py), and the swapped query kept if it does better
    (fix=False: never). Returns (items, the query searched, [(typed, used)])."""
    def run(text):
        t0 = time.perf_counter()
        stats = {}
        hits = SR.find(con, text, stats=stats, near=VOC.VOCAB.near, **scope)
        timing["find"] = timing.get("find", 0) + CM._ms(t0) - stats.get("runs_ms", 0) - stats.get("close_ms", 0)
        timing["runs"] = timing.get("runs", 0) + stats.get("runs_ms", 0)
        timing["close"] = timing.get("close", 0) + stats.get("close_ms", 0)
        return hits

    hits, used, swaps = run(q), q, []
    if fix and not (hits and hits[0]["tier"] <= 1):
        t0 = time.perf_counter()
        has = lambda w, last=False: SR.exists(con, w, prefix=last, **scope)
        VOC.VOCAB.maybe_refresh()
        fixed, fswaps = SR.fix_words(q, has, VOC.VOCAB.suggest)
        timing["typos"] = timing.get("typos", 0) + CM._ms(t0)
        if fswaps:
            fhits = run(fixed)
            if fhits and (not hits or fhits[0]["tier"] < hits[0]["tier"]):
                hits, used, swaps = fhits, fixed, fswaps
    t0 = time.perf_counter()
    # A deeper pool than the page shows: the cap is applied after access and
    # spoiler rules (_dialogue_results), not before.
    items = SR.group(hits, order, limit=SEARCH_POOL)
    timing["group"] = timing.get("group", 0) + CM._ms(t0)
    return items, used, swaps


def _title_pill(con, q, kinds, acct, base, timing, exact_only=False, keep=None):
    """A show or movie title typed along with the line ("harlow the lamp
    needs oil", "Harbor Lights but it rained"): (pill, items, query
    searched, swaps), or None. Only when the rest finds the phrase, a close
    phrase or every word inside, typos fixed as library-wide ("harbor
    lights … lighthose" still finds its line). The caller only asks when
    the whole query isn't a phrase somewhere. The page outlines the title's
    words in the search box with an X, so a wrong guess is one tap to undo.
    keep: the title words of the pill the last search lit, when this query
    only changes its end (a half-typed word can match nothing, and the pill
    would flicker off): when no title passes the usual test, that one holds
    while anything at all matches inside it."""
    t0 = time.perf_counter()
    try:
        titles = [t[:3] for t in TT._library_titles()
                  if ((t[1] == "show" and "episode" in kinds) or (t[1] == "movie" and "movie" in kinds))
                  and LA.ok(acct, {"librarySectionID": t[3]})]
    except c.ClipError:
        titles = []
    cands = SR.title_candidates(q, titles, VOC.VOCAB.known) if titles else []
    timing["title"] = CM._ms(t0)
    held = SR.title_norm(keep) if keep else None
    held = next((x for x in cands if held and x["where"] == "start" and SR.title_norm(x["typed"]) == held), None)
    # The usual test first, so a longer title still wins once its words are
    # typed ("the harbor light" held, then "…returns the lamp needs…"); the
    # held one is the fallback, on anything inside it.
    tries = [(x, 2) for x in cands[:TT.TITLE_TRIES]] + ([(held, 3)] if held else [])
    for cand, worst in tries:
        if exact_only and not (cand.get("exact") and cand["where"] == "start"):
            continue
        keys = [(kind, k) for k, kind, _ in cand["keys"]]
        items, used, swaps = _find(con, cand["rest"], dict(base, keys=keys), timing)
        if items and items[0]["tier"] <= worst:
            single = cand["keys"][0] if len(cand["keys"]) == 1 else None
            pill = {"label": cand["label"], "count": len(cand["keys"]), "typed": cand["typed"], "where": cand["where"],
                    "rest": cand["rest"], "kind": single[1] if single else "group",
                    "key": single[0] if single else None}
            return pill, items, used, swaps
    return None


def _coverage(lang, show=None):
    """While the index worker has files queued, how much is still to come,
    by file (a count of Plex items would never meet the total: two episodes
    in one file are two items but one file). Library-wide:
    {"left": files queued}; in a show: its files read, of its files. None
    when nothing is queued: "results so far" means more are on the way, so
    files that can't be read (the /admin Gaps card) don't keep it up."""
    left = int((IW._worker.view()["status"] or {}).get("queue") or 0)
    if not left:
        return None
    if not show:
        return {"left": left, "unit": "files"}
    files = {}                      # the show's files -> the episodes on each (items with no file left out)
    for m in PX._show_leaves(show):
        f = LB._part_file(m)
        if f:
            files.setdefault(f, set()).add(str(m["ratingKey"]))
    keys = [k for ks in files.values() for k in ks]
    con = IX.open_index()
    try:
        done = set()
        for i in range(0, len(keys), 500):
            part = keys[i:i + 500]
            done |= {r[0] for r in con.execute(f"SELECT rating_key FROM files WHERE language = ? AND rating_key IN "
                                               f"({','.join('?' * len(part))})", (lang, *part))}
    finally:
        con.close()
    return {"read": sum(1 for ks in files.values() if ks & done), "total": len(files), "unit": "files"}
