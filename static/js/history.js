// Media Clips: History: the home screen's recent plays, Now playing and Recent clips.

import {Search} from "./search.js";   // load order
import {$app, esc, known} from "./core.js";
import {accountButton, wireAccountButton} from "./account.js";
import {api, fmtLeft, fmtWhen, heading, rowId, Settings, shortTime} from "./util.js";
import {DOTS, GEAR_SVG, Motion} from "./shared.js";

// ---------- History and search: their own scroll box ----------
// While History is on screen, main is the box that scrolls and the page
// doesn't (see main.home): a scrolling page pans under the search bar with
// the keyboard up, and the bar jitters. The keyboard's height, taken when it
// opens or closes (never while scrolling), pads the bottom so the last
// results can come up above it.
// Also the Done screen's and the Clip screen's: on("donebox"),
// on("clipbox"), each with its own column.
const HomeScroll = (() => {
  let onVV = null, cls = "home";
  function kb() {
    const h = window.visualViewport ? Math.max(0, Math.round(innerHeight - visualViewport.height)) : 0;
    const up = h > innerHeight * .15 && !(visualViewport.scale > 1.05);   // a pinch-zoom isn't the keyboard
    document.documentElement.classList.toggle("kbup", up);
    $app.style.setProperty("--kb", up ? `${h}px` : "0px");
  }
  function on(c = "home") {
    if (cls !== c) $app.classList.remove(cls);
    cls = c;
    document.documentElement.classList.add("homefix");
    $app.classList.add(cls);
    window.scrollTo(0, 0);
    if (window.visualViewport && !onVV) { onVV = kb; visualViewport.addEventListener("resize", onVV); }
    kb();
    // Keys (Page Down, Space, arrows) scroll what has focus, else the page,
    // which doesn't scroll here: main takes the focus when nothing has it.
    $app.tabIndex = -1;
    requestAnimationFrame(() => { if (document.activeElement === document.body && $app.classList.contains(cls)) $app.focus({preventScroll: true}); });
  }
  function off() {
    if (onVV) { visualViewport.removeEventListener("resize", onVV); onVV = null; }
    document.documentElement.classList.remove("homefix", "kbup");
    $app.classList.remove(cls);
    $app.removeAttribute("tabindex");
    $app.style.removeProperty("--kb");
    $app.scrollTop = 0;
  }
  const to = y => { $app.scrollTop = y; };
  // Pull to refresh (Chrome's own only pulls a page scrolled to its top,
  // and the page doesn't scroll here). A pull down from the top of the box:
  // a circle follows the finger, and past the mark letting go reloads the
  // whole app, as Chrome's does (which also picks up a new build). Touch
  // only; not with the keyboard up.
  const PTR_MARK = 80, PTR_MAX = 120;
  let ptr = null, ptrEl = null;
  function ptrDot() {
    if (!ptrEl) {
      ptrEl = document.createElement("div");
      ptrEl.className = "ptr";
      ptrEl.setAttribute("aria-hidden", "true");
      ptrEl.innerHTML = `<svg viewBox="0 0 24 24" width="22" height="22"><path d="M20 12a8 8 0 1 1-2.34-5.66M20 4v5h-5" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
      document.body.appendChild(ptrEl);
    }
    return ptrEl;
  }
  function ptrShow(d) {
    const e = ptrDot(), k = Math.min(1, d / PTR_MARK);
    e.style.transform = `translate(-50%, ${Math.round(d * .9 - 48)}px) rotate(${Math.round(k * 270)}deg)`;
    e.style.opacity = String(Math.min(1, d / 40));
    e.classList.toggle("go", d >= PTR_MARK);
  }
  function ptrHide() {
    if (!ptrEl) return;
    ptrEl.classList.add("back");
    ptrEl.style.transform = "translate(-50%, -48px)";
    ptrEl.style.opacity = "0";
    setTimeout(() => ptrEl && ptrEl.classList.remove("back"), Motion.ms("move"));
  }
  $app.addEventListener("touchstart", e => {
    if (!$app.classList.contains("home") || e.touches.length !== 1 || $app.scrollTop > 0
        || document.documentElement.classList.contains("kbup") || e.target.closest("input, textarea, select, [contenteditable], .sheet, dialog, .acct-menu")) { ptr = null; return; }
    ptr = {y0: e.touches[0].clientY, x0: e.touches[0].clientX, d: 0, on: false};
  }, {passive: true});
  $app.addEventListener("touchmove", e => {
    if (!ptr) return;
    const dy = e.touches[0].clientY - ptr.y0, dx = e.touches[0].clientX - ptr.x0;
    if (!ptr.on) {
      if (dy < 10 || Math.abs(dx) > dy || $app.scrollTop > 0) { if (dy < -4 || Math.abs(dx) > 12) ptr = null; return; }
      ptr.on = true;
    }
    ptr.d = Math.min(PTR_MAX, Math.max(0, (dy - 10) * .55));
    ptrShow(ptr.d);
  }, {passive: true});
  const ptrEnd = () => {
    const p = ptr;
    ptr = null;
    if (!p || !p.on) return;
    if (p.d >= PTR_MARK) {
      ptrEl.classList.add("spin");
      ptrEl.style.transform = `translate(-50%, ${Math.round(PTR_MARK * .9 - 48)}px)`;
      setTimeout(() => location.reload(), 150);
    } else ptrHide();
  };
  $app.addEventListener("touchend", ptrEnd);
  $app.addEventListener("touchcancel", () => { ptr = null; ptrHide(); });
  return {on, off, to};
})();

// ---------- History screen ----------

const History = (() => {
  // Kept across visits so Back from a Clip screen returns to the same list and scroll spot.
  const st = {loaded: false, loading: false, error: null, rows: [], seen: new Set(), shown: new Map(),
              next: null, search: "", kind: "",
              now: [], nowJson: "", nowError: null, recent: [], recentJson: "", recentError: null, scrollY: 0, token: 0};
  let timer = null, debounce = null;

  function show() {
    $app.innerHTML = `
      <div class="bar">
        <div class="titlebar"><h1>${esc(heading())}</h1><div class="tb-actions">${accountButton()}
          <a class="iconbtn" id="gear" href="#/settings" aria-label="Settings">${GEAR_SVG}</a>
        </div></div>
        <div class="searchbox">
          <input id="q" class="search" type="search" placeholder="Search titles and dialogue"
                 autocomplete="off" enterkeyhint="search" spellcheck="false">
          <button class="search-x" id="qClear" type="button" aria-label="Clear search" hidden>
            <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"
              stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/></svg></button>
        </div>
        <div id="pills"></div>
      </div>
      <div id="srch"></div>
      <div id="now"></div>
      <div id="recent"></div>
      <div id="hist"></div>`;
    HomeScroll.on();
    wireAccountButton();
    // The one search box (titles and dialogue): Search owns it. While it's
    // in use the home sections step aside (the .searching class).
    const detachSearch = Search.attach(document.getElementById("q"), document.getElementById("qClear"),
                                       document.getElementById("pills"), document.getElementById("srch"));
    st.prev = null;                      // a switch left mid-way: nothing on screen to move from
    renderNow();
    st.recentJson = "";                  // a fresh #recent: draw what's kept straight away
    renderRecent();                      // (a frame later on Back, it would push the list down)
    renderHist();
    if (st.loaded) requestAnimationFrame(() => HomeScroll.to(st.scrollY));
    else load();
    pollNow();
    pollRecent();
    timer = setInterval(() => { pollNow(); pollRecent(); }, 10000);
    document.addEventListener("visibilitychange", onVisible);
    return () => {   // leaving History
      st.scrollY = $app.scrollTop;
      detachSearch();
      HomeScroll.off();
      if (moreObs) { moreObs.disconnect(); moreObs = null; }
      $app.classList.remove("searching");
      clearInterval(timer);
      clearTimeout(debounce);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }

  // Coming back to the app after pausing the TV: check Now playing straight away.
  function onVisible() { if (document.visibilityState === "visible") { pollNow(); pollRecent(); } }

  // Plays of one title within two weeks are one row, at the latest play; a
  // later rewatch keeps its own. title_key is the title's own ID, so plays
  // from before its file was replaced count too. Newest first, so
  // the row a play belongs to is already there.
  const FOLD_S = 14 * 86400;
  const folds = r => { const at = st.shown.get(r.title_key); return at != null && at - r.at <= FOLD_S; };

  function reset() {
    Object.assign(st, {loaded: false, error: null, rows: [], seen: new Set(), shown: new Map(), next: null, stuck: false});
  }

  // The latest plays, 25 a page; Load more continues from the server's
  // cursor (no day window, so History is never empty for someone who hasn't
  // watched lately).
  async function load() {
    const token = ++st.token;
    st.loading = true; st.error = null; renderHist();     // while switching kinds: the old list, dimmed
    const p = new URLSearchParams();
    if (st.loaded && st.next) p.set("after", st.next);
    if (st.search) p.set("search", st.search);
    if (st.kind) p.set("kind", st.kind);
    try {
      const d = await api(`/api/history?${p}`);
      if (token !== st.token) return;            // a newer search replaced this one
      const n0 = st.seen.size, was = st.next;
      Object.assign(st, {next: d.next, loaded: true});
      for (const r of d.rows) {
        const id = rowId(r);
        known.set(id, r);
        if (st.seen.has(id)) continue;
        st.seen.add(id);
        if (!folds(r)) { st.shown.set(r.title_key, r.at); st.rows.push(r); }
      }
      // A page with nothing new in it, or the same cursor again: no more loading
      // by itself (it could run back to back); Load more stays.
      st.stuck = st.seen.size === n0 || (was != null && d.next === was);
    } catch (e) {
      if (token !== st.token) return;
      st.error = e.message;
    }
    st.loading = false;
    const prev = st.prev;
    st.prev = null;
    renderHist();
    renderNow();           // drops Now playing's copy of History's error
    if (prev && !st.error) swapRows(prev);
  }

  const rowHtml = r => r.removed ? `
    <div class="row removed" aria-disabled="true" data-id="${rowId(r)}">
      <img class="poster" src="${esc(r.poster)}" alt="" loading="lazy">
      <div class="meta">
        <div class="t">${esc(r.title)}</div>
        <div class="l">${esc(r.label)}</div>
        <div class="w">${esc(fmtWhen(r.watched))} · file removed</div>
      </div>
    </div>` : `
    <a class="row" href="#/clip/${r.row_id == null ? `lib/${r.rating_key}?from=history` : `row/${r.row_id}/${r.rating_key}`}" data-id="${rowId(r)}">
      <img class="poster" src="${esc(r.poster)}" alt="" loading="lazy">
      <div class="meta">
        <div class="t">${esc(r.title)}</div>
        <div class="l">${esc(r.label)}</div>
        <div class="w">${esc(fmtWhen(r.watched))}</div>
      </div>
    </a>`;

  function renderHist() {
    const el = document.getElementById("hist");
    if (!el) return;
    let h = "";
    // Movies / Shows filter (server-side, so paging still fills the list).
    const kinds = [["", "All"], ["movie", "Movies"], ["episode", "Shows"]];
    const label = `<div class="hist-head"><span class="section-label">${st.search ? "In your history" : "History"}</span>
      <span class="hist-kind" role="radiogroup" aria-label="Show">${kinds.map(([v, l]) =>
        `<button type="button" role="radio" data-kind="${v}" aria-checked="${st.kind === v}">${l}</button>`).join("")}</span></div>`;
    const what = st.kind === "movie" ? "movies" : st.kind === "episode" ? "episodes" : "plays";
    // Switching All / Movies / Shows: the list on screen stays, dimmed, until
    // the new one is in (no Loading flash), then swapRows moves it over.
    // The list isn't redrawn meanwhile (its pictures would reload): only
    // the switch changes.
    if (st.prev && el.querySelector(":scope > .hist-head")) {
      el.classList.add("hist-wait");
      el.querySelectorAll("[data-kind]").forEach(b => b.setAttribute("aria-checked", String(st.kind === b.dataset.kind)));
      return;
    }
    el.classList.remove("hist-wait");
    if (st.rows.length) {
      h += label + st.rows.map(rowHtml).join("");
    } else if (st.kind && (st.loading || st.error)) {
      h += label;                          // keep the filter reachable while it loads or fails
    } else if (st.loaded && !st.loading && !st.error) {
      h += label + (st.search ? `<div class="msg">No ${what} matching “${esc(st.search)}”.</div>`
                              : `<div class="msg">No ${what} yet. Search finds any title in the library.</div>`);
    }
    if (st.error) {
      h += `<div class="msg err">${esc(st.error)}</div><button class="btn" data-act="load">Retry</button>`;
    } else if (st.loading) {
      h += `<div class="msg">Loading${DOTS}</div>`;
    } else if (st.loaded) {
      if (st.next) h += `<button class="btn" data-act="load">Load more</button>`;
    }
    el.innerHTML = h;
    el.querySelector("[data-act=load]")?.addEventListener("click", load);
    wireKinds(el);
    observeMore(el);
  }
  // The next page loads by itself as the list nears its end, 1500 px early
  // (about two screens), as search does: at 400 px a fast fling hits the end
  // before the page comes in, and Android stretches the whole box, bar and
  // all. Load more stays for a list too short to scroll or a browser without
  // IntersectionObserver. Retry (after an error) is never pressed
  // automatically.
  let moreObs = null;
  function observeMore(el) {
    if (moreObs) { moreObs.disconnect(); moreObs = null; }
    const more = !st.error && !st.stuck && st.next && el.querySelector("[data-act=load]");
    if (!more || !("IntersectionObserver" in window)) return;
    moreObs = new IntersectionObserver(es => {
      if (es.some(x => x.isIntersecting) && !st.loading && st.next && !st.prev && more.isConnected) load();
    }, {root: $app.classList.contains("home") ? $app : null, rootMargin: "1500px"});
    moreObs.observe(more);
  }
  const wireKinds = el => el.querySelectorAll("[data-kind]").forEach(b => b.addEventListener("click", () => {
    if (st.kind === b.dataset.kind) return;
    switchKind(b.dataset.kind);
  }));

  // ----- All / Movies / Shows -----
  // No Loading flash: the list on screen stays (dimmed) while the new one
  // loads; then the new one is drawn and fades up: rows that were already
  // there from the dim, new ones (and what's under the list) from nothing.
  function switchKind(kind) {
    const el = document.getElementById("hist");
    const shown = st.prev || st.rows;
    st.kind = kind;
    // An empty list ("No movies…") stays as well: no Loading flash either way.
    if (!Motion.reduced() && el && el.querySelector(":scope > .hist-head") && !st.error) st.prev = shown;
    reset();
    load();
  }
  function swapRows(prev) {
    const el = document.getElementById("hist");
    if (!el || Motion.reduced()) return;
    const was = new Set(prev.map(rowId));
    const o = {duration: Motion.ms("base"), easing: Motion.EASE};
    for (const n of el.children) {
      if (n.classList.contains("hist-head")) continue;
      const stayed = n.matches(".row[data-id]") && was.has(n.dataset.id);
      n.animate([{opacity: stayed ? .45 : 0}, {opacity: 1}], o);
    }
  }

  async function pollNow() {
    if (document.visibilityState === "hidden") return;
    try {
      const d = await api("/api/now-playing");
      st.now = d.sessions; st.nowError = null;
    } catch (e) {
      st.nowError = e.message;
    }
    renderNow();
  }

  // ----- Recent clips: exports in progress, temporary clips still
  // on disk, clips kept today. Each reopens its Done screen. -----

  async function pollRecent() {
    if (document.visibilityState === "hidden") return;
    try {
      st.recent = (await api("/api/recent")).clips;
      st.recentError = null;
    } catch (e) {
      st.recentError = e.message;
    }
    renderRecent();
  }

  function recentStatus(v) {
    if (v.state === "queued") return `Preparing · ${v.position} in queue`;
    if (v.state === "encoding") return `Preparing · ${Math.round(v.progress * 100)}%`;
    if (v.dest === "vault" || v.kept_state === "done") return "✓ In vault";
    if (v.kept_state === "queued" || v.kept_state === "encoding") return "Keeping";
    return `Temporary · deleted in ${fmtLeft(v.expires)}`;   // the Done screen's words
  }

  // Still going to disappear: a temporary clip not (yet) kept.
  const isTemp = v => v.dest === "share" && v.kept_state !== "done";

  function renderRecent() {
    const el = document.getElementById("recent");
    if (!el) return;
    // Redraw only when a row's text changes (posters don't flicker every 10 s).
    const json = JSON.stringify([st.recent.map(v => [v.id, recentStatus(v), isTemp(v)]), st.recentError, !!st.search]);
    if (json === st.recentJson && el.childElementCount) return;
    st.recentJson = json;
    if (!st.recent.length) {
      el.innerHTML = st.recentError ? `<div class="msg err">Recent clips: ${esc(st.recentError)}</div>` : "";
      return;
    }
    const open = recentOpen();
    el.innerHTML = `<button class="section-toggle" id="recentToggle" type="button" aria-expanded="${open}"
        aria-controls="recentRows"><span>Recent clips</span><span class="count">${st.recent.length}</span></button>
      <div id="recentRows"${open ? "" : " hidden"}>` + st.recent.map(v => `
      <a class="row${isTemp(v) ? " temp" : ""}" href="#/done/${esc(v.id)}/${esc(v.back)}">
        <img class="poster" src="${esc(v.poster)}" alt="" loading="lazy">
        <div class="meta">
          <div class="t">${esc(v.show)}</div>
          <div class="l">${esc(v.label ? `${v.label} · ${v.range}` : v.range)}</div>
          <div class="w">${esc(recentStatus(v))}</div>
        </div>
      </a>`).join("") + `</div>`;
    document.getElementById("recentToggle").addEventListener("click",
      () => toggleFold("recentToggle", "recentRows", "recentOpen"));
  }

  const recentOpen = () => Settings.get("recentOpen") !== false;

  // Collapse or expand a section (Recent clips); what's below rides the
  // height change. The choice is remembered per browser.
  function toggleFold(btnId, rowsId, key) {
    const open = document.getElementById(rowsId).hidden;
    Settings.set(key, open);
    foldTo(btnId, rowsId, open);
  }
  function foldTo(btnId, rowsId, open) {
    const btn = document.getElementById(btnId), rows = document.getElementById(rowsId);
    if (!btn || !rows) return;
    btn.setAttribute("aria-expanded", String(open));
    if (Motion.reduced()) { rows.hidden = !open; return; }
    rows.getAnimations().forEach(a => a.cancel());
    rows.hidden = false;
    const h = rows.scrollHeight;
    const a = rows.animate(open ? [{height: "0px", opacity: 0}, {height: `${h}px`, opacity: 1}]
                                : [{height: `${h}px`, opacity: 1}, {height: "0px", opacity: 0}],
                           {duration: Motion.ms("base"), easing: Motion.EASE});
    if (!open) a.finished.then(() => { if (rows.isConnected) rows.hidden = true; }).catch(() => {});
  }

  const noFrame = new Set();     // session/item pairs whose frame failed
  function renderNow() {
    const el = document.getElementById("now");
    if (!el) return;
    // Only redraw when something changed, so posters don't flicker every 10 s.
    // The same error as History's (Tautulli down: both say so) is shown once, under History.
    // With cards up, a failed poll says so under them: the cards are the last
    // known state and may have ended.
    const nowErr = st.nowError && (st.now.length || st.nowError !== st.error) ? st.nowError : null;
    const json = JSON.stringify([st.now, nowErr]);
    if (json === st.nowJson && el.childElementCount) return;
    st.nowJson = json;
    if (!st.now.length) {
      el.innerHTML = nowErr ? `<div class="msg err">Now playing: ${esc(nowErr)}</div>` : "";
      return;
    }
    // The big card: the frame being clipped fills it, title over a fade at
    // its foot. Paused: the pause point. Playing: the last 10 s mark, so a
    // 10 s poll changes it at most once. No frame: the blurred poster under
    // it shows instead. Each frame is loaded before it's swapped in, so a
    // redraw doesn't blank.
    // Quick clip draws its loading frame from these (header, switch, lines
    // area) before its own request answers.
    for (const s of st.now) known.set(`now:${s.session_key}`, s);
    const frameT = s => (s.state === "paused" ? s.offset : Math.floor(s.offset / 10) * 10);
    const frameUrl = s => `/api/now-playing/${encodeURIComponent(s.session_key)}/frame/${frameT(s)}?rk=${encodeURIComponent(s.rating_key || "")}`;
    const had = new Map([...el.querySelectorAll(".row.now img.nfr")].map(i => [i.dataset.sk, i.currentSrc || i.src]));
    el.innerHTML = `<div class="section-label">Now playing</div>` + st.now.map(s => `
      <a class="row now big" href="#/quick/${encodeURIComponent(s.session_key)}">
        <img class="nbg" src="${esc(s.poster)}" alt="">
        <img class="nfr" data-sk="${esc(String(s.session_key))}" alt=""${had.get(String(s.session_key)) ? ` src="${esc(had.get(String(s.session_key)))}"` : " hidden"}>
        <div class="nfade"></div>
        <img class="poster" src="${esc(s.poster)}" alt="">
        <div class="meta">
          <div class="t">${esc(s.title)}</div>
          <div class="l">${esc(s.label)}</div>
          <div class="w">${s.state === "paused" ? `Paused at ${shortTime(s.offset)}` : "Playing"}${
            s.player ? ` · ${esc(s.player)}` : ""}</div>
        </div>
      </a>`).join("") + (nowErr ? `<div class="msg err">Now playing: ${esc(nowErr)}</div>` : "");
    st.now.forEach(s => {
      const img = el.querySelector(`img.nfr[data-sk="${CSS.escape(String(s.session_key))}"]`), url = frameUrl(s);
      const item = `${s.session_key}/${s.rating_key}`;
      if (!img || img.src.endsWith(url)) return;
      if (noFrame.has(item)) { img.hidden = true; return; }       // no thumbnails for this file: not asked again every poll
      const pre = new Image();
      pre.onload = () => { if (img.isConnected) { img.src = url; img.hidden = false; } };
      pre.onerror = () => { noFrame.add(item); if (img.isConnected) img.hidden = true; };
      pre.src = url;
    });
  }

  return {show};
})();

// ---------- Clip screen ----------

// ---------- dialogue search and keyboard spacing ----------

export {
  History, HomeScroll
};
