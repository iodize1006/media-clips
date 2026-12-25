// Media Clips: Settings (the gear).

import "./show.js";   // load order
import {$app, esc} from "./core.js";
import {Me, RES_H} from "./account.js";
import {Search} from "./search.js";
import {api, Settings} from "./util.js";
import {DevPanel, MotionTokens} from "./devpanel.js";
import {DOTS, GEAR_SVG, Motion} from "./shared.js";
import {Nav} from "./main.js";

const SettingsScreen = (() => {
  // Controls: on/off is a switch, a choice is a dropdown.
  const sw = (key, label, hint = "") => `
          <label class="set-sw"><span class="set-label">${label}</span>
            <input type="checkbox" role="switch" data-key="${key}"></label>${hint ? `
          <span class="set-hint">${hint}</span>` : ""}`;
  const dd = (key, label, opts, hint = "") => `
          <div class="set-row">
            <label class="set-label" for="set-${key}">${label}</label>
            <span class="sel-wrap pick" style="align-self: flex-start"><select id="set-${key}" data-key="${key}" data-pick>${
              opts.map(([v, t]) => `<option value="${v}">${t}</option>`).join("")}</select></span>${hint ? `
            <span class="set-hint">${hint}</span>` : ""}
          </div>`;
  const SECS = [
    // Editor holds what a new clip starts with; Spoilers holds Hide spoilers
    // and the seen marks; Dialogue is last, as the least opened.
    {key: "editor", title: "Editor", html: `
          ${dd("burnIn", "Burn in subtitles by default", [["match", "Match how you watched"], ["on", "On"], ["off", "Off"]],
               `Draws the subtitles into the video itself. Match how you watched: on if you had subtitles on when you watched it; from search or a show page, whatever <span class="srv-name">the server</span> has selected for that episode.`)}
          ${dd("resDefault", "Default resolution", RES_H.filter(h => h <= ((Me.user && Me.user.limits && Me.user.limits.max_height) || 2160))
                 .map(h => [String(h), `≤${h}p${h === 2160 ? " (4K)" : ""}`]),
               "New clips start here, or at the source's size when it's smaller. Each clip can still change it in its clip options. Recommended: ≤720p.")}
          <div class="set-row">
            ${sw("attrib", "Attribution on for new clips", "Title, episode and time, drawn at the top left for the first 4 s. Each clip can still turn it on or off in its clip options.")}
          </div>
`},
    {key: "spoilers", title: "Spoilers", html: `
          <div class="set-row">
            ${sw("spoilers", "Hide spoilers", "Dialogue, thumbnails and episode titles not watched yet, in search and on show pages. Recommended: On.")}
            <button type="button" class="adv-t" data-adv="spoil" aria-expanded="false">Advanced</button>
            <div class="adv-b" data-adv-b="spoil" hidden>
              ${dd("countsAsWatched", "Counts as watched", [["stop", "Up to the stop"], ["finished", "Finished"], ["furthest", "Furthest episode"]],
                "Finished: only episodes played to the end. Up to the stop: also a started episode, up to where it stopped. Furthest episode: everything before the furthest episode started, for skipping around. Recommended: Up to the stop.")}
            </div>
          </div>
          <div class="set-row">
            <button type="button" class="adv-t seen-t" data-adv="seen" aria-expanded="false">Seen marks<span class="seen-n"></span></button>
            <div class="adv-b" data-adv-b="seen" hidden><div id="seenList"><div class="msg">Loading${DOTS}</div></div></div>
          </div>
`},
    {key: "dialogue", title: "Dialogue", html: `
          ${dd("dlgLang", "Dialogue language", [["eng", "English"], ["spa", "Spanish"], ["fre", "French"], ["ger", "German"], ["jpn", "Japanese"],
               ["por", "Portuguese"], ["ita", "Italian"], ["kor", "Korean"], ["chi", "Chinese"]],
               "Dialogue mode reads subtitles in this language, or in the one the viewing had on. Other languages only when picked.")}
          <div class="set-row">
            ${sw("dlgCommentary", "Commentary in search", "Lines from commentary tracks in dialogue search, tagged Commentary. Recommended: Off.")}
          </div>
`},
  ];
  const label = (root, key) => {
    const sel = root.querySelector(`select[data-key="${key}"]`);
    return sel && sel.selectedOptions[0] ? sel.selectedOptions[0].textContent.trim() : "";
  };
  const SUM = {
    editor: r => [label(r, "burnIn") === "Match how you watched" ? "Burn-in as watched" : `Burn-in ${label(r, "burnIn").toLowerCase()}`,
                  label(r, "resDefault"),
                  Settings.get("attrib") === "on" ? "Attribution on" : "Attribution off"].join(" · "),
    spoilers: () => [Settings.get("spoilers") === "off" ? "Spoilers shown" : "Spoilers hidden", seenSum].filter(Boolean).join(" · "),
    dialogue: r => [label(r, "dlgLang"), Settings.get("dlgCommentary") === "on" ? "Commentary in search" : ""].filter(Boolean).join(" · "),
  };
  // Editor opens on every visit (if it stayed closed, its settings would be
  // hard to find again); the others remember being opened.
  const isOpen = k => k === "editor" || !!(Settings.get("setSecs") || {})[k];
  const remember = (k, v) => { if (k !== "editor") Settings.set("setSecs", {...(Settings.get("setSecs") || {}), [k]: v}); };

  // Back goes where Settings was opened from: a clip (Clip options' Settings ›)
  // keeps its draft; otherwise History or the search.
  function upTo() {
    const p = Nav.prev;
    if (p.startsWith("#/clip/")) return {h: p, label: "Clip"};
    return {h: "#/", label: Search.active ? "Search" : "History"};
  }

  // The version, for everyone: one grey line at the bottom. A page older
  // than the server (a phone holding an old index.html: the id it was served
  // with differs) reads Update ready, with Reload.
  async function version() {
    const n = document.getElementById("setVer");
    if (!n) return;
    let b;
    try { b = await api("/api/version"); } catch { return; }
    if (!n.isConnected) return;
    const mine = (document.querySelector('meta[name="mc-build"]') || {}).content || "";
    if (mine && b.id && mine !== b.id) {
      n.innerHTML = `<span>Update ready</span><button type="button" class="btn sm primary" id="verReload">Reload</button>`;
      document.getElementById("verReload").addEventListener("click", () => location.reload());
      return;
    }
    const when = b.dev && b.built ? new Date(b.built * 1000).toLocaleString(undefined, {month: "short", day: "numeric", hour: "numeric", minute: "2-digit"}) : "";
    n.textContent = `Media Clips ${b.version}${when ? ` · ${when}` : ""}`;
  }

  function show() {
    const up = upTo();
    $app.innerHTML = `
      <div class="bar set-bar">
        <div class="titlebar"><a class="back" href="${esc(up.h)}" data-up>‹ ${up.label}</a>
          <div class="tb-actions"><h1>Settings</h1>
          <a class="iconbtn gear-on" id="gear" href="${esc(up.h)}" data-up aria-label="Close settings">${GEAR_SVG}</a>
        </div></div>
      </div>
      <div id="setPage">${SECS.map(x => `
        <section class="set-sec" data-sec="${x.key}">
          <button class="set-sec-h" type="button" aria-expanded="${isOpen(x.key)}" aria-controls="sec-${x.key}">
            <b>${x.title}</b><span class="set-sum"></span></button>
          <div class="set-sec-b" id="sec-${x.key}"${isOpen(x.key) ? "" : " hidden"}><div class="settings">${x.html}</div></div>
        </section>`).join("")}
        ${Me.admin ? `<a class="admin-link" href="/admin">Admin settings<span aria-hidden="true">›</span></a>
          <button type="button" class="admin-link" id="motionOpen">Dev panel<span aria-hidden="true">›</span></button>` : ""}
        <p class="set-ver" id="setVer" aria-live="polite"></p>
      </div>`;
    version();
    const page = document.getElementById("setPage");
    const mo = document.getElementById("motionOpen");
    if (mo) mo.addEventListener("click", () => { MotionTokens.setOpen(true); DevPanel.show(); });
    // The connected server's name (MEDIA_SERVER_NAME), not a hard-coded "Plex".
    page.querySelectorAll(".srv-name").forEach(n => { n.textContent = Me.user?.server || "the server"; });
    // Advanced: folded until opened; remembered per browser.
    const advOpen = () => Settings.get("setAdv") || {};
    page.querySelectorAll(".adv-t").forEach(t => {
      const open = !!advOpen()[t.dataset.adv];
      t.setAttribute("aria-expanded", String(open));
      page.querySelector(`[data-adv-b="${t.dataset.adv}"]`).hidden = !open;
    });
    // Switches store "on" / "off"; dropdowns their value; both as strings.
    const paint = () => {
      page.querySelectorAll('input[role="switch"][data-key]').forEach(x => { x.checked = Settings.get(x.dataset.key) === "on"; });
      page.querySelectorAll(".set-sec").forEach(sec =>
        sec.querySelector(".set-sum").textContent = SUM[sec.dataset.sec](sec));
    };
    page.querySelectorAll('input[role="switch"][data-key]').forEach(x =>
      x.addEventListener("change", () => { Settings.set(x.dataset.key, x.checked ? "on" : "off"); paint(); }));
    page.addEventListener("click", e => {
      const h = e.target.closest(".set-sec-h");
      if (h) { fold(h, h.getAttribute("aria-expanded") !== "true"); return; }
      const t = e.target.closest(".adv-t");
      if (t) {
        const open = t.getAttribute("aria-expanded") !== "true";
        t.setAttribute("aria-expanded", String(open));
        page.querySelector(`[data-adv-b="${t.dataset.adv}"]`).hidden = !open;
        Settings.set("setAdv", {...advOpen(), [t.dataset.adv]: open});
        return;
      }
      const rm = e.target.closest("[data-unmark]");
      if (rm) unmark(rm);
    });
    page.querySelectorAll("select[data-key]").forEach(sel => {
      sel.value = String(Settings.get(sel.dataset.key));
      if (sel.dataset.key === "resDefault" && sel.selectedIndex < 0) sel.selectedIndex = sel.options.length - 1;   // above the account's cap now: its top
      sel.addEventListener("change", () => { Settings.set(sel.dataset.key, sel.value); paint(); });
    });
    paint();
    loadSeen();
  }

  // Seen marks (seen.py): everything this account has marked, to clear.
  let seenSum = "", seenMarks = [];
  async function loadSeen() {
    const box = document.getElementById("seenList");
    if (!box) return;
    try {
      seenMarks = (await api("/api/seen")).marks;
      drawSeen();
    } catch (e) { box.innerHTML = `<div class="msg err">${esc(e.message)}</div>`; }
  }
  // Grouped by title, A to Z, so finding one show's marks doesn't mean
  // scrolling the whole list; a filter over 10 marks.
  let seenQ = "";
  const SEEN_FILTER = 10;
  const fold_ = x => x.normalize("NFKD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
  function drawSeen() {
    const box = document.getElementById("seenList");
    if (!box) return;
    const n = seenMarks.length;
    seenSum = n ? `${n} seen mark${n === 1 ? "" : "s"}` : "";
    const sum = document.querySelector('.set-sec[data-sec="spoilers"] .set-sum');
    if (sum) sum.textContent = SUM.spoilers();
    const cnt = document.querySelector(".seen-t .seen-n");
    if (cnt) cnt.textContent = n ? ` · ${n}` : "";
    if (!n) seenQ = "";
    box.innerHTML = `<p class="set-hint">Things you've marked as seen. They only change what's hidden in Media Clips.</p>${
      n > SEEN_FILTER ? `<input class="seen-q" id="seenQ" type="search" placeholder="Filter by title" autocomplete="off" aria-label="Filter seen marks by title" value="${esc(seenQ)}">` : ""}
      <div id="seenRows"></div><p class="note err" id="seenListErr" role="alert"></p>`;
    const q = document.getElementById("seenQ");
    if (q) q.addEventListener("input", () => { seenQ = q.value; drawSeenRows(); });
    drawSeenRows();
  }
  function drawSeenRows() {
    const box = document.getElementById("seenRows");
    if (!box) return;
    if (!seenMarks.length) { box.innerHTML = `<p class="msg">Nothing marked. Use ⋯ on a search result or a show to mark something as seen.</p>`; return; }
    const groups = new Map();
    seenMarks.forEach((m, i) => { if (!groups.has(m.title)) groups.set(m.title, []); groups.get(m.title).push([m, i]); });
    const want = fold_(seenQ.trim());
    const titles = [...groups.keys()].filter(t => !want || fold_(t).includes(want)).sort((a, b) => a.localeCompare(b, undefined, {sensitivity: "base", numeric: true}));
    box.innerHTML = titles.length ? `<ul class="seen-list">${titles.map(t => `<li class="seen-g"><span class="t">${esc(t)}</span>
        <ul>${groups.get(t).map(([m, i]) => `<li><span class="l">${esc(m.label)}</span>
          <button type="button" data-unmark="${i}" aria-label="Remove ${esc(m.title)}, ${esc(m.label)}">Remove</button></li>`).join("")}</ul></li>`).join("")}</ul>`
      : `<p class="msg">No marks for “${esc(seenQ.trim())}”</p>`;
  }
  async function unmark(b) {
    const m = seenMarks[Number(b.dataset.unmark)];
    if (!m || b.disabled) return;
    b.disabled = true;
    const body = {rating_key: m.rating_key, level: m.level, on: false};
    try {
      await api("/api/seen", {method: "PUT", body: JSON.stringify(body)});
      seenMarks = seenMarks.filter(x => x !== m);
      drawSeen();
    } catch (e) {
      b.disabled = false;
      const er = document.getElementById("seenListErr");
      if (er) er.textContent = e.message;
    }
  }

  // Open or close a section; what's below rides the height change.
  function fold(h, open) {
    const sec = h.closest(".set-sec"), body = sec.querySelector(".set-sec-b");
    h.setAttribute("aria-expanded", String(open));
    remember(sec.dataset.sec, open);
    if (Motion.reduced()) { body.hidden = !open; return; }
    body.getAnimations().forEach(a => a.cancel());
    body.hidden = false;
    const ht = body.scrollHeight;
    const a = body.animate(open ? [{height: "0px", opacity: 0}, {height: `${ht}px`, opacity: 1}]
                                : [{height: `${ht}px`, opacity: 1}, {height: "0px", opacity: 0}],
                           {duration: Motion.ms("base"), easing: Motion.EASE});
    if (!open) a.finished.then(() => { if (body.isConnected) body.hidden = true; }).catch(() => {});
  }

  return {show};
})();

// ---------- router ----------

export {
  SettingsScreen
};
