// Media Clips: The Show screen: seasons and episodes.

import "./done.js";   // load order
import {$app, esc} from "./core.js";
import {Me} from "./account.js";
import {api, shortTime} from "./util.js";
import {DOTS, epLabel, hideParam, indexNext, countsParam} from "./shared.js";
import {Search, SeenSheet} from "./search.js";
import {Nav} from "./main.js";

const Show = (() => {
  const cache = new Map();     // "rk:season" (and "rk:" for the default) -> data
  const scrolls = new Map();   // route -> scroll position, for Back from a Clip screen

  // fromSearch: opened from search (?from=search): Back reads ‹ Search and
  // returns to the results; otherwise ‹ History.
  function show(rk, season, fromSearch = false) {
    const route = location.hash;
    $app.innerHTML = `<div class="topnav"><a class="back" href="#/">‹ ${fromSearch ? "Search" : "History"}</a></div>
      <div id="show"><div class="msg">Loading${DOTS}</div></div>`;
    const hide = hideParam(), counts = countsParam(), key = `${rk}:${season ?? ""}:${hide}:${counts}`, mine = {};
    let alive = mine;
    const draw = d => {
      if (alive !== mine) return;
      cache.set(`${rk}:${d.season}:${hide}:${counts}`, d);
      if (season == null) cache.set(key, d);
      render(d, rk, fromSearch);
      const y = scrolls.get(route);
      if (y) requestAnimationFrame(() => scrollTo(0, y));
    };
    const hit = cache.get(key);
    if (hit) draw(hit);
    // Always refresh (watched state changes); a cached copy shows meanwhile.
    const load = () => api(`/api/library/show/${rk}?${new URLSearchParams({...(season != null ? {season} : {}), hide, counts_as_watched: counts})}`)
      .then(d => { if (!hit || JSON.stringify(d) !== JSON.stringify(hit)) draw(d); })
      .catch(e => {
        if (alive !== mine || hit) return;
        const box = document.getElementById("show");
        box.innerHTML = `<div class="msg err">${esc(e.message)}</div><button class="btn" type="button" id="showRetry">Retry</button>`;
        box.querySelector("#showRetry").addEventListener("click", () => { box.innerHTML = `<div class="msg">Loading${DOTS}</div>`; load(); });
      });
    load();
    return () => { alive = null; scrolls.set(route, scrollY); SeenSheet.drop(); };
  }

  // Green = safe (seen); the red dot is the Clip screen's stop marker.
  function epState(e) {
    const parts = [];
    if (e.offset > 0 && e.offset < 0.9 * e.duration)
      parts.push(`<span class="mkline"><i class="exact"></i>Stopped at ${shortTime(e.offset)}</span>`);
    else if (e.watched) parts.push(`<span class="seen">✓ Watched</span>`);
    // A Seen mark reads as one set by hand, not a play: grey,
    // no ✓. One label: Watched wins.
    else if (e.seen) parts.push(`<span class="marked">Marked seen</span>`);
    return parts.join(" · ");
  }

  // Up to 8 seasons: chips. More: one "Season 7 ▾" button opening a grid
  // of every season, which closes again once one is picked.
  const MAX_CHIPS = 8;
  const chip = (x, cur) => `<button type="button" role="radio" aria-checked="${x.index === cur}" data-season="${x.index}"
      class="${x.count && x.watched >= x.count ? "done" : ""}" title="${x.watched} of ${x.count} watched">${esc(x.label)}</button>`;
  function seasonPicker(d) {
    if (d.seasons.length <= MAX_CHIPS)
      return `<div class="seasons" role="radiogroup" aria-label="Season">${d.seasons.map(x => chip(x, d.season)).join("")}</div>`;
    return `<button class="season-pick" id="seasonPick" type="button" aria-expanded="false" aria-controls="seasonGrid">
        ${esc(d.season === 0 ? "Specials" : `Season ${d.season}`)}<span aria-hidden="true">▾</span></button>
      <div class="seasons grid" id="seasonGrid" role="radiogroup" aria-label="Season" hidden>${
        d.seasons.map(x => chip(x, d.season)).join("")}</div>`;
  }

  // Desktop: a mouse drag scrolls the chips sideways (touch already does),
  // the plain wheel does too, and a drag never selects the chip text or
  // counts as a tap.
  function dragScroll(row) {
    let x0 = null, s0 = 0, moved = false;
    row.addEventListener("pointerdown", e => {
      if (e.pointerType !== "mouse" || e.button !== 0) return;
      x0 = e.clientX; s0 = row.scrollLeft; moved = false;
    });
    row.addEventListener("pointermove", e => {
      if (x0 == null) return;
      if (!moved && Math.abs(e.clientX - x0) > 4) { moved = true; row.setPointerCapture(e.pointerId); row.classList.add("dragging"); }
      if (moved) row.scrollLeft = s0 - (e.clientX - x0);
    });
    const end = () => { x0 = null; row.classList.remove("dragging"); };
    row.addEventListener("pointerup", end);
    row.addEventListener("pointercancel", end);
    row.addEventListener("click", e => { if (moved) { e.stopPropagation(); e.preventDefault(); moved = false; } }, true);
    row.addEventListener("wheel", e => {
      if (row.scrollWidth <= row.clientWidth || Math.abs(e.deltaX) > Math.abs(e.deltaY)) return;
      e.preventDefault();
      row.scrollLeft += e.deltaY;
    }, {passive: false});
  }

  const DOTS3 = `<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><circle cx="5" cy="12" r="1.8" fill="currentColor"/><circle cx="12" cy="12" r="1.8" fill="currentColor"/><circle cx="19" cy="12" r="1.8" fill="currentColor"/></svg>`;
  // ⋯ on an episode row, and on the show itself: the shared Mark as seen sheet.
  function epMenu(d, rk, e) {
    if (!e) return;
    const code = e.label.split(" · ")[0].replace(/E0*(\d{2,})/, "E$1");
    SeenSheet.open({title: d.show.title, sub: e.hidden ? code : e.label,
                    nav: [{href: `#/clip/lib/${e.rating_key}`, label: "Open episode"}], actions: indexNext(rk),
                    kind: "episode", rk: String(e.rating_key), show_key: String(rk), season_key: d.season_key,
                    season: d.season, index: e.index, watched: !!e.watched, server: d.server, onChange: () => refresh(rk)});
  }
  function showMenu(d, rk) {
    SeenSheet.open({title: d.show.title, sub: [d.show.year, `${d.show.seasons} season${d.show.seasons === 1 ? "" : "s"}`].filter(Boolean).join(" · "),
                    actions: indexNext(rk), kind: "show", show_key: String(rk), season_key: d.season_key, season: d.season,
                    server: d.server, onChange: () => refresh(rk)});
  }
  function refresh(rk) {
    for (const k2 of [...cache.keys()]) if (k2.startsWith(`${rk}:`)) cache.delete(k2);
    location.replace(location.hash);
    window.dispatchEvent(new HashChangeEvent("hashchange"));
  }

  function render(d, rk, fromSearch = false) {
    const s = d.show;
    const mins = e => e.duration ? `${Math.max(1, Math.round(e.duration / 60))} min` : "";
    document.getElementById("show").innerHTML = `
      <div class="head">
        <img class="poster lg" src="${esc(s.poster)}" alt="">
        <div class="meta">
          <div class="t">${esc(s.title)}</div>
          <div class="l">${esc([s.year, `${s.seasons} season${s.seasons === 1 ? "" : "s"}`].filter(Boolean).join(" · "))}</div>
        </div>
        ${d.seen || Me.admin ? `<button type="button" class="sr-menu-btn show-more" id="showMore" aria-label="More for ${esc(s.title)}">${DOTS3}</button>` : ""}
      </div>
      <div class="searchbox showsearch"><input id="sq" class="search" type="search" placeholder="Search dialogue in ${esc(s.title)}"
        autocomplete="off" enterkeyhint="search" spellcheck="false"></div>
      ${seasonPicker(d)}
      <div class="section-label">${d.season === 0 ? "Specials" : `Season ${d.season}`} · ${d.episodes.length} episode${d.episodes.length === 1 ? "" : "s"}</div>
      ${d.episodes.map(e => { const blur = !!e.hidden; return `
        <div class="epwrap"><a class="row ep${blur ? " spoil" : ""}" href="#/clip/lib/${e.rating_key}"${e.stop_at != null ? ' data-stop="1"' : ""}>
          <span class="thumbbox"><img class="thumb" src="${esc(e.thumb)}" alt="" loading="lazy"></span>
          <div class="meta">
            <div class="t">${epLabel(e.label, blur)}</div>
            <div class="w">${[mins(e), epState(e)].filter(Boolean).join(" · ")}</div>
          </div>
        </a>${d.seen ? `<button type="button" class="sr-menu-btn ep-more" data-ep="${esc(e.rating_key)}"
          aria-label="More for ${esc(e.label.split(" · ")[0])}">${DOTS3}</button>` : ""}</div>`; }).join("")
        || `<div class="msg">No episodes in this season.</div>`}`;
    // Search dialogue in this show: the home search, scoped to it (season
    // chips start at All seasons, whatever season is open here).
    // The first character typed hands over to the home search (live
    // results while typing, like the main box), keeping the focus there.
    const sq = document.getElementById("sq");
    const handOff = () => {
      if (!sq.value.trim()) return;
      Search.scopeTo({rating_key: rk, title: s.title,
                      seasons: d.seasons.map(x => x.index).sort((a, b) => (a === 0) - (b === 0) || a - b)},
                     sq.value, {focus: true});
    };
    sq.addEventListener("input", handOff);
    sq.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); handOff(); } });
    const chips = document.querySelector(".seasons");
    if (chips.classList.contains("grid")) {
      const pick = document.getElementById("seasonPick");
      pick.addEventListener("click", () => {
        chips.hidden = !chips.hidden;
        pick.setAttribute("aria-expanded", String(!chips.hidden));
      });
    } else {
      dragScroll(chips);
      const on = chips.querySelector('[aria-checked="true"]');
      if (on) chips.scrollLeft = on.offsetLeft - chips.offsetLeft - (chips.clientWidth - on.offsetWidth) / 2;
    }
    const more = document.getElementById("showMore");
    if (more) more.addEventListener("click", () => showMenu(d, rk));
    // ⋯ on an episode row: Mark as seen, this episode or Seen through here.
    document.getElementById("show").addEventListener("click", e => {
      const b = e.target.closest(".ep-more");
      if (b) epMenu(d, rk, d.episodes.find(x => x.rating_key === b.dataset.ep));
    });
    // Switching season replaces the route, so Back still goes to History.
    chips.addEventListener("click", e => {
      const b = e.target.closest("button[data-season]");
      if (b && b.getAttribute("aria-checked") !== "true") Nav.replace(`#/show/${rk}/${b.dataset.season}${fromSearch ? "?from=search" : ""}`);
    });
  }

  return {show};
})();

// ---------- Settings screen (#/settings) ----------
// Per-browser settings in collapsible sections. A closed section shows a
// one-line summary of what's set; which sections are open is remembered.

export {
  Show
};
