// Media Clips: Shared page pieces: speech-bubble pop-ups, the action bubble, bottom sheets and their Back step, API errors.

import {MotionTokens} from "./devpanel.js";
import {Motion} from "./shared.js";
import {Nav} from "./main.js";

const $app = document.getElementById("app");
const known = new Map();

// Speech-bubble pop-ups: every pop-up opened from an ⓘ or the search's
// spoiler eye. A pop-up with class "bubble" is shown and hidden by its own
// code (the hidden attribute); this places it whenever it shows:
// sized to what's inside (at most the column's width), a tail pointing at the
// button that opened it, above the button when there's no room below. It is
// drawn in the top layer (popover), so no box it sits in can clip it; it stays
// in its place in the page, so its clicks reach the same handlers.
const Bubble = (() => {
  const open = new Set(), canPop = typeof HTMLElement.prototype.showPopover === "function";
  const GAP = 10, EDGE = 8;
  const trigger = p => (p.id && document.querySelector(`[aria-controls="${p.id}"]`)) || p.previousElementSibling;
  function place(p) {
    const b = trigger(p);
    if (!b || !p.isConnected || !b.isConnected) return;
    const br = b.getBoundingClientRect();
    // In the top layer it would outlive a hidden screen or panel around it:
    // it follows its button's visibility instead (shown again when it is).
    const gone = !b.getClientRects().length;
    if (canPop && p.hasAttribute("popover")) {
      const on = p.matches(":popover-open");
      if (gone && on) try { p.hidePopover(); } catch (e) {}
      if (!gone && !on) try { p.showPopover(); } catch (e) {}
    }
    if (gone) return;
    // data-host: a closer box it shouldn't spill out of (the dialogue ⓘ: its card).
    const host = ((p.dataset.host && b.closest(p.dataset.host)) || (b.closest("main.home") && $app.querySelector(".bar")) || (b.closest("main.clipbox") && document.getElementById("clip"))
      || (b.closest("main.donebox") && document.getElementById("done")) || b.closest("main") || document.documentElement).getBoundingClientRect();
    const L = Math.max(EDGE, host.left + EDGE), R = Math.min(innerWidth - EDGE, host.right - EDGE);
    p.style.maxWidth = `${Math.max(160, R - L)}px`;
    const room = {below: innerHeight - br.bottom - GAP - EDGE, above: br.top - GAP - EDGE};
    // Measured at full height, then capped again: lifting the cap lets the
    // browser reset a scrolling bubble to its top, and this runs on any
    // change on the page, so a form scrolled inside (Report) would keep
    // snapping back. Its scroll is put back.
    const inner = p.querySelector(":scope > .bubble-in"), keep = inner ? inner.scrollTop : 0;
    p.style.setProperty("--bmax", "none");
    const h = p.offsetHeight, w = p.offsetWidth;
    // data-prefer="up": above whenever it fits there (a badge under the
    // preview pane: above covers the passive picture, below covers the
    // controls just tapped).
    let up = p.dataset.prefer === "up" ? h <= room.above || room.above > room.below
      : h > room.below && room.above > room.below;
    // data-lock-side: the side picked when it opened stays while it's open;
    // a taller view scrolls inside instead of flipping over the ⓘ (as when a
    // form opens in the dialogue ⓘ).
    if (p.hasAttribute("data-lock-side")) { if (p._side == null) p._side = up; else up = p._side; }
    p.style.setProperty("--bmax", `${Math.max(80, up ? room.above : room.below)}px`);
    const cx = br.left + br.width / 2;
    const left = Math.min(Math.max(cx - w / 2, L), Math.max(L, R - w));
    p.style.left = `${Math.round(left)}px`;
    p.style.top = `${Math.round(up ? br.top - GAP - Math.min(h, room.above) : br.bottom + GAP)}px`;
    p.style.setProperty("--tail-x", `${Math.round(Math.min(Math.max(cx - left, 16), w - 16))}px`);
    p.classList.toggle("up", up);
    if (inner && inner.scrollTop !== keep) inner.scrollTop = keep;
  }
  function sync(p) {
    if (p.classList.contains("scroll") && !p.querySelector(":scope > .bubble-in")) {
      const inner = document.createElement("div");
      inner.className = "bubble-in";
      inner.append(...p.childNodes);
      p.append(inner);
    }
    const show = !p.hidden && p.isConnected;
    if (show) {
      if (canPop) {
        if (!p.hasAttribute("popover")) p.setAttribute("popover", "manual");
        if (!p.matches(":popover-open")) try { p.showPopover(); } catch (e) {}
      }
      open.add(p);
      place(p);
    } else {
      open.delete(p);
      p._side = null;
      if (canPop && p.hasAttribute("popover") && p.matches(":popover-open")) try { p.hidePopover(); } catch (e) {}
    }
  }
  const all = () => { for (const p of [...open]) p.isConnected ? place(p) : open.delete(p); };
  let raf = 0;
  const soon = () => { if (!raf) raf = requestAnimationFrame(() => { raf = 0; all(); }); };
  // A bubble's own scroll doesn't move its button: no re-place for it.
  addEventListener("scroll", e => { if (!(e.target.closest && e.target.closest(".bubble"))) soon(); }, {capture: true, passive: true});
  addEventListener("resize", soon);
  if (window.visualViewport) visualViewport.addEventListener("resize", soon);
  // Shown, hidden, added or re-rendered, wherever its own code does it.
  new MutationObserver(recs => {
    for (const r of recs) {
      if (r.type === "attributes" && r.target.classList && r.target.classList.contains("bubble")) sync(r.target);
      for (const n of r.addedNodes || []) if (n.nodeType === 1)
        (n.classList.contains("bubble") ? [n] : n.querySelectorAll(".bubble")).forEach(sync);
    }
    for (const p of [...open]) if (!p.isConnected) open.delete(p);
    soon();                                  // content changed size: re-place
  }).observe(document.documentElement, {subtree: true, childList: true, attributes: true, attributeFilter: ["hidden"]});
  return {place: all};
})();
// The action bubble: Start here / End here (and Include line / Trim it out)
// for a tapped line or frame, in Find and Quick clip, as one small bubble
// pointing at what was tapped, instead of buttons growing open inside the
// row (which would resize the list every time) or laid over a frame. Placed
// by Bubble (below, or above when there's no room). Closes on a pick, a tap
// elsewhere, the same item tapped again (its owner does that) or its list
// scrolling away. One at a time.
const ActPop = (() => {
  let p = null, anchor = null, opts = null, sc = null, y0 = 0;
  function el_() {
    if (p && p.isConnected) return p;
    p = document.createElement("div");
    p.className = "note bubble actpop";
    p.id = "actPop";
    p.setAttribute("role", "group");
    p.setAttribute("aria-label", "Clip edges");
    p.hidden = true;
    document.body.appendChild(p);
    // A tap on one of its buttons doesn't take focus first (a field's keyboard closing would move the list under it).
    p.addEventListener("pointerdown", e => { if (e.target.closest("button")) e.preventDefault(); });
    p.addEventListener("click", e => {
      const b = e.target.closest("button[data-act]");
      if (!b || !opts) return;
      const o = opts;
      hide();
      o.onAct(b.dataset.act);
    });
    return p;
  }
  const onScroll = () => { if (sc && Math.abs(sc.scrollTop - y0) > 24) dismiss(); };
  // anchor: the row or frame; acts: [[act, label], …]; o: {onAct, onDismiss, scroller, rows, head, up}.
  // rows (Refine's cut-off note): [{label, acts}, …], one labelled row each, in place of acts.
  // Shown again for the same key after a redraw: only re-pointed at the new element.
  function show(a, acts, o) {
    const row = (xs, c = "", lab = "") => `<span class="lact${c}">${lab ? `<b class="lact-lab">${lab}</b>` : ""}${xs.map(([k, t]) => `<button type="button" data-act="${k}">${t}</button>`).join("")}</span>`;
    // head (the cut-off warning): a line saying what the bubble is about, above the buttons.
    const q = el_(), html = (o.head ? `<span class="lact-head">${esc(o.head)}</span>` : "") + (o.rows ? o.rows.map(r => row(r.acts, " lrow", r.label)).join("")
      : row(acts) + ((o.more || []).length ? row(o.more, " lact-more") : ""));
    if (anchor && anchor !== a) anchor.removeAttribute("aria-controls");
    if (anchor !== a && sc && sc === (o.scroller || null)) y0 = sc.scrollTop;   // the scroll allowance counts from the new item
    anchor = a;
    opts = o;
    a.setAttribute("aria-controls", "actPop");
    if (q.innerHTML !== html) q.innerHTML = html;
    if (o.up) q.dataset.prefer = "up"; else delete q.dataset.prefer;   // above its anchor when it fits (the cut-off note)
    if (sc !== (o.scroller || null)) {
      if (sc) sc.removeEventListener("scroll", onScroll);
      sc = o.scroller || null;
      if (sc) { y0 = sc.scrollTop; sc.addEventListener("scroll", onScroll, {passive: true}); }
    }
    q.hidden = false;
    Bubble.place();
  }
  function hide() {
    if (anchor) anchor.removeAttribute("aria-controls");
    if (sc) sc.removeEventListener("scroll", onScroll);
    anchor = null; opts = null; sc = null;
    if (p) p.hidden = true;
  }
  function dismiss() { const o = opts; hide(); if (o && o.onDismiss) o.onDismiss(); }
  document.addEventListener("pointerdown", e => {
    if (!p || p.hidden) return;
    if (p.contains(e.target) || (anchor && anchor.contains(e.target))) return;
    dismiss();
  }, true);
  // Keyboard: Tab from the item goes into the bubble (it
  // lives at the end of the page); Escape closes it, back on the item.
  document.addEventListener("keydown", e => {
    if (!p || p.hidden || !anchor) return;
    if (e.key === "Escape") { const a = anchor; e.preventDefault(); e.stopPropagation(); dismiss(); a.focus({preventScroll: true}); }
    else if (e.key === "Tab" && !e.shiftKey && anchor.contains(document.activeElement)) {
      const b = p.querySelector("button");
      if (b) { e.preventDefault(); b.focus({preventScroll: true}); }
    }
  }, true);
  addEventListener("hashchange", () => hide());
  return {show, hide, dismiss, isOpen: () => !!(p && !p.hidden), anchor: () => anchor};
})();
// Adjust clip: {back, id} of the temporary clip being adjusted. The next
// export from its Clip screen replaces it (the server deletes it once the
// new one is done); Reset or leaving for anywhere but that Clip screen or a
// Done screen drops the link, and the clip stays.
let adjusting = null;
const setAdjusting = v => { adjusting = v; };   // for the modules that change it
addEventListener("hashchange", () => {
  const h = location.hash;
  // (#/clip/lib/RK?again=1: the same clip's item after its session moved on.)
  if (adjusting && !h.startsWith("#/done/") && h !== `#/clip/${adjusting.back}`
      && !(adjusting.rk && h === `#/clip/lib/${adjusting.rk}?again=1`)) adjusting = null;
});
// row_id -> history row, so the Clip header can say when it was watched

// ---------- helpers ----------

const esc = s => String(s ?? "").replace(/[&<>"']/g,
  ch => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[ch]));

class ApiError extends Error {
  constructor(msg, status, body) { super(msg); this.status = status; this.body = body; }
}

// Pickers (every dropdown in the page: one way to choose everywhere). In the
// track pickers, what Media Clips worked out about a track ("JPN Voices →
// ENG text") is kept apart from the file's own track names, or it reads like
// one of them.
// A <select data-pick> stays in the page as the value holder (its change
// listeners and .value untouched); a button shows the picked track and opens
// a bottom sheet of the tracks. Each <option> carries data-main (the file's
// facts: "English · PGS (image)"), data-tag (Media Clips' word, drawn as a
// pill) and data-note (the file's own title, forced; grey). A native list
// can only hold plain text, hence the sheet.
// ---------- Sheets: swipe down to close, and a Back step of their own ----------
// One rule for every bottom sheet: Clip options, the pickers, the ⋯ sheets
// and the Season / Show jump. Touch only: a mouse closes with the sheet's
// own close or Escape. A drag starts on the header (o.head) always; on the
// body only when its scroller (o.scroller) is at its top; never on a control
// whose drag or text is its own (o.nodrag). Follows the finger; let go past a
// third of the sheet or with a flick and it slides out and o.close() runs,
// else it springs back. A tap that turned into a drag doesn't also pick the
// row it started on.
function sheetSwipe(b, {head, scroller = () => b, nodrag = "input, textarea, select, [role=slider]", close}) {
  let y0 = 0, x0 = 0, t0 = 0, dy = 0, state = null, dragged = 0;   // state: null | "maybe" | "drag" | "no"
  b.addEventListener("touchstart", e => {
    if (e.touches.length !== 1) { state = "no"; return; }
    const t = e.target, p = e.touches[0], r = b.getBoundingClientRect();
    if (p.clientY < r.top || p.clientY > r.bottom || p.clientX < r.left || p.clientX > r.right) { state = "no"; return; }   // a dialog's dim
    const top = t === b || !!t.closest(head);
    if (t.closest(nodrag) || (!top && (scroller() || b).scrollTop > 0)) { state = "no"; return; }
    state = "maybe"; y0 = p.clientY; x0 = p.clientX; t0 = performance.now(); dy = 0;
  }, {passive: true});
  b.addEventListener("touchmove", e => {
    if (state === "no" || state == null) return;
    const y = e.touches[0].clientY - y0, x = e.touches[0].clientX - x0;
    if (state === "maybe") {
      if (Math.abs(x) > Math.abs(y) && Math.abs(x) > 8) { state = "no"; return; }
      if (y < -4) { state = "no"; return; }                 // upward: the body scrolls
      if (y < 8) { if (y > 0) e.preventDefault(); return; } // the body is at its top: don't let the page take it
      state = "drag";
      b.getAnimations().forEach(a => a.cancel());
    }
    e.preventDefault();                                     // no scroll, no pull-to-refresh
    dy = Math.max(0, y);
    b.style.transform = `translateY(${dy}px)`;
  }, {passive: false});
  const end = () => {
    if (state !== "drag") { state = null; return; }
    state = null;
    dragged = performance.now();
    const h = b.getBoundingClientRect().height || 1, v = dy / Math.max(1, performance.now() - t0);
    const reduced = Motion.reduced();
    if (dy > h / 3 || (v > 0.6 && dy > 24)) {
      const D = reduced ? 0 : Motion.ms("base");
      const a = b.animate([{transform: `translateY(${dy}px)`}, {transform: `translateY(${h + 24}px)`}],
                          {duration: D, easing: MotionTokens.curve("in"), fill: "forwards"});
      // A sheet that's kept and opened again (the pickers) comes back in place.
      const done = () => { close(); a.cancel(); b.style.transform = ""; };
      a.finished.then(done, done);
    } else {
      b.animate([{transform: `translateY(${dy}px)`}, {transform: "none"}], {duration: Motion.ms("base"), easing: Motion.EASE});
      b.style.transform = "";
    }
    dy = 0;
  };
  b.addEventListener("touchend", end);
  b.addEventListener("touchcancel", end);
  b.addEventListener("click", e => {
    if (performance.now() - dragged < 400) { e.preventDefault(); e.stopImmediatePropagation(); }
  }, true);
}
// A sheet's own step in the history, so the phone's Back closes it rather
// than leaving the screen. take: the entry on top belongs to a sheet this
// one replaces (Clip options → the Season / Show jump), so it becomes this
// one's instead of adding a second. onBack runs when Back lands under it.
// Returns {close, leave, drop, own}: close(then) steps back off the entry
// (the sheet closed by a tap) and runs then once that's landed (a redraw
// during the step back could leave it behind); leave(href) goes to another
// screen in the entry's place, so the next Back from there comes back to the
// screen under the sheet, not to the sheet; drop forgets it (the screen
// changed); own: its entry is the one on top.
const SheetStep = (() => {
  let seq = 0;
  function open(onBack, take = false) {
    const id = ++seq;
    let on = true;
    try {
      // eslint-disable-next-line no-unused-vars -- tsheet is dropped from the state on purpose
      if (take) { const {tsheet, ...s} = history.state || {}; history.replaceState({...s, sheet: id}, ""); }
      else Nav.pushSame({sheet: id});
    } catch { on = false; }
    const pop = () => {
      if ((history.state || {}).sheet === id) return;        // a picker on top stepping back to this sheet
      off();
      onBack();
    };
    function off() { if (!on) return; on = false; removeEventListener("popstate", pop); }
    if (on) addEventListener("popstate", pop);
    const mine = () => (history.state || {}).sheet === id;
    return {
      close(then) {
        const m = on && mine();
        off();
        if (!m) { if (then) then(); return; }
        if (then) {
          let t = 0;
          const landed = () => { clearTimeout(t); removeEventListener("popstate", landed); then(); };
          addEventListener("popstate", landed);
          t = setTimeout(landed, 600);                         // no popstate came (a browser that skipped it)
        }
        history.back();
      },
      leave(href) {
        const m = on && mine();
        off();
        if (!m) { location.hash = href; return; }
        if ((location.hash || "#/") === href) history.back();  // already there: just off the sheet's step
        else Nav.replace(href);
      },
      drop: off,
      own: () => on && mine(),
    };
  }
  return {open};
})();

// The Clip screen scrolls in its own box, main, not the page (in a phone's
// browser tab the address bar slides in and out as the page scrolls, which
// changes the screen's height under the Export bar's filler). Code that
// reads or moves the screen's scroll goes through these, so it works on the
// box there and on the page elsewhere.
const boxed = () => $app.classList.contains("clipbox");
const pageTo = o => (boxed() ? $app : window).scrollTo(o);
// Exact, not clientHeight (100dvh on a 3x screen is a fraction, e.g. 859.66,
// and clientHeight rounds it up to 860; anything sized to 860 overflows by a
// third of a pixel, and a scroll bar shows).
const pageH = () => (boxed() ? $app.getBoundingClientRect().height : innerHeight);
// A rect's top in the scroll's own coordinates (0 = the top of what scrolls).
const pageTop = r => (boxed() ? r.top - $app.getBoundingClientRect().top + $app.scrollTop : r.top + scrollY);

export {
  $app, ActPop, adjusting, ApiError, Bubble, boxed, esc, known, pageH, pageTo, pageTop, setAdjusting, SheetStep, sheetSwipe
};
