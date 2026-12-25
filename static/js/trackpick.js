// Media Clips: The track picker sheet (audio and subtitle tracks).

import "./expand.js";   // load order
import {esc, sheetSwipe} from "./core.js";
import {Motion} from "./shared.js";
import {Nav} from "./main.js";

// A sidecar copy of a track inside the file, its lines at other times
// (ingest out_of_sync). Shown in place of Matches audio, which would be
// wrong for it; never re-timed.
const OUT_OF_SYNC = "Out of sync";
const TrackPick = (() => {
  let dlg = null, cur = null, pushed = false, skip = false, opened = 0;
  const parts = o => ({main: o.dataset.main || o.textContent, tag: o.dataset.tag || "", note: o.dataset.note || "", mark: o.dataset.mark || ""});
  // Tags: one or more grey pills (the word, then SDH), kept as "a|b".
  const tags = t => (Array.isArray(t) ? t : String(t || "").split("|")).filter(Boolean);
  // mark ("Matches audio", accent): in the sheet's rows only, not the button.
  const html = (p, rows = false) => `<span class="tp-main">${esc(p.main)}</span>${tags(p.tag).map(x => `<span class="tp-tag">${esc(x)}</span>`).join("")}${
    rows && p.mark ? `<span class="tp-mark${p.mark === OUT_OF_SYNC ? " bad" : ""}">${esc(p.mark)}</span>` : ""}${p.note ? `<span class="tp-note">${esc(p.note)}</span>` : ""}`;
  // The sheet's title: the row's own label ("Resolution", "Subtitle track",
  // a Settings row's label).
  function label(sel) {
    if (sel.dataset.title) return sel.dataset.title;
    const f = sel.id && document.querySelector(`label[for="${CSS.escape(sel.id)}"]`);
    if (f) return f.textContent.trim();
    const l = sel.closest("label");
    const s = l && (l.querySelector(":scope > span:not(.sel-wrap) > b") || l.querySelector(":scope > span:not(.sel-wrap)"));
    return s ? s.textContent.trim() : (sel.getAttribute("aria-label") || "Choose");
  }
  function render(sel) {
    const b = sel._tpBtn;
    if (!b) return;
    const o = sel.selectedOptions[0];
    const h = o ? html(parts(o)) : "";
    if (b.innerHTML !== h) b.innerHTML = h;
    b.disabled = sel.disabled;
    b.setAttribute("aria-label", `${label(sel)}: ${o ? o.textContent : "none"}`);
  }
  const VALUE = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value");
  const INDEX = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "selectedIndex");
  function enhance(sel) {
    if (sel._tpBtn) return;
    const b = document.createElement("button");
    b.type = "button";
    b.className = "tp-btn";
    b.setAttribute("aria-haspopup", "dialog");
    sel.classList.add("tp-hidden");
    sel.tabIndex = -1;
    sel.setAttribute("aria-hidden", "true");
    sel.after(b);
    sel._tpBtn = b;
    b.addEventListener("click", e => { e.preventDefault(); open(sel); });
    // A tap on the row's label opens it, as with a native list.
    const lab = (sel.id && document.querySelector(`label[for="${CSS.escape(sel.id)}"]`)) || sel.closest("label");
    if (lab && !lab._tpOpen) {
      lab._tpOpen = true;
      lab.addEventListener("click", e => {
        if (e.target.closest("button, input, a, select, textarea") || !sel.isConnected || sel.disabled) return;
        e.preventDefault();
        open(sel);
      });
    }
    // Set from code (the screen's own state): the button follows.
    Object.defineProperty(sel, "value", {configurable: true, get() { return VALUE.get.call(this); },
                                         set(v) { VALUE.set.call(this, v); render(this); }});
    Object.defineProperty(sel, "selectedIndex", {configurable: true, get() { return INDEX.get.call(this); },
                                                 set(v) { INDEX.set.call(this, v); render(this); }});
    sel.addEventListener("change", () => render(sel));
    new MutationObserver(() => render(sel)).observe(sel, {childList: true, subtree: true, characterData: true,
                                                          attributes: true, attributeFilter: ["selected", "disabled", "data-tag", "data-note", "data-main", "data-mark"]});
    render(sel);
  }
  function build() {
    dlg = document.createElement("dialog");
    dlg.className = "tpsheet";
    dlg.innerHTML = `<div class="tp-head"><b class="tp-title" id="tpTitle"></b><button type="button" class="tp-close" aria-label="Close">✕</button></div>
      <div class="tp-list" role="radiogroup"></div><p class="tp-hint">Tags are added by Media Clips. The rest comes from the file.</p>`;
    // Taps here aren't "outside" for the card or bubble it opened from.
    dlg.addEventListener("pointerdown", e => e.stopPropagation());
    dlg.setAttribute("aria-labelledby", "tpTitle");
    dlg.addEventListener("cancel", e => { e.preventDefault(); close(); });
    // Escape closes only the sheet, not the options card under it.
    dlg.addEventListener("keydown", e => { if (e.key === "Escape") e.stopPropagation(); });
    dlg.addEventListener("click", e => {
      if (e.target === dlg) {                                  // the dim around the sheet, not its own padding
        const r = dlg.getBoundingClientRect();
        if (e.clientY < r.top || e.clientY > r.bottom || e.clientX < r.left || e.clientX > r.right) close();
        return;
      }
      if (e.target.closest(".tp-close")) return close();
      const r = e.target.closest(".tp-row");
      if (r && !r.disabled) pick(r.dataset.v);
    });
    dlg.addEventListener("keydown", e => {
      if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
      const rows = [...dlg.querySelectorAll(".tp-row:not(:disabled)")], i = rows.indexOf(document.activeElement);
      const n = rows[(i + (e.key === "ArrowDown" ? 1 : -1) + rows.length) % rows.length];
      if (n) { e.preventDefault(); n.focus(); }
    });
    // Swipe down closes it (sheetSwipe): the rows drag too once the list is
    // at its top; a drag never picks the row it started on.
    sheetSwipe(dlg, {head: ".tp-head", scroller: () => dlg.querySelector(".tp-list"),
                     close: () => { if (dlg.open && dlg.dataset.n === swiped) close(); }});
    let swiped = "";
    dlg.addEventListener("touchstart", () => { swiped = dlg.dataset.n || ""; }, {passive: true, capture: true});
    document.body.appendChild(dlg);
    addEventListener("popstate", () => {
      if (skip) { skip = false; return; }
      if (dlg.open) close(true);
    });
    addEventListener("hashchange", () => { if (dlg.open) { pushed = false; close(true); } });
  }
  function open(sel) {
    if (!dlg) build();
    if (dlg.open) return;
    cur = sel;
    dlg.dataset.n = String(++opened);          // the swipe closes only the opening it started on
    const opts = [...sel.options];
    dlg.querySelector(".tp-title").textContent = label(sel);
    dlg.querySelector(".tp-list").innerHTML = opts.map((o, i) =>
      `<button type="button" role="radio" class="tp-row" data-v="${esc(o.value)}" aria-checked="${o.selected}"${o.disabled ? " disabled" : ""}>${
        html(parts(o), true)}<span class="tp-dot" aria-hidden="true"></span></button>`).join("");
    // The footer explains only what shows (track labels).
    const tags = opts.map(o => o.dataset.tag || "").filter(Boolean), hint = dlg.querySelector(".tp-hint");
    hint.hidden = !tags.length;
    hint.innerHTML = ["Tags are added by Media Clips. The rest comes from the file.",
      tags.some(x => x.includes("→")) && "Voices → language: text written for those voices.",
      tags.some(x => /\bVoices [A-Z] →/.test(x)) && "Letters: voices not yet matched."].filter(Boolean).map(x => `<span>${esc(x)}</span>`).join("");
    dlg.showModal();
    const on = dlg.querySelector('.tp-row[aria-checked="true"]') || dlg.querySelector(".tp-row");
    if (on) { on.focus({preventScroll: true}); on.scrollIntoView({block: "nearest"}); }
    try { Nav.pushSame({tpick: 1}); pushed = true; } catch { pushed = false; }
    if (typeof Motion !== "undefined" && !Motion.reduced())
      dlg.animate([{transform: "translateY(24px)", opacity: 0}, {transform: "none", opacity: 1}],
                  {duration: Motion.ms("base"), easing: Motion.EASE});
  }
  function close(fromPop = false) {
    if (!dlg || !dlg.open) return;
    dlg.close();
    if (pushed && !fromPop) { skip = true; history.back(); }
    pushed = false;
    const b = cur && cur._tpBtn;
    cur = null;
    if (b && b.isConnected) b.focus({preventScroll: true});
  }
  // By value, and the select looked up again by id: the screen may have
  // rebuilt it while the sheet was open (the tracks' reading arriving).
  function pick(v) {
    const was = cur, id = was && was.id;
    close();
    const sel = was && was.isConnected ? was : id && document.getElementById(id);
    if (!sel || sel.value === v || ![...sel.options].some(o => o.value === v)) return;
    sel.value = v;
    sel.dispatchEvent(new Event("change", {bubbles: true}));
    // A change can redraw the picker (the ⓘ's Dialogue track): focus its new button.
    if (id) requestAnimationFrame(() => {
      if (document.activeElement && document.activeElement !== document.body && document.activeElement.isConnected) return;
      const n = document.getElementById(id);
      if (n && n._tpBtn) n._tpBtn.focus({preventScroll: true});
    });
  }
  // Any <select data-pick>, whenever a screen draws one.
  const scan = root => {
    if (root.matches && root.matches("select[data-pick]")) enhance(root);
    if (root.querySelectorAll) root.querySelectorAll("select[data-pick]").forEach(enhance);
  };
  new MutationObserver(recs => { for (const r of recs) for (const n of r.addedNodes) if (n.nodeType === 1) scan(n); })
    .observe(document.documentElement, {childList: true, subtree: true});
  // An <option> with its parts; text the same parts joined, for screen readers and the fallback.
  function option(value, selected, main, tag, notes, mark) {
    const note = (notes || []).filter(Boolean).join(" · "), tg = tags(tag);
    return `<option value="${esc(value)}"${selected ? " selected" : ""} data-main="${esc(main)}"${tg.length ? ` data-tag="${esc(tg.join("|"))}"` : ""}${
      note ? ` data-note="${esc(note)}"` : ""}${mark ? ` data-mark="${esc(mark)}"` : ""}>${esc([main, ...tg, mark, note].filter(Boolean).join(" · "))}</option>`;
  }
  return {html: (main, tag, notes) => html({main, tag: tag || "", note: (notes || []).filter(Boolean).join(" · ")}), option, open};
})();

// ---------- usage and error reports (telemetry.py, /admin's Problems and Usage) ----------

export {
  OUT_OF_SYNC, TrackPick
};
