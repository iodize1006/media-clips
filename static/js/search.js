// Media Clips: Search (dialogue and titles) and the Mark as seen sheet.

import {
  DOTS, epLabel, EYE_SLASH, hideParam, idxNextAttr, idxNextState, indexNext, Motion, paneThumbT, countsParam
} from "./shared.js";   // load order
import {$app, esc, SheetStep, sheetSwipe} from "./core.js";
import {api, Settings, shortTime} from "./util.js";
import {HomeScroll} from "./history.js";
import {findIn, INFO_SVG, markMatches, normText} from "./ui.js";
import {ExitGuard, Nav} from "./main.js";

// ---------- Mark as seen sheet (seen.py) ----------
// One sheet everywhere (a search result's ⋯, an episode row's ⋯, the Show
// screen's ⋯): navigation first, then a Spoilers section: a header row (eye,
// Spoilers, an ⓘ bubble saying the server isn't changed), then one grey
// button per option, narrowest first: Mark this episode as seen · Mark seen
// up to SxxEyy (the show's one moving point) · Mark Season N as seen · Mark
// whole show as seen. Grey, not accent: marking removes spoiler protection.
// A mark that's on is a ✓ row (`Season 6 · Marked seen`) with Remove; an
// option a broader mark covers is greyed with "Included in …". Watched on
// the server: `Watched · nothing hidden`, no buttons. The sheet stays open
// while marking; the screen behind refreshes once it closes (onChange), only
// if something changed.
const SeenSheet = (() => {
  let box = null, o = null, st = null, changed = false, step = null;
  const key = e => { if (e.key === "Escape") close(); };
  // how: "close" (a tap: step back off its Back step), "back" (Back did),
  // "leave" (a link: the caller moves the step), "drop" (the screen changed).
  const code = (s, i) => `S${String(s).padStart(2, "0")}E${String(i).padStart(2, "0")}`;
  const seasonLbl = n => n === 0 ? "Specials" : `Season ${n}`;

  function close(how = "close") {
    if (!box) return;
    box.remove(); box = null;
    removeEventListener("keydown", key);
    removeEventListener("hashchange", gone);
    const f = o && o.onChange, c = changed;
    o = st = null; changed = false;
    const after = () => { if (c && f) f(); };      // a mark changed: the screen redraws (once off the sheet's step)
    const sp = step;
    step = null;
    if (sp && how === "close") sp.close(after);
    else { if (sp && how === "drop") sp.drop(); after(); }
  }

  // o: {title, sub, nav: [{href, label}], actions: [{label, run}] (owner rows), kind: "episode"|"movie"|"show", rk,
  //     show_key, season_key, season, index, watched, server, onChange, onNav}
  async function open(opts) {
    // One already up: this one takes over its Back step.
    const prev = !!(box && step && step.own());
    if (step) { step.drop(); step = null; }
    close("drop");
    o = opts;
    box = document.createElement("div");
    box.innerHTML = `<div class="sr-scrim" data-close="1"></div><div class="sr-sheet" role="dialog" aria-modal="true" aria-label="${esc(o.title)}">
      <div class="grab"></div><h2>${esc(o.title)}</h2>${o.sub ? `<p class="sub">${esc(o.sub)}</p>` : ""}
      ${(o.nav || []).length + (o.actions || []).length ? `<div class="srows">${
        (o.nav || []).map(n => `<a class="si srow go" href="${esc(n.href)}">${esc(n.label)}</a>`).join("")}${
        (o.actions || []).map((n, i) => `<button type="button" class="si srow" data-act-i="${i}"${n.idx != null ? idxNextAttr(n.idx) : ""}>${
          esc(n.idx != null && idxNextState(n.idx).queued ? "Queued" : n.label)}</button>`).join("")}</div>` : ""}
      <div class="seen-body"></div><p class="note err" role="alert"></p></div>`;
    document.body.appendChild(box);
    addEventListener("keydown", key);
    addEventListener("hashchange", gone);
    box.addEventListener("click", click);
    // Back closes it, and a swipe down.
    const me = box;
    step = SheetStep.open(() => { if (box === me) close("back"); }, prev);
    sheetSwipe(box.querySelector(".sr-sheet"), {head: ".grab, h2, .sub", nodrag: "input, textarea, select, [role=slider], .bubble",
                                                 close: () => { if (box === me) close(); }});
    const first = box.querySelector(".si");
    if (first) first.focus();
    if (o.watched) { draw(); return; }           // watched on the server: nothing to mark
    const mine = o;
    try {
      const q = new URLSearchParams();
      if (o.show_key) q.set("show_key", o.show_key);
      if (o.season_key) q.set("season_key", o.season_key);
      if (o.kind !== "show" && o.rk) q.set("rating_key", o.rk);
      const r = await api(`/api/seen/state?${q}`);
      if (o !== mine) return;
      st = r;
      draw();
    } catch (e) { if (o === mine) err(e.message); }
  }

  const gone = () => close("drop");

  const SHOW_INC = "Included in whole show";

  // One option: a ✓ row with Remove when its mark is on, a grey button
  // otherwise (disabled with a note when a broader mark covers it; a mark
  // that's set but covered reads `<done> · Marked seen`).
  function opt(k, mark, done, on, note, off, had) {
    if (had && off) mark = `${done} · Marked seen`;
    if (on) return `<div class="seen-on"><span class="ok" aria-hidden="true">✓</span><span class="lb">${esc(done)} · Marked seen</span>
      <button type="button" class="linkbtn" data-remove="${k}" aria-label="Remove: ${esc(done)} seen">Remove</button></div>`;
    return `<button type="button" class="seen-btn" data-seen="${k}"${off ? " disabled" : ""}>
      <span>${esc(mark)}</span>${note ? `<span class="nt">${esc(note)}</span>` : ""}</button>`;
  }

  function draw() {
    if (!box) return;
    const body = box.querySelector(".seen-body");
    const server = o.server || "The media server";
    const head = `<div class="seen-head">${EYE_SLASH}<span>Spoilers</span><button type="button" class="infobtn sm" id="seenInfo"
        aria-label="About Spoilers" aria-expanded="false" aria-controls="seenPop">${INFO_SVG}</button>
      <p class="note bubble" id="seenPop" role="note" hidden>Only changes what's hidden in Media Clips. ${esc(server)} isn't changed.</p></div>`;
    if (o.watched) { body.innerHTML = head + `<p class="seen-x">Watched · nothing hidden</p>`; return; }
    if (!st) return;
    const t = st.through, inc = w => `Included in ${w}`;
    const upTo = (a, b) => `Mark seen up to ${code(a, b)}`, upDone = (a, b) => `Up to ${code(a, b)}`;
    let h = "";
    if (o.kind === "movie") h = opt("item", "Mark this movie as seen", "This movie", st.item);
    else if (o.kind === "episode") {
      const here = t && t.season === o.season && t.index === o.index;
      const byThrough = t && !here && o.season > 0 && (o.season < t.season || (o.season === t.season && o.index <= t.index));
      const epCover = st.show ? "whole show" : st.season ? seasonLbl(o.season) : here || byThrough ? `seen up to ${code(t.season, t.index)}` : null;
      h += opt("item", "Mark this episode as seen", "This episode", st.item && !epCover, epCover ? inc(epCover) : "", !!epCover, st.item);
      // Seen up to: the show's one moving point. Past this episode it's shown
      // as it is (Remove clears it); before it, the button moves it here.
      if (o.season > 0) {
        if (t && (here || byThrough)) h += opt("through", "", upDone(t.season, t.index), !st.show, st.show ? SHOW_INC : "", st.show, true);
        else h += opt("through", upTo(o.season, o.index), "", false,
                      st.show ? SHOW_INC : t ? `Moves from ${code(t.season, t.index)}` : "", st.show);
      }
      if (o.season_key) h += opt("season", `Mark ${seasonLbl(o.season)} as seen`, seasonLbl(o.season), st.season && !st.show,
                                 st.show ? SHOW_INC : "", st.show, st.season);
      h += opt("show", "Mark whole show as seen", "Whole show", st.show);
    } else {       // the Show screen's ⋯: the open season, Seen up to (set from an episode's ⋯), the show
      if (o.season_key) h += opt("season", `Mark ${seasonLbl(o.season)} as seen`, seasonLbl(o.season), st.season && !st.show,
                                 st.show ? SHOW_INC : "", st.show, st.season);
      if (t) h += opt("through", "", upDone(t.season, t.index), !st.show, st.show ? SHOW_INC : "", st.show, true);
      h += opt("show", "Mark whole show as seen", "Whole show", st.show);
    }
    body.innerHTML = head + `<div class="seen-opts">${h}</div>`;
  }

  function err(m) { const e = box && box.querySelector(".err"); if (e) e.textContent = m || ""; }

  function bodyFor(k, on) {
    if (k === "item") return {rating_key: String(o.rk), level: o.kind === "movie" ? "movie" : "episode", on};
    if (k === "show") return {rating_key: String(o.show_key), level: "show", on};
    if (k === "season") return {rating_key: String(o.season_key), level: "season", on};
    const t = !on ? st.through : null;            // Remove clears the mark where it is
    return {rating_key: String(o.show_key), level: "through", on,
            season: t ? t.season : o.season, index: t ? t.index : o.index};
  }

  async function click(e) {
    if (e.target.closest("[data-close]")) return close();
    const pop = box.querySelector("#seenPop"), ib = box.querySelector("#seenInfo");
    if (ib && ib.contains(e.target)) {
      pop.hidden = !pop.hidden; ib.setAttribute("aria-expanded", String(!pop.hidden));
      return;
    }
    if (pop && !pop.hidden && !pop.contains(e.target)) { pop.hidden = true; ib.setAttribute("aria-expanded", "false"); }
    const a = e.target.closest("a.si");
    // Leaving: no refresh needed. The screen goes in the sheet's Back step,
    // so Back from it comes back under the sheet, not to it.
    if (a) {
      if (o && o.onNav) o.onNav(a);
      changed = false;
      if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey) { close(); return; }   // a new tab: the browser's own
      e.preventDefault();
      const sp = step, href = a.getAttribute("href");
      close("leave");
      if (sp) sp.leave(href); else location.hash = href;
      return;
    }
    // An action row (owner: Index next): its run() answers with the row's
    // new words ("Index next · 2nd in line"), or throws for the error line.
    const ab = e.target.closest("[data-act-i]");
    if (ab) {
      if (ab.dataset.busy || ab.disabled) return;
      const act = (o.actions || [])[Number(ab.dataset.actI)], mine = o;
      ab.dataset.busy = "1"; err("");
      try {
        const said = await act.run();
        if (o === mine) { ab.textContent = said; ab.disabled = true; }
      } catch (x) {
        if (o === mine) { delete ab.dataset.busy; err(x.message); }
      }
      return;
    }
    const b = e.target.closest("[data-seen], [data-remove]");
    if (!b || b.disabled || b.dataset.busy) return;
    const k = b.dataset.seen || b.dataset.remove;
    const on = !b.dataset.remove;
    const body = {...bodyFor(k, on), show_key: o.show_key || undefined, season_key: o.season_key || undefined,
                  item_key: o.kind !== "show" && o.rk ? String(o.rk) : undefined};
    b.dataset.busy = "1";
    err("");
    const mine = o;
    try {
      const r = await api("/api/seen", {method: "PUT", body: JSON.stringify(body)});
      if (o !== mine) return;
      changed = true;
      if (r.seen) st = r.seen;
      draw();
      const again = box && box.querySelector(`[data-remove="${k}"], [data-seen="${k}"]`);
      if (again) again.focus();
    } catch (x) {
      if (o === mine) { delete b.dataset.busy; err(x.message); }
    }
  }

  // The screen under it went (Sign in after a 401): gone, with
  // its Back step, and no redraw for a mark made in it.
  function drop() { if (box) { changed = false; close("drop"); } }

  return {open, close, drop};
})();

// ---------- Search: titles and dialogue ----------
// One box on the home screen (docs/spec/search.md). Tapping it shows the
// pills `Titles · Dialogue | Movies · Shows`; typing replaces the home
// sections with title matches (3, then more) and dialogue results from the
// index. Spoiler rules are applied by the server (/api/search): lines past
// where the viewer stopped are left out and counted, and the count line
// offers to show them masked, then unhidden; the way back is orange, on the
// right.
// A search inside one show starts from its Show screen.

const Search = (() => {
  const F0 = () => ({titles: true, dialogue: true, movies: true, shows: true});
  const st = {q: "", pills: false, f: F0(), scope: null, season: null, ov: 0, reveal: new Set(),
              d: null, dkey: "", entries: [], pages: 1, more: false, error: null, token: 0,
              open: null, ctx: {}, expanded: new Set(), collapsed: new Set(), titlesAll: false, returning: false,
              noTitle: null,              // the typed title words whose pill was X'd (searched as a line instead)
              held: null};                // the last title pill at the start: {q, typed} (kept while the end is typed)
  const SCRIPT = {translation: "Sub", dub: "Dub", commentary: "Commentary"};
  const noThumb = new Set();      // part IDs with no preview thumbnails: the poster instead
  const XBADGE = `<span class="x" aria-hidden="true" hidden><svg viewBox="0 0 24 24" width="10" height="10"><path d="M6 6l12 12M18 6L6 18" stroke="currentColor" stroke-width="3.2" stroke-linecap="round"/></svg></span>`;
  const EYE_OPEN = `<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path d="M2.5 12c1-2 4.5-6 9.5-6s8.5 4 9.5 6c-1 2-4.5 6-9.5 6s-8.5-4-9.5-6z" fill="none" stroke="currentColor" stroke-width="1.8"/><circle cx="12" cy="12" r="3" fill="none" stroke="currentColor" stroke-width="1.8"/></svg>`;
  const EYE = EYE_SLASH;
  const DOTS3 = `<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><circle cx="5" cy="12" r="1.8" fill="currentColor"/><circle cx="12" cy="12" r="1.8" fill="currentColor"/><circle cx="19" cy="12" r="1.8" fill="currentColor"/></svg>`;
  let el = null, debounce = null, observer = null, sheet = null;
  const tstat = new Map(), tpend = new Set();   // title row status: rating key -> {t, s}; asked for

  const hide = hideParam;
  const active = () => !!(st.q.trim() || st.scope);
  const qKey = q => q.trim().toLowerCase().replace(/\s+/g, " ");
  const straightKey = q => qKey(q).replace(/[‘’ʼ]/g, "'").replace(/[“”]/g, '"');   // as the server reports typed words
  const plural = (n, w) => `${n.toLocaleString()} ${w}${n === 1 ? "" : "s"}`;
  const seasonName = n => (n === 0 ? "Specials" : `Season ${n}`);
  const placeholder = () => (st.scope ? `Search ${st.scope.title}` : "Search titles and dialogue");

  // Library-wide dialogue waits for 3 characters (web/api_search.py
  // DIALOGUE_MIN_CHARS); titles and a search inside one show don't.
  const SHORT_DLG = 3;
  const shortDlg = () => !st.scope && st.f.dialogue && st.q.trim().length < SHORT_DLG;
  function params(offset = 0) {
    const p = {q: st.q.trim(), titles: st.f.titles && offset === 0, dialogue: st.f.dialogue && !shortDlg(), offset,
               hide: hide(), counts_as_watched: countsParam(), override: st.ov, reveal: [...st.reveal].join(","), lang: Settings.get("dlgLang") || "eng",
               commentary: Settings.get("dlgCommentary") === "on", sid: SID, seq: st.token};
    if (st.noTitle) p.notitle = true;
    // Typing or deleting at the end of a query that lit a title pill keeps
    // the title while anything matches inside it (otherwise a word half typed
    // drops the pill and the results go library-wide).
    const k = straightKey(st.q), H = st.held;
    if (H && !st.noTitle && !st.scope && (k.startsWith(H.q) || H.q.startsWith(k)) && k.startsWith(H.typed + " ")) p.keep = H.typed;
    if (st.scope) { p.show = st.scope.rating_key; if (st.season != null) p.season = st.season; }
    else { p.movies = st.f.movies; p.shows = st.f.shows; }
    return new URLSearchParams(p);
  }

  // Android Back clears a search before it can leave History: while one is
  // on, History has an entry of its own on top (Nav.pushSame), so Back lands
  // under it and the search clears. Clearing it any other way (the ×, Esc,
  // deleting the text) takes the entry off.
  let backOn = false, skipPop = false;
  function syncBack() {
    if (!el) return;
    const on = active();
    if (on && !backOn) { Nav.pushSame({search: true}); backOn = true; }
    else if (!on && backOn) { backOn = false; skipPop = true; history.back(); }
  }
  function onPop() {
    if (skipPop) { skipPop = false; ExitGuard.arm(); return; }
    // A link to another screen fires popstate too (no state): not a Back.
    if ((location.hash || "#/") !== "#/") return;
    if (!el || !backOn || (history.state || {}).search) return;
    backOn = false;
    el.input.blur();
    reset();
    ExitGuard.arm();             // back at the bottom: the next Back gets the exit note again
  }

  // input, clear: the home search box and its ×; pills: where the pills go
  // (inside the sticky bar); out: where results go. Returns the detach.
  function attach(input, clear, pills, out) {
    el = {input, clear, pills, out};
    backOn = !!(history.state || {}).search;    // Back to History's search entry (from a result, say)
    skipPop = false;
    addEventListener("popstate", onPop);
    // The outline over a title typed with the line, and its X.
    const box = input.parentNode;
    el.tmark = document.createElement("span");
    el.tmark.className = "sr-tmark"; el.tmark.hidden = true;
    el.tmarkX = document.createElement("button");
    el.tmarkX.type = "button"; el.tmarkX.className = "sr-tmark-x"; el.tmarkX.hidden = true;
    el.tmarkX.innerHTML = XBADGE.replace(' class="x"', "").replace(" hidden>", ">");
    el.busy = document.createElement("span");
    el.busy.className = "sr-busy"; el.busy.hidden = true; el.busy.setAttribute("aria-hidden", "true");
    box.append(el.tmark, el.tmarkX, el.busy);
    el.tmarkX.addEventListener("pointerdown", e => { if (document.activeElement === input) e.preventDefault(); });
    el.tmarkX.addEventListener("click", e => { e.stopPropagation(); untitle(); });
    const onMove = () => syncMark();
    input.addEventListener("scroll", onMove);
    addEventListener("resize", onMove);
    el.offMark = () => { removeEventListener("resize", onMove); el.tmark.remove(); el.tmarkX.remove(); el.busy.remove(); busyOff(); };
    // Back from a result keeps the search as it was (spoiler override too);
    // arriving any other way starts from the default.
    if (!st.returning) { st.ov = 0; st.reveal.clear(); st.open = null; }
    st.ranQ = qKey(st.q);
    const back = st.returning;
    st.returning = false;
    input.value = st.q;
    input.placeholder = placeholder();
    clear.hidden = !(st.q || st.pills || st.scope);
    if (st.focus) {              // typed into a Show screen's box: keep typing here
      st.focus = false;
      input.focus({preventScroll: true});
      input.setSelectionRange(input.value.length, input.value.length);
    }
    input.addEventListener("input", () => {
      st.q = input.value;
      clear.hidden = !(st.q || st.pills || st.scope);
      syncBack();
      syncMark();
      clearTimeout(debounce);
      debounce = setTimeout(() => {
        st.open = null; st.expanded.clear(); st.collapsed.clear(); st.titlesAll = false;
        // New words, new search: spoilers go back to the account's own
        // default from the gear (st.ov 0 applies it; someone who hides
        // nothing still sees everything). Per-line reveals clear too.
        // Spaces and case alone don't count.
        const k = qKey(st.q);
        if (k !== st.ranQ) { st.ranQ = k; st.ov = 0; st.reveal.clear(); st.eyeOpen = false; }
        // The X on a title pill holds while those words are still typed.
        if (st.noTitle && !k.includes(st.noTitle)) st.noTitle = null;
        run();
      }, 250);
    });
    input.addEventListener("focus", () => { if (!st.pills) { st.pills = true; clear.hidden = false; renderPills(); } });
    // Android Back closes the keyboard but leaves the field focused, so the
    // next tap on the eye or a pill (which keeps a typing field focused)
    // would bring the keyboard back up. So the keyboard closing counts as
    // leaving the field.
    if (window.visualViewport) {
      let kbUp = false;
      const onVV = () => {
        if (document.activeElement !== input) { kbUp = false; return; }
        if (visualViewport.height < innerHeight * .8) kbUp = true;
        else if (kbUp) { kbUp = false; input.blur(); }
      };
      visualViewport.addEventListener("resize", onVV);
      el.offVV = () => visualViewport.removeEventListener("resize", onVV);
    }
    input.addEventListener("keydown", e => {
      if (e.key === "Escape") { e.preventDefault(); reset(); input.blur(); }
      else if (e.key === "Enter") input.blur();
    });
    clear.addEventListener("click", reset);
    // A pill tapped while typing keeps the field focused (and the keyboard up).
    pills.addEventListener("pointerdown", e => { if (document.activeElement === input && e.target.closest("button")) e.preventDefault(); });
    pills.addEventListener("click", onPill);
    out.addEventListener("click", onClick);
    out.addEventListener("pointerdown", prefetch);
    out.addEventListener("keydown", e => {
      const r = e.target.closest("[data-reveal][role=button]");
      if (r && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); r.click(); }
    });
    document.addEventListener("click", onAway);
    document.addEventListener("keydown", onEsc);
    renderPills();
    if (active() && st.d && back) { render(); run(true); }
    else if (active()) run();
    else render();
    syncBack();
    return () => {
      removeEventListener("popstate", onPop);
      document.removeEventListener("click", onAway);
      document.removeEventListener("keydown", onEsc);
      clearTimeout(debounce);
      if (observer) { observer.disconnect(); observer = null; }
      if (el.offVV) el.offVV();
      if (el.offMark) el.offMark();
      SeenSheet.close("drop");     // the screen is changing: its Back step goes with it
      el = null;
    };
  }

  // Tapping away with nothing typed closes the pills and resets them.
  function onAway(e) {
    if (el && st.eyeOpen && !e.composedPath().some(n => n.id === "srEyeWrap")) { st.eyeOpen = false; syncEye(); }
    if (!el || !st.pills || st.q.trim() || st.scope) return;
    // The path as dispatched: a tapped pill is already redrawn (detached) by now.
    if (e.composedPath().some(n => n.closest && n.closest(".bar, .sr-sheet, .sr-scrim"))) return;
    st.pills = false; st.f = F0();
    el.clear.hidden = true;
    renderPills();
  }
  function onEsc(e) { if (e.key === "Escape" && sheet) closeSheet(); }

  function reset() {
    clearTimeout(debounce);
    Object.assign(st, {q: "", pills: false, f: F0(), scope: null, season: null, ov: 0, d: null, dkey: "", eyeOpen: false, reloading: false,
                       entries: [], pages: 1, open: null, titlesAll: false, error: null, ctx: {}, noTitle: null, held: null});
    st.reveal.clear(); st.expanded.clear(); st.collapsed.clear();
    st.token++;
    busyOff();                   // the running search's answer is now ignored: nothing else would end its bar
    if (!el) return;
    syncBack();
    el.input.value = "";
    el.input.placeholder = placeholder();
    el.clear.hidden = true;
    renderPills();
    render();
  }

  // From a Show screen ("Search dialogue in <show>") or "N more in <show>".
  function scopeTo(show, q, opts = {}) {
    Object.assign(st, {scope: {rating_key: String(show.rating_key), title: show.title, seasons: show.seasons || []},
                       season: null, pills: true, f: F0(), ov: 0, open: null, titlesAll: false, ctx: {}});
    st.reveal.clear(); st.expanded.clear(); st.collapsed.clear();
    if (q != null) st.q = q;
    st.focus = !!opts.focus;
    if (el && el.input.isConnected) {
      el.input.value = st.q;
      el.input.placeholder = placeholder();
      el.clear.hidden = false;
      renderPills();
      HomeScroll.to(0);
      run();
    } else {
      st.d = null;
      st.returning = true;       // keeps the scope through History's attach
      location.hash = "#/";
    }
  }

  // This page's id and its searches' count: the server stops a search
  // overtaken by a newer one from this page, and the page calls the older
  // request off (inflight), so steps nobody waits for while typing don't
  // slow the one they do.
  const SID = Math.random().toString(36).slice(2, 12);
  let inflight = null;

  // keep: the same search again (override, reveal, Back): as many pages as were loaded.
  // A search still running: after "search-busy" the bar under the box and
  // the older results dimmed; after "search-slow" a line, Still searching….
  // Follows the newest search only; any answer ends it.
  let busyT = [], slow = false;
  function busyOff() {
    busyT.forEach(clearTimeout); busyT = [];
    if (!el) return;
    el.busy.hidden = true;
    el.out.classList.remove("sr-stale");
    el.out.removeAttribute("aria-busy");
    if (slow) { slow = false; el.out.querySelector(".sr-slow")?.remove(); }
  }
  function busyOn(token) {
    busyOff();
    busyT = [setTimeout(() => {
      if (!el || token !== st.token) return;
      el.busy.hidden = false;
      el.out.setAttribute("aria-busy", "true");
      if (st.d) el.out.classList.add("sr-stale");
    }, Motion.wait("search-busy")), setTimeout(() => {
      if (!el || token !== st.token) return;
      slow = true;
      if (!st.d) { render(); return; }          // the first search: in place of Searching…
      el.out.insertAdjacentHTML("afterbegin", `<div class="msg sr-slow" role="status">Still searching${DOTS}</div>`);
    }, Motion.wait("search-slow"))];
  }
  // A last word of one or two letters, still being typed: library-wide the
  // server matches it as a whole word only, so "lamp ne" on the way to
  // "lamp needs oil" finds nothing. The dialogue results on screen stay
  // instead of a "No dialogue matches" that the next letter takes back; left
  // there for "short-word", the real answer is drawn.
  const MID_WORD = /\s[\p{L}\p{N}'’]{1,2}$/u;
  const searchedIn = () => JSON.stringify([st.f, st.scope && st.scope.rating_key, st.season, st.ov]);
  let shortT = 0;
  // raw: the box as it was when that search was sent. The next letter is often
  // typed before the answer is in, so the box itself has moved on by then.
  function midWord(d, entries, q, raw) {
    const D = d.dialogue, was = st.d && st.d.dialogue;
    return !!D && !entries.length && !D.hidden.lines && !D.title && !st.scope && MID_WORD.test(raw)
      && !!was && !!(st.entries || []).length && st.dkey !== q && st.din === searchedIn()
      && (q.startsWith(st.dkey) || st.dkey.startsWith(q));
  }

  async function run(keep = false) {
    clearTimeout(shortT);
    syncBack();
    const token = ++st.token, raw = st.q, q = raw.trim();
    if (!active() || q.length < 2) { busyOff(); st.d = null; st.reloading = false; render(); return; }
    st.error = null;
    if (!keep) render();
    busyOn(token);
    const want = keep ? st.pages : 1;
    if (inflight) inflight.abort();
    const ctl = inflight = new AbortController();
    try {
      const d = await api(`/api/search?${params(0)}`, {signal: ctl.signal});
      if (d.stale || token !== st.token) return;          // overtaken (the newer one draws)
      const entries = d.dialogue ? [...d.dialogue.entries] : [];
      let pages = 1;
      while (pages < want && d.dialogue && d.dialogue.next_offset != null) {
        const m = await api(`/api/search?${params(d.dialogue.next_offset)}`, {signal: ctl.signal});
        if (m.stale || token !== st.token) return;
        if (m.dialogue && m.dialogue.partial) d.dialogue.partial = true;
        entries.push(...m.dialogue.entries);
        d.dialogue.next_offset = m.dialogue.next_offset;
        pages++;
      }
      if (token !== st.token) return;
      busyOff();
      if (d.scope && st.scope) Object.assign(st.scope, {title: d.scope.show.title, seasons: d.scope.show.seasons});
      const T = d.dialogue && d.dialogue.title;
      const answer = {d, entries, pages, dkey: q, din: searchedIn()};
      if (!keep && midWord(d, entries, q, raw)) {
        // No Load more meanwhile: its next page would be the new words'.
        Object.assign(st, {...answer, d: {...d, dialogue: {...st.d.dialogue, next_offset: null}}, entries: st.entries});
        shortT = setTimeout(() => {
          if (token !== st.token) return;
          Object.assign(st, answer);
          render();
        }, Motion.wait("short-word"));
      } else Object.assign(st, answer);
      st.held = T && T.where === "start" ? {q: straightKey(q), typed: straightKey(T.typed)} : null;
      st.reloading = false;
      renderPills();
    } catch (e) {
      if (token !== st.token || e.name === "AbortError") return;
      busyOff();
      st.error = e.message;
      st.reloading = false;
      // New words that failed never sit under the old words' results: the
      // error alone. The same words (a reload) keep what they had, with the
      // error after it.
      if (st.dkey !== q) Object.assign(st, {d: null, entries: null, pages: null, dkey: null});
    }
    render();
  }

  async function loadMore() {
    const D = st.d && st.d.dialogue;
    if (!D || D.next_offset == null || st.more) return;
    st.more = true;
    const token = st.token;
    render();
    try {
      const m = await api(`/api/search?${params(D.next_offset)}`);
      if (token !== st.token || m.stale) { st.more = false; return; }
      st.entries.push(...m.dialogue.entries);
      if (m.dialogue.partial) D.partial = true;
      D.next_offset = m.dialogue.next_offset;
      st.pages++;
    } catch (e) {
      if (token === st.token) st.error = e.message;
    }
    st.more = false;
    if (token === st.token) render();
  }

  // ----- drawing -----

  // Pairs: Titles/Dialogue and Movies/Shows (in a show:
  // Episode titles/Dialogue). Both lit = everything, the default. Tapping
  // one = only that one; tapping it again (✕ or not) clears. Redrawn in
  // place when only the states change, so the slide can run.
  const PAIRS = [["titles", "dialogue"], ["movies", "shows"]];
  let pillsKey = "";
  function renderPills() {
    if (!el) return;
    if (!st.pills && !active()) { el.pills.innerHTML = ""; pillsKey = ""; return; }
    const seas = st.scope ? st.scope.seasons || [] : [];
    const key = JSON.stringify([st.scope && st.scope.title, seas]);
    if (key !== pillsKey || !el.pills.querySelector(".sr-pair")) {
      pillsKey = key;
      const pill = (k, label) => `<button type="button" data-f="${k}"><span class="lbl">${label}</span>${XBADGE}</button>`;
      const what = `<span class="sr-pair">${pill("titles", st.scope ? "Episode titles" : "Titles") + pill("dialogue", "Dialogue")}</span>`;
      const where = st.scope
        ? `<button type="button" class="scope" data-unscope="1" aria-pressed="true" aria-label="${esc(st.scope.title)}, search the whole library instead"><span class="lbl">${
            esc(st.scope.title)}</span>${XBADGE.replace(" hidden>", ">")}</button>`
        : `<span class="sr-pair">${pill("movies", "Movies") + pill("shows", "Shows")}</span>`;
      const seasons = seas.length > 1 ? `<div class="sr-pills seasons" role="group" aria-label="Season">${
        [null, ...seas].map(n => `<button type="button" data-season="${n ?? ""}">${
          n == null ? "All seasons" : n === 0 ? "Specials" : n}</button>`).join("")}</div>` : "";
      // The spoiler eye is pinned at the row's end, outside the scrolling
      // pills, so a long show name never pushes it off.
      el.pills.innerHTML = `<div class="sr-row"><div class="sr-pills" role="group" aria-label="Search in">${what}<span class="sep" aria-hidden="true"></span>${
        where}</div><span class="sr-eyewrap" id="srEyeWrap"></span></div>${seasons}`;
    }
    syncPills();
    syncEye();
  }

  // The spoiler eye (by the pills, as a bar in the results is often far down
  // the list): only while lines are hidden or shown by override. Grey, with a
  // grey count of hidden lines: quiet on purpose, so it's there when someone
  // looks for a missing line but doesn't invite a tap. It opens a stepped
  // flow (Show unwatched → tap to reveal / Unhide spoilers).
  // The count stays in every state, so it's clear how many unwatched lines
  // are in the list; count and ring take the state's colour (grey hidden,
  // accent masked, red shown in full). A change sends one pulse out from
  // behind the button in the new state's colour; only a reload still going
  // after it brings the spinner (on a fast one it would only flash).
  const EYE_PING = 600;
  function syncEye() {
    const w = el && el.pills.querySelector("#srEyeWrap");
    if (!w) return;
    const D = st.d && st.f.dialogue && st.d.dialogue, n = D ? D.hidden.lines : 0;
    if (!n) { w.innerHTML = ""; st.eyeOpen = false; return; }
    const lines = plural(n, "line");
    const label = st.ov === 0 ? `${lines} hidden · unwatched` : st.ov === 1 ? `${lines} unwatched · masked` : `${lines} unwatched · shown`;
    // Re-renders mid-pulse carry on where it was (negative delay), not restart.
    const since = st.eyePing ? performance.now() - st.eyePing : Infinity, ping = since < EYE_PING;
    const timing = ping || st.reloading ? ` style="--ping:-${Math.round(Math.min(since, EYE_PING))}ms;--spin:${Math.round(Math.max(0, EYE_PING - since))}ms"` : "";
    w.innerHTML = `<button type="button" class="sr-eye${st.reloading ? " busy" : ""}${ping ? " ping" : ""}${st.ov ? " open" : ""}${st.ov === 1 ? " peek" : st.ov === 2 ? " spoil" : ""}" data-eye="1" aria-label="${esc(label)}"
        aria-expanded="${!!st.eyeOpen}" aria-controls="srEyePop"${timing}>${st.ov ? EYE_OPEN : EYE}<span class="n">${n > 99 ? "99+" : n}</span></button>
      <div class="sr-eyepop bubble scroll" id="srEyePop" role="dialog" aria-label="Spoilers"${st.eyeOpen ? "" : " hidden"}>${hiddenHtml(D)}</div>`;
  }

  // Changing the override searches again; the results dim (and the eye
  // spins) until they're back, so the jump reads as a reload.
  function setOv(v) {
    st.ov = v;
    if (v === 0) st.reveal.clear();
    st.open = null;
    st.eyeOpen = false;
    st.reloading = true;
    st.eyePing = performance.now();
    if (el) { el.out.classList.add("sr-reloading"); syncEye(); }
    HomeScroll.to(0);
    return run(true);
  }

  function syncPills() {
    for (const [a, b] of PAIRS) {
      const A = el.pills.querySelector(`[data-f="${a}"]`), B = el.pills.querySelector(`[data-f="${b}"]`);
      if (!A || !B) continue;
      const only = st.f[a] && !st.f[b] ? A : st.f[b] && !st.f[a] ? B : null;
      const gap = parseFloat(getComputedStyle(A.parentNode).columnGap) || 6;
      for (const [btn, i] of [[A, 0], [B, 1]]) {
        const hidden = !!only && btn !== only, on = !only || btn === only;
        btn.classList.toggle("behind", hidden);
        btn.setAttribute("aria-pressed", String(on));
        btn.querySelector(".x").hidden = btn !== only;
        btn.tabIndex = hidden ? -1 : 0;
        if (hidden) btn.setAttribute("aria-hidden", "true"); else btn.removeAttribute("aria-hidden");
        const lbl = btn.querySelector(".lbl").textContent;
        btn.setAttribute("aria-label", btn === only ? `${lbl} only, show all` : lbl);
        // Behind the active pill: its own space collapses (margin) and it moves
        // under (transform), as wide as the active one and peeking out a few
        // pixels down and right, so the stack reads as "something's under
        // here".
        // Width animates too, between explicit pixel values (auto can't
        // animate): margin, width and slide then add up at every frame, so
        // the neighbour moves straight to its place instead of jumping past
        // it first (Dialogue's X would fly left, Dialogue being wider).
        // Coming out, the pill stays underneath (.unstacking) until it has
        // landed, or the later pill in the pair paints on top mid-slide.
        // Moved with left/top, not a transform: the margin closing its space
        // and the slide undoing it must run in the same frames. A transform
        // runs on the GPU and a margin on the main thread; when the search
        // re-runs after the tap they drift and the pill jitters.
        const other = i === 0 ? B : A, PX = 5, PY = 4, was = btn.dataset.behind === "1";
        const un = btn.classList.contains("unstacking");
        if (!hidden) {
          btn.style.margin = ""; btn.style.left = "0px"; btn.style.top = "0px";
          if (was) {
            btn.style.width = `${btn._nat || btn.offsetWidth}px`;
            btn.classList.add("unstacking");
            clearTimeout(btn._ust);
            btn._ust = setTimeout(() => { btn.classList.remove("unstacking"); btn.style.width = ""; },
                                  Motion.ms("base") + 40);
          } else if (!un) {
            btn.style.width = "";
            btn._nat = btn.offsetWidth;
          }
          btn.dataset.behind = "0";
          continue;
        }
        clearTimeout(btn._ust);
        btn.classList.remove("unstacking");
        // Mid-unstack the measured width is part-way; the cached one is the real one.
        if (!was) { if (!un || !btn._nat) btn._nat = btn.offsetWidth; btn.style.width = `${btn.offsetWidth}px`; void btn.offsetWidth; }
        btn.dataset.behind = "1";
        const ow = other._nat || other.offsetWidth;
        btn.style.width = `${ow}px`;
        const w = ow + gap;
        btn.style.top = `${PY}px`;
        if (i === 0) { btn.style.margin = `0 0 0 ${-w}px`; btn.style.left = `${w + PX}px`; }
        else { btn.style.margin = `0 ${-w}px 0 0`; btn.style.left = `${-w + PX}px`; }
      }
    }
    el.pills.querySelectorAll("[data-season]").forEach(b =>
      b.setAttribute("aria-pressed", String(st.season === (b.dataset.season === "" ? null : Number(b.dataset.season)))));
  }

  // The title's X: search the whole query, library-wide; the outline stays
  // off while those words are still typed.
  function untitle() {
    const T = titlePill();
    if (!T) return;
    st.noTitle = qKey(T.typed);
    st.open = null; st.expanded.clear(); st.collapsed.clear();
    syncMark();
    run();
  }

  // The outline over the title's words in the box: measured from the text
  // (canvas, the input's own font), so it follows typing and the box
  // scrolling sideways. Hidden while the words typed no longer match the
  // ones the results were for.
  let measureCtx = null;
  function syncMark() {
    if (!el || !el.tmark) return;
    const T = titlePill(), input = el.input;
    const hide = () => { el.tmark.hidden = true; el.tmarkX.hidden = true; };
    if (!T || !st.f.dialogue) return hide();
    const v = input.value, toks = [...v.matchAll(/\S+/g)], n = T.typed.split(/\s+/).length;
    if (toks.length <= n) return hide();
    const pick = T.where === "end" ? toks.slice(-n) : toks.slice(0, n);
    const norm = x => x.replace(/[\u2018\u2019\u2032]/g, "'").toLowerCase();
    if (norm(pick.map(t => t[0]).join(" ")) !== norm(T.typed)) return hide();
    const a = pick[0].index, b = pick[n - 1].index + pick[n - 1][0].length;
    const cs = getComputedStyle(input);
    measureCtx = measureCtx || document.createElement("canvas").getContext("2d");
    measureCtx.font = `${cs.fontStyle} ${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
    const w = x => measureCtx.measureText(x).width;
    const padL = parseFloat(cs.paddingLeft) + parseFloat(cs.borderLeftWidth);
    const innerL = input.offsetLeft + padL, innerR = input.offsetLeft + input.offsetWidth - parseFloat(cs.paddingRight);
    let left = innerL + w(v.slice(0, a)) - input.scrollLeft - 4, right = innerL + w(v.slice(0, b)) - input.scrollLeft + 4;
    left = Math.max(left, innerL - 6); right = Math.min(right, innerR);
    if (right - left < 12) return hide();
    const top = input.offsetTop + 6, height = input.offsetHeight - 12;
    Object.assign(el.tmark.style, {left: `${left}px`, top: `${top}px`, width: `${right - left}px`, height: `${height}px`});
    el.tmark.hidden = false;
    el.tmarkX.hidden = false;           // top-left corner, clear of the words typed after the title
    Object.assign(el.tmarkX.style, {left: `${left - 8}px`, top: `${top - 10}px`});
    el.tmarkX.setAttribute("aria-label", `${T.label}${T.count > 1 ? `, ${T.count} titles` : ""}: search the whole library instead`);
  }

  // The title pill the last results lit, if any (only without a show scope).
  function titlePill() {
    return !st.scope && !st.noTitle && st.d && st.d.dialogue && st.d.dialogue.title || null;
  }

  // A single letter sitting in the box a while ("one-letter"): a note fades in
  // (Motion "note-in"), gone the moment the text changes.
  let oneT = null;
  function oneLetter() {
    clearTimeout(oneT);
    oneT = setTimeout(() => {
      if (!el || st.q.trim().length !== 1) return;
      el.out.innerHTML = `<div class="msg sr-one">Two or more letters to search.</div>`;
    }, Motion.wait("one-letter"));   // 1.5 s is too soon, 5 s too long
  }
  function render() {
    if (!el) return;
    clearTimeout(oneT);
    $app.classList.toggle("searching", active());
    // A cleared box drops the outline and the eye too: otherwise backspacing
    // to empty leaves the eye from the last results until it's tapped.
    if (!active()) { el.out.innerHTML = ""; syncEye(); syncMark(); return; }
    const q = st.q.trim();
    let h;
    if (!q) h = `<div class="msg">Type to search ${esc(st.scope.title)}.</div>`;
    // One letter: nothing, as no one searches for one (a prompt to keep
    // typing reads as an order); left there a moment, a quiet note.
    else if (q.length < 2) { h = ""; oneLetter(); }
    else if (!st.d) h = st.error ? `<div class="msg err">${esc(st.error)}</div>` : slow ? "" : `<div class="msg">Searching${DOTS}</div>`;
    else {
      const both = st.f.titles && st.f.dialogue;
      h = coverageHtml() + (st.f.titles ? titlesHtml(both) : "")
        + (shortDlg() ? `${both ? `<div class="section-label">Dialogue</div>` : ""}<div class="msg sr-short">Three or more letters to search dialogue.</div>`
          : st.f.dialogue ? dialogueHtml(both) : "")
        + (st.error ? `<div class="msg err">${esc(st.error)}</div>` : "");
    }
    // A search still running past "search-slow" keeps its line over a redraw.
    el.out.innerHTML = (slow ? `<div class="msg sr-slow" role="status">Still searching${DOTS}</div>` : "") + h;
    el.out.classList.toggle("sr-reloading", !!st.reloading);
    syncEye();
    syncMark();
    el.out.querySelectorAll("img[data-part]").forEach(img => img.addEventListener("error", () => {
      noThumb.add(img.dataset.part);
      img.src = img.dataset.fallback;
    }, {once: true}));
    observeMore();
    loadTitleStatus();
  }

  function observeMore() {
    if (observer) { observer.disconnect(); observer = null; }
    const more = document.getElementById("srMore");
    if (!more || !("IntersectionObserver" in window)) return;
    observer = new IntersectionObserver(es => { if (es.some(x => x.isIntersecting)) loadMore(); }, {root: $app.classList.contains("home") ? $app : null, rootMargin: "1500px"});   // home: main is the box that scrolls; 1500 px early, as History (a fling outruns 400)
    observer.observe(more);
  }

  // Shown while the index doesn't cover everything: results are partial.
  function coverageHtml() {
    const c = st.f.dialogue && st.d.dialogue && st.d.dialogue.coverage;
    if (!c) return "";                                      // only sent while the index has files queued
    if (c.left) return `<div class="sr-building">Dialogue index · ${plural(c.left, "file")} left to read · results so far</div>`;
    if (!c.total || c.read >= c.total) return "";
    return `<div class="sr-building">Dialogue index · ${c.read.toLocaleString()} of ${plural(c.total, "file")} · results so far</div>`;
  }

  // Links out of search carry from=search, so Back there reads ‹ Search.
  const titleHref = r => (r.type === "season" ? `#/show/${r.rating_key}/${r.season}`
    : r.type === "show" ? `#/show/${r.rating_key}` : `#/clip/lib/${r.rating_key}`) + "?from=search";
  // A title row: shows and movies (and episodes in a show search) get a ⋯
  // (open, Mark as seen) and a status after the label, filled in once
  // /api/search/title-status answers.
  const titleMenu = r => ["show", "movie", "episode"].includes(r.type);
  const titleRow = (r, jump = false) => `
    <a class="row trow${jump ? " now" : ""}" href="${titleHref(r)}" data-trk="${esc(r.rating_key)}">
      <img class="poster" src="${esc(r.poster)}" alt="" loading="lazy">
      <div class="meta">
        <div class="t">${esc(r.title)}</div>
        <div class="l">${epLabel(r.label, r.type === "episode" && !!r.hidden)}</div>
        <div class="l ts">${titleStatus(r.rating_key)}</div>
        ${jump ? `<div class="w">${r.type === "season" ? "Season match" : "Episode match"}</div>` : ""}
      </div>
      ${titleMenu(r) ? `<button type="button" class="sr-menu-btn" data-tmenu="${esc(r.rating_key)}" aria-label="More for ${esc(r.title)}">${DOTS3}</button>` : ""}
    </a>`;
  // "12 of 20 watched · Dialogue in 14 of 20" on a line of its own; "" until it's known.
  const tKey = rk => `${Settings.get("dlgLang") || "eng"}:${rk}`;
  function titleStatus(rk) {
    const x = tstat.get(tKey(rk)), s = x && x.s;
    if (!s) return "";
    const out = [];
    if (s.kind === "show") {
      out.push(s.watched ? "Watched" : s.episodes && s.watched_n >= s.episodes ? "Marked seen"
        : s.watched_n ? `${s.watched_n} of ${s.episodes} watched` : "Not watched");
      if (s.dialogue_of && s.dialogue_n < s.dialogue_of)
        out.push(s.dialogue_n ? `Dialogue in ${s.dialogue_n} of ${s.dialogue_of}` : s.read_n ? "No dialogue" : "Dialogue not read");
    } else {
      out.push(s.watched ? "Watched" : s.seen ? "Marked seen" : "Not watched");
      if (s.dialogue !== "full") out.push(s.dialogue === "none" ? "No dialogue" : "Dialogue not read");
    }
    return out.map(esc).join(" · ");
  }
  // Ask for the rows on screen whose status isn't known (or is a minute old).
  async function loadTitleStatus() {
    const T = st.d && st.d.titles;
    if (!T || !el) return;
    const all = [...(T.jump ? [T.jump] : []), ...T.rows];          // as titlesHtml shows them
    const rows = (st.titlesAll ? all : all.slice(0, 3)).filter(titleMenu);
    const now = Date.now();
    const need = rows.map(r => String(r.rating_key))
      .filter(k => !tpend.has(tKey(k)) && !(tstat.has(tKey(k)) && now - tstat.get(tKey(k)).t < 60000)).slice(0, 30);
    if (!need.length) return;
    const lang = Settings.get("dlgLang") || "eng", key = k => `${lang}:${k}`;
    need.forEach(k => tpend.add(key(k)));
    let rowsGot = {};
    try {
      const d = await api(`/api/search/title-status?${new URLSearchParams({keys: need.join(","), lang})}`);
      rowsGot = d.rows || {};
    } catch { /* kept as unknown for the minute too, so a failing call isn't repeated on every redraw */ }
    finally { need.forEach(k => tpend.delete(key(k))); }
    for (const k of need) tstat.set(key(k), {t: Date.now(), s: rowsGot[k] || null});
    if (!el) return;
    for (const k of need) {
      const n = el.out.querySelector(`[data-trk="${CSS.escape(k)}"] .ts`);
      if (n) n.innerHTML = titleStatus(k);
    }
  }
  function titleMenuOpen(rk) {
    const T = st.d && st.d.titles;
    const r = T && [...(T.jump ? [T.jump] : []), ...T.rows].find(x => String(x.rating_key) === String(rk));
    if (!r) return;
    const x = tstat.get(tKey(rk)), s = x && x.s, k = String(rk);
    const again = () => { tstat.delete(tKey(k)); run(true); };
    const common = {title: r.title, sub: r.label, server: st.d && st.d.server,
                    onNav: a => { if (a.getAttribute("href").startsWith("#/")) st.returning = true; }, onChange: again};
    if (r.type === "show")
      SeenSheet.open({...common, nav: [{href: titleHref(r), label: "Open show"}], actions: indexNext(k), kind: "show", show_key: k,
                      watched: !!(s && s.watched)});
    else if (r.type === "movie")
      SeenSheet.open({...common, nav: [{href: titleHref(r), label: "Open movie"}], actions: indexNext(k), kind: "movie", rk: k,
                      watched: !!(s && s.watched)});
    else
      SeenSheet.open({...common, actions: indexNext(k), title: r.title, sub: r.hidden ? r.label.split(" · ")[0] : r.label,
                      nav: [{href: titleHref(r), label: "Open episode"}], kind: "episode", rk: k, show_key: r.show_key,
                      season_key: r.season_key, season: r.season, index: r.index, watched: !!(s && s.watched)});
  }

  function titlesHtml(both) {
    const T = st.d.titles;
    if (!T) return "";
    const rows = [...(T.jump ? [titleRow(T.jump, true)] : []), ...T.rows.map(r => titleRow(r))];
    if (!rows.length) return both ? "" : `<div class="msg">No titles match “${esc(st.q.trim())}”.</div>`;
    const shown = st.titlesAll ? rows : rows.slice(0, 3), rest = rows.length - shown.length;
    return (both ? `<div class="section-label">${st.scope ? "Episodes" : "Titles"}</div>` : "") + shown.join("")
      + (rest > 0 ? `<button type="button" class="sr-more-titles" data-act="titles-all">${plural(rest, "more title")}</button>` : "");
  }

  function dialogueHtml(both) {
    const D = st.d.dialogue;
    if (!D) return "";
    const label = both ? `<div class="section-label">Dialogue</div>` : "";
    const TP = titlePill();
    const where = st.scope ? (st.season != null ? `${st.scope.title} · ${seasonName(st.season)}` : st.scope.title)
      : TP ? TP.label : st.f.movies && st.f.shows ? "the library" : st.f.movies ? "Movies" : "Shows";
    if (!st.entries.length) {
      const wider = st.scope ? `<button type="button" class="linkbtn" data-unscope="1">Search the library</button>`
        : !(st.f.movies && st.f.shows) ? `<button type="button" class="linkbtn" data-allmedia="1">Search movies and shows</button>` : "";
      const none = D.hidden.lines ? `No watched lines match in ${esc(where)}.` : `No dialogue matches “${esc(st.q.trim())}” in ${esc(where)}.`;
      return `${label}${fixedHtml(D)}<div class="msg">${none} ${wider}</div>${hiddenHtml(D)}`;
    }
    const {lines, episodes, movies} = D.total;
    // Partial: counted so far, details for the rest still coming: "120+ lines".
    const more = D.partial ? "+" : "";
    const many = (n, w) => more ? `${n.toLocaleString()}+ ${w}s` : plural(n, w);
    const parts = [`<b>${lines.toLocaleString()}${more}</b> line${lines === 1 && !more ? "" : "s"}`];
    if (episodes) parts.push(many(episodes, "episode"));
    if (movies) parts.push(many(movies, "movie"));
    // A title typed with the line: say where the search is.
    if (TP) parts.unshift(`<span class="sr-in">In <b>${esc(TP.label)}</b>${TP.count > 1 ? ` · ${plural(TP.count, "title")}` : ""}</span>`);
    let h = `${label}${fixedHtml(D)}${lines ? `<div class="sr-sum">${parts.join(" · ")}</div>` : ""}`;
    // Best lines first everywhere, a show search too (not episode order).
    st.entries.forEach(en => {
      if (en.type === "show") { h += showboxHtml(en); return; }
      h += itemHtml(en.item, !!st.scope || !!(TP && TP.kind === "show"));
    });
    if (D.next_offset != null) h += `<button class="btn" id="srMore" type="button" data-act="more">${st.more ? `Loading${DOTS}` : "Load more"}</button>`;
    return h;
  }

  // A word that found nothing, swapped for the library's closest word: said
  // once, above the results.
  function fixedHtml(D) {
    const C = D.corrected || [];
    if (!C.length) return "";
    const typed = C.map(c => `“${esc(c.from)}”`).join(", "), used = C.map(c => `“${esc(c.to)}”`).join(", ");
    return `<div class="sr-fixed">No lines with ${typed} · showing <b>${used}</b></div>`;
  }

  // What's left out, so an empty list never looks broken. The way back
  // (Hide) is orange and on the right; the way out is grey.
  function hiddenHtml(D) {
    const n = D.hidden.lines;
    if (!n) return "";
    const lines = plural(n, "line");
    if (st.ov === 0) return `<div class="sr-hidden">${EYE}<span class="txt">${lines} hidden · unwatched</span>
      <button type="button" class="linkbtn quiet" data-ov="1">Show unwatched</button></div>`;
    if (st.ov === 1) return `<div class="sr-hidden">${EYE}<span class="txt">${lines} unwatched · masked · tap one to reveal</span>
      <button type="button" class="linkbtn quiet" data-ov="2">Unhide spoilers</button><button type="button" class="linkbtn" data-ov="0">Hide</button></div>`;
    return `<div class="sr-hidden">${EYE}<span class="txt">${lines} unwatched · shown</span>
      <button type="button" class="linkbtn" data-ov="0">Hide unwatched</button></div>`;
  }

  function showboxHtml(en) {
    const shut = st.collapsed.has(en.show_key);
    return `<div class="sr-showbox"><button type="button" class="sr-showbox-h" data-collapse="${esc(en.show_key)}" aria-expanded="${!shut}">
        <span>${esc(en.show)}</span><span class="cnt">${plural(en.count, "episode")}</span></button>
      ${shut ? "" : en.items.map(it => itemHtml(it, true)).join("") + (en.more > 0
        ? `<button type="button" class="sr-more-in" data-scopeto="${esc(en.show_key)}" data-title="${esc(en.show)}">${
            en.more} more in ${esc(en.show)} <span aria-hidden="true">›</span></button>` : "")}</div>`;
  }

  // inShow: inside a show's outline (or a show search), the episode leads.
  function itemHtml(it, inShow) {
    const ep = it.kind === "episode";
    const name = ep ? (inShow ? (it.title ?? it.code) : it.show) : it.show;
    const sub = ep ? (inShow ? it.code : (it.title != null ? `${it.code} · ${it.title}` : it.code))
      : [it.year, "Movie"].filter(Boolean).join(" · ");
    const tag = it.unwatched ? `<span class="sr-tag">Unwatched</span>` : it.seen && !it.watched ? `<span class="sr-tag seen">Marked seen</span>` : "";
    const part = it.part_id != null && !noThumb.has(String(it.part_id)) ? String(it.part_id) : null;
    // The thumbnail is the frame the Clip screen's pane opens on for the first
    // line shown, so the same picture carries over (one a few seconds off would
    // flash from one frame to the next on opening).
    const l0 = (it.lines || []).find(x => !x.masked);
    const tt = l0 ? paneThumbT(l0.run ? l0.run[0] : l0.s, l0.pe) : it.thumb_t;
    const img = part ? `<img src="/api/thumb/${part}/${tt}" data-part="${part}" data-fallback="${esc(it.poster)}" alt="" loading="lazy">`
      : `<img src="${esc(it.poster)}" alt="" loading="lazy">`;
    const inner = `<span class="sr-thumb">${img}<span class="tc">${shortTime(it.t)}</span></span>
        <span class="sr-meta"><span class="t">${esc(name)}${tag}</span><span class="l">${esc(sub)}</span></span>
        <button type="button" class="sr-menu-btn" data-menu="${esc(it.rating_key)}" aria-label="More for ${esc(it.masked ? sub : name)}">${DOTS3}</button>`;
    const head = it.masked
      ? `<div class="sr-ih" role="button" tabindex="0" data-reveal="${esc(it.rating_key)}">${inner}</div>`
      : `<a class="sr-ih" href="${clipHref(it)}">${inner}</a>`;
    const limit = st.expanded.has(it.rating_key) ? it.lines.length : 2, rest = it.lines.length - limit;
    return `<section class="sr-item" aria-label="${esc(it.masked ? "Unwatched result" : name)}">${head}
      <ol class="sr-lines">${it.lines.slice(0, limit).map(l => lineHtml(it, l)).join("")}</ol>
      ${rest > 0 ? `<button type="button" class="sr-morelines" data-expand="${esc(it.rating_key)}">${plural(rest, "more line")} in this ${
        ep ? "episode" : "movie"} <span aria-hidden="true">›</span></button>` : ""}</section>`;
  }

  function lineHtml(it, l) {
    const tm = `<time>${shortTime(l.s)}</time>`;
    if (l.masked) return `<li><button type="button" class="sr-line" data-reveal="${esc(it.rating_key)}">${tm}<span class="tx">
        <span class="sr-bars" aria-label="Hidden line"><i style="width:84px"></i><i style="width:46px"></i><i style="width:64px"></i></span>
        <span class="sr-hint">Unwatched · tap to reveal</span></span></button></li>`;
    const tag = (l.script_name || SCRIPT[l.script] ? `<span class="sr-tag">${esc(l.script_name || SCRIPT[l.script])}</span>` : "")
      + (l.close ? `<span class="sr-tag">Close match</span>` : "");
    const note = l.past_stop ? `<span class="sr-hint">Past where you stopped</span>` : "";
    return `<li><a class="sr-line" href="${clipHref(it, l)}">${tm}<span class="tx">${highlight(l.t, l.m)}${tag}${note}${versHtml(it, l)}</span></a></li>`;
  }
  // A hit is a moment, not a line: a pill per version that has it, the one
  // that matched outlined, voices with no text dashed; another version's
  // wording under the line with its own pills. A pill (or that wording)
  // opens the clip in its voices; the row opens in the one that matched.
  function versHtml(it, l) {
    if (!l.versions) return "";
    const pill = v => `<span class="sr-ver${v.hit ? " hit" : ""}${v.none ? " none" : ""}" data-href="${esc(clipHref(it, l, v.pos))}">${
      esc(v.tag)}${v.none ? " · no text" : ""}</span>`;
    const pills = vs => `<span class="sr-vers">${vs.map(pill).join("")}</span>`;
    return pills(l.versions) + (l.alts || []).map(a => `<span class="sr-alt" data-href="${esc(clipHref(it, l, a.versions[0].pos))}">${
      highlight(a.t)}</span>${pills(a.versions)}`).join("");
  }

  // Tapping a line (or the item's header, for its first visible line) opens
  // the Clip screen with that line set as the clip (no in-between step). A
  // result with no visible line opens the plain Clip screen.
  function clipHref(it, l, audio) {
    l = l || (it.lines || []).find(x => !x.masked);
    if (audio == null && l) audio = l.audio;
    const base = `#/clip/lib/${esc(it.rating_key)}`;
    // A phrase over neighbouring lines (l.run) clips all of them. pe / ns:
    // the neighbouring dialogue, so the Clip screen opens on the cut it will
    // settle on (no frame or length change when its lines come in).
    const nb = l ? (l.pe != null ? `&pe=${l.pe}` : "") + (l.ns != null ? `&ns=${l.ns}` : "") : "";
    const au = audio != null ? `&audio=${audio}` : "";
    return l ? `${base}?at=${l.run ? `${l.run[0]}-${l.run[1]}` : `${l.s}-${l.e}`}${nb}${au}&from=search` : `${base}?from=search`;
  }

  // Every match marked: the phrase and each word (merged where they overlap).
  // Whole words only (like the search): a mark must start a word and end
  // one, except one ending in the word maybe still being typed (D.prefix),
  // which may stop inside a word. extra: a close match's own words.
  function highlight(text, extra) {
    const ranges = [], D = st.d.dialogue || {}, pre = D.prefix || "";
    const isW = c => !!c && /[\p{L}\p{N}]/u.test(c);
    const lastWord = m => normText(m, true).n.split(" ").pop();
    const marks = [...(D.marks || []).map(m => [m, !!pre && lastWord(m) === pre]),
                   ...(extra || []).map(m => [m, false])];
    for (const [m, open] of marks) ranges.push(...findIn(text, m).filter(([a, b]) => !isW(text[a - 1]) && (open || !isW(text[b]))));
    ranges.sort((a, b) => a[0] - b[0]);
    const merged = [];
    for (const r of ranges) {
      const last = merged[merged.length - 1];
      if (last && r[0] <= last[1]) last[1] = Math.max(last[1], r[1]); else merged.push([...r]);
    }
    return markMatches(text, merged);
  }

  // ⋯ on a result: Go to show, Go to Season N, Open episode (or Open movie),
  // then Mark as seen unless Plex/Tautulli already has it watched (SeenSheet).
  function menu(rk) {
    const it = findItem(rk);
    if (!it) return;
    const ep = it.kind === "episode";
    const nav = ep ? [{href: `#/show/${it.show_key}?from=search`, label: "Go to show"},
                      {href: `#/show/${it.show_key}/${it.season}?from=search`, label: `Go to ${seasonName(it.season)}`},
                      {href: clipHref(it), label: "Open episode"}]
      : [{href: clipHref(it), label: "Open movie"}];
    SeenSheet.open({
      title: it.show, sub: ep ? (it.title != null ? `${it.code} · ${it.title}` : it.code) : [it.year, "Movie"].filter(Boolean).join(" · "),
      nav, actions: indexNext(it.rating_key), kind: ep ? "episode" : "movie", rk: String(it.rating_key), show_key: ep ? it.show_key : null,
      season_key: ep ? it.season_key : null, season: it.season, index: it.episode, watched: !!it.watched,
      server: st.d && st.d.server,
      onNav: a => { if (a.getAttribute("href").startsWith("#/")) st.returning = true; },
      onChange: () => run(true)});
  }
  function closeSheet() { SeenSheet.close(); }

  // The Clip screen's first pane picture for a result link (its ?at= start).
  function paneSrc(it, a) {
    const h = a.getAttribute("href") || "", m = h.match(/[?&]at=([\d.]+)-/), pe = h.match(/[?&]pe=([\d.]+)/);
    return m ? `/api/thumb/${it.part_id}/${paneThumbT(Number(m[1]), pe ? Number(pe[1]) : null)}` : null;
  }
  // Fetched as a finger comes down on a result, so it's usually in by the
  // time the tap opens the Clip screen.
  const preload = new Map();
  function prefetch(e) {
    const a = e.target.closest && e.target.closest(".sr-item a[href^='#/clip/lib/']");
    if (!a) return;
    const sec = a.closest(".sr-item"), it = findItem((sec.querySelector("[data-menu]") || {dataset: {}}).dataset.menu);
    const src = it && it.part_id != null && sec.querySelector(".sr-thumb img[data-part]") ? paneSrc(it, a) : null;
    if (!src || preload.has(src)) return;
    if (preload.size > 20) preload.clear();
    const img = new Image();
    img.src = src;
    preload.set(src, img);
  }
  function findItem(rk) {
    for (const en of st.entries) for (const it of en.type === "show" ? en.items : [en.item]) if (String(it.rating_key) === String(rk)) return it;
    return null;
  }

  function onPill(e) {
    const b = e.target.closest("button");
    if (!b) return;
    const d = b.dataset;
    if (d.eye) { st.eyeOpen = !st.eyeOpen; syncEye(); return; }
    if (d.ov) { setOv(Number(d.ov)); return; }
    if (d.f) {
      // Both lit: tapping one keeps only that one. The one lit alone: tapping
      // it (✕ or not) clears back to both. The pill behind can't be tapped.
      const other = {titles: "dialogue", dialogue: "titles", movies: "shows", shows: "movies"}[d.f];
      if (!st.f[d.f]) return;
      if (st.f[other]) st.f[other] = false; else st.f[other] = true;
    } else if (d.unscope) {
      st.scope = null; st.season = null;
      el.input.placeholder = placeholder();
    } else if (d.season != null) {
      st.season = d.season === "" ? null : Number(d.season);
    } else return;
    st.open = null;
    renderPills();
    run();
  }

  function onClick(e) {
    const mb = e.target.closest(".sr-menu-btn");
    if (mb) { e.preventDefault(); e.stopPropagation(); return mb.dataset.tmenu ? titleMenuOpen(mb.dataset.tmenu) : menu(mb.dataset.menu); }
    const a = e.target.closest("a");
    const ver = a && e.target.closest("[data-href]");
    if (ver && e.button === 0 && !e.ctrlKey && !e.metaKey && !e.shiftKey) {
      // A version's pill or wording: the same moment in those voices.
      e.preventDefault();
      st.returning = true;
      location.hash = ver.dataset.href;
      return;
    }
    if (a) {
      const href = a.getAttribute("href") || "";
      if (href.startsWith("#/")) st.returning = true;
      return;
    }
    const b = e.target.closest("button, [data-reveal]");
    if (!b) return;
    const d = b.dataset;
    if (d.act === "titles-all") { st.titlesAll = true; return render(); }
    if (d.act === "more") return loadMore();
    if (d.ov) return setOv(Number(d.ov));
    if (d.reveal) { st.reveal.add(d.reveal); return run(true); }
    if (d.expand) { st.expanded.add(d.expand); return render(); }
    if (d.collapse) { st.collapsed.has(d.collapse) ? st.collapsed.delete(d.collapse) : st.collapsed.add(d.collapse); return render(); }
    if (d.scopeto) return scopeTo({rating_key: d.scopeto, title: d.title}, d.q);
    if (d.unscope) { st.scope = null; st.season = null; el.input.placeholder = placeholder(); renderPills(); return run(); }
    if (d.allmedia) { st.f.movies = st.f.shows = true; renderPills(); return run(); }
  }

  // A search is still set (so History opens on its results): Settings' Back reads ‹ Search.
  return {attach, scopeTo, get active() { return active(); }};
})();

export {
  Search, SeenSheet
};
