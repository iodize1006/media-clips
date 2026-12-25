// Media Clips: Text matching, icons, keyboard-aware scrolling and segmented switches.

import "./history.js";   // load order
import {$app, esc} from "./core.js";
import {Motion} from "./shared.js";

// Normalized matching: case, punctuation, curly vs straight quotes and
// whitespace ignored. Library search's rules: a match starts at the start
// of a word (the last word typed may be a prefix), so "hel" doesn't light
// "t*he L*uck". Then, only when the query has a space, a second pass with
// spaces dropped, so "every one" finds "Everyone" (from a word's start too).
// Returns [start, end) ranges in the original text.
function normText(text, keepSpaces) {
  let n = "";
  const map = [];
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (/\s/.test(c)) { if (keepSpaces && n && !n.endsWith(" ")) { n += " "; map.push(i); } }
    else if (/[\p{L}\p{N}]/u.test(c)) { n += c.toLowerCase(); map.push(i); }
  }
  if (n.endsWith(" ")) { n = n.slice(0, -1); map.pop(); }
  return {n, map};
}
function findIn(text, q) {
  const spaced = /\S\s+\S/.test(q.trim());
  for (const keep of spaced ? [true, false] : [true]) {
    const Q = normText(q, keep).n;
    if (!Q) return [];
    const T = normText(text, keep), out = [];
    // A word starts where the original's character before isn't a letter or
    // digit (so "man" finds Lantern-Man); apostrophes stay inside a word.
    const atWord = i => { const c = text[T.map[i] - 1]; return !c || !/[\p{L}\p{N}'\u2019]/u.test(c); };
    for (let i = T.n.indexOf(Q); i >= 0; i = T.n.indexOf(Q, i + 1)) {
      if (!atWord(i)) continue;
      out.push([T.map[i], T.map[i + Q.length - 1] + 1]);
      i += Q.length - 1;
    }
    if (out.length) return out;
  }
  return [];
}
// The text with its matches marked (curK: the current one, solid).
function markMatches(text, ranges, curK = -1) {
  let h = "", p = 0;
  ranges.forEach(([a, b], k) => {
    h += esc(text.slice(p, a)) + `<mark${k === curK ? ' class="cur"' : ""}>${esc(text.slice(a, b))}</mark>`;
    p = b;
  });
  return (h + esc(text.slice(p))).replace(/\n/g, "<br>");
}

const INFO_SVG = `<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" stroke-width="2"/><path d="M12 11v6M12 7.5v.5" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/></svg>`;
// The filled variant: a solid disc with the "i" cut out, for a badge (the
// corner of a greyed Find), where a stroked ring would sit inside the
// badge's own ring. The "i" is the page colour, so it reads as a cut-out.
const INFO_FILL = `<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><circle cx="12" cy="12" r="10" fill="currentColor"/><path d="M12 11v6M12 7.5v.5" stroke="var(--bg)" stroke-width="2.4" stroke-linecap="round"/></svg>`;
const XSVG = `<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"
  stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/></svg>`;
// Find's view switcher, 32-unit box, 2.4 strokes as the search glass.
// Frames: a stack of two picture frames, a peak and a sun in the front one
// (a 2x2 grid reads as "apps", its pictures only 3 px dots). Dialogue:
// quotation marks and lines (plain lines only read as dialogue once the
// list has been seen).
const SW_FRAMES = (s = 29) => `<svg viewBox="0 0 32 32" width="${s}" height="${s}" aria-hidden="true"><g fill="none" stroke="currentColor" stroke-width="2.4" stroke-linejoin="round" stroke-linecap="round">
  <path d="M9 4.5h16.5a2.5 2.5 0 0 1 2.5 2.5v13"/><rect x="4" y="9" width="19.5" height="17.5" rx="2.5"/></g>
  <g fill="currentColor"><path d="M5.2 25.3l6.2-4.7 4.7 2.7 2.3-1.4 3.9 3.4z"/><circle cx="17.6" cy="14.6" r="2"/></g></svg>`;
const SW_LINES = (s = 29) => `<svg viewBox="0 0 32 32" width="${s}" height="${s}" aria-hidden="true"><path fill="currentColor" d="M3 6.5h4.6v4.4c0 3-1.4 5-4.2 5.8l-.6-1.6c1.5-.6 2.3-1.6 2.4-3.1H3zM9.8 6.5h4.6v4.4c0 3-1.4 5-4.2 5.8l-.6-1.6c1.5-.6 2.3-1.6 2.4-3.1H9.8z"/>
  <path d="M19 8h9M19 14h7M4 21h24M4 27h16" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/></svg>`;
// Full screen and back: Find's card over the screen. Its own icon, not
// Expand's four corners: two lines with arrows pushing out top and bottom;
// collapse, the arrows pointing in.
const FULL_SVG = (on, s = 19) => `<svg viewBox="0 0 24 24" width="${s}" height="${s}" aria-hidden="true"><path d="${on
  ? "M5 10.5h14M5 13.5h14M12 2.5v5.5M9 5l3 3 3-3M12 21.5V16M9 19l3-3 3 3" : "M5 10.5h14M5 13.5h14M12 9V2.5M9 5.5l3-3 3 3M12 15v6.5M9 18.5l3 3 3-3"}" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
const CHEV_L = `<svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true"><path d="M15 6l-6 6 6 6"
  fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
const CHEV = up => `<svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true"><path d="${up ? "M6 15l6-6 6 6" : "M6 9l6 6 6-6"}"
  fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg>`;

// Space added under the page (px) for a search field to hold its place on
// focus. Nothing adds any; resetSpacer clears any left on a screen change.
const Spacer = {anchor: null, end: null, px: 0, at: null};
function resetSpacer() {
  Spacer.anchor = Spacer.end = Spacer.at = null;
  Spacer.px = 0;
  $app.style.paddingBottom = "";
}
// A segmented switch's highlight (Find | Refine, Start | End, Video | GIF,
// Quick clip's Dialogue | Frames): a rounded piece under the picked button
// that slides to it (D ms). from: where it was, when the switch was redrawn.
function slideSeg(seg, sel, D = 0, from = null) {
  const ind = seg && seg.querySelector(".seg-ind"), b = ind && seg.querySelector(`button${sel}`);
  if (!b || !b.offsetWidth) return;
  if (!from) from = D && seg.classList.contains("ind") ? ind.getBoundingClientRect() : null;
  const x = b.offsetLeft, w = b.offsetWidth;
  if (ind.style.left !== `${x}px` || ind.style.width !== `${w}px`) Object.assign(ind.style, {left: `${x}px`, width: `${w}px`});
  seg.classList.add("ind");
  if (!from || !D || Motion.reduced()) return;
  const to = ind.getBoundingClientRect();
  if (Math.abs(from.left - to.left) < .5) return;
  // Moved with left and width (not a scale), so the rounded corners hold their shape.
  ind.animate([{left: `${from.left - to.left + x}px`, width: `${from.width}px`}, {left: `${x}px`, width: `${w}px`}],
              {duration: D, easing: Motion.EASE});
}

// The page held still under a sheet, on iPhone (with the keyboard up, a
// swipe that runs off the end of Find's list, or the tap into a caption
// field, slides the whole page, and a sheet can only chase where it goes, a
// frame or more behind, so the Clip screen shows through). As React Aria's
// usePreventScroll does it (Adobe, Apache 2.0; as of November 2026): stop
// the page moving rather than follow it.
//  1. The page itself doesn't scroll (overflow hidden).
//  2. A drag that isn't in a list that can scroll is never the page's.
//  3. No scroll chains to the page from a list at its end. iOS 26 only
//     honours overscroll-behavior set before the finger lands, so it goes
//     on every element while the lock is held.
//  4. A tap into a field focuses it from here, moved far off for one frame
//     so Safari sees nothing to bring into view and doesn't slide the
//     page to it (also on the keyboard's ‹ › field arrows). The sheet then
//     sits on the keyboard by its height alone.
// iPhone and iPad only; other browsers: nothing (Android resizes the page for its keyboard).
// Held by count, so two sheets share one lock. Returns the release.
const isIOS = () => /iP(hone|od|ad)/.test(navigator.platform || navigator.userAgent)
  || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
const PageLock = (() => {
  let n = 0, undo = null;
  const typed = t => t instanceof HTMLTextAreaElement || (t instanceof HTMLInputElement
    && !["checkbox", "radio", "range", "color", "file", "button", "submit", "reset", "image"].includes(t.type));
  // The nearest box that can scroll now, either way (it overflows on an
  // axis whose overflow scrolls).
  const scroller = t => {
    for (let n = t instanceof Element ? t : t && t.parentElement; n && n !== document.body && n !== document.documentElement; n = n.parentElement) {
      const c = getComputedStyle(n), ok = o => o === "auto" || o === "scroll";
      if ((ok(c.overflowY) && n.scrollHeight > n.clientHeight + 1) || (ok(c.overflowX) && n.scrollWidth > n.clientWidth + 1)) return n;
    }
    return null;
  };
  // Off-screen for the moment it takes focus, then its own transform back.
  const offFrame = t => {
    const was = t.style.transform;
    t.style.transform = "translateY(-2000px)";
    requestAnimationFrame(() => { t.style.transform = was; });
  };
  function on() {
    const html = document.documentElement, was = html.style.overflow;
    html.style.overflow = "hidden";
    // The Clip screen scrolls in its own box: held too.
    const bx = $app.classList.contains("clipbox") ? $app : null, bxWas = bx ? bx.style.overflowY : "";
    if (bx) bx.style.overflowY = "hidden";
    const style = document.createElement("style");
    style.textContent = "@layer { * { overscroll-behavior: contain; } }";
    document.head.prepend(style);
    let box = null, free = false, x0 = 0, y0 = 0, t0 = 0, moved = false;
    const start = e => {
      const t = e.target, p = e.touches[0];
      box = scroller(t);
      x0 = p ? p.clientX : 0; y0 = p ? p.clientY : 0; t0 = performance.now(); moved = false;
      const sel = getSelection();
      free = (e.touches && e.touches.length > 1) || (t instanceof HTMLInputElement && t.type === "range")
        || (sel && !sel.isCollapsed && sel.containsNode(t, true))
        || (typed(t) && document.activeElement === t && t.selectionStart < t.selectionEnd);
    };
    const move = e => {
      const p = e.touches[0];
      if (p && Math.hypot(p.clientX - x0, p.clientY - y0) > 10) moved = true;
      if (free || e.touches.length > 1) return;
      if (!box) e.preventDefault();
    };
    // A plain tap that would focus a field: done here, without the slide. Not
    // a drag that started on a field (a scroll of the sheet), a long press
    // (the caret goes where it's held), or a field already focused (moving
    // the caret, selecting).
    const end = e => {
      const t = e.target;
      if (!typed(t) || t.disabled || t.readOnly || document.activeElement === t || e.changedTouches.length !== 1) return;
      if (moved || performance.now() - t0 > 500 || !e.cancelable) return;
      e.preventDefault();
      offFrame(t);
      t.focus({preventScroll: true});
      try { const k = t.value.length; t.setSelectionRange(k, k); } catch { /* number fields */ }
    };
    // Focus that came another way (the keyboard's ‹ › arrows): off-screen for a frame too.
    const focus = e => { if (typed(e.target) && !e.target.style.transform.includes("-2000px")) offFrame(e.target); };
    const opt = {capture: true, passive: false};
    document.addEventListener("touchstart", start, {capture: true, passive: true});
    document.addEventListener("touchmove", move, opt);
    document.addEventListener("touchend", end, opt);
    document.addEventListener("focus", focus, true);
    return () => {
      html.style.overflow = was;
      if (bx) bx.style.overflowY = bxWas;
      style.remove();
      document.removeEventListener("touchstart", start, {capture: true, passive: true});
      document.removeEventListener("touchmove", move, opt);
      document.removeEventListener("touchend", end, opt);
      document.removeEventListener("focus", focus, true);
    };
  }
  return {
    force: false,   // headless checks: act as iOS
    hold() {
      if (!PageLock.force && !isIOS()) return () => {};
      if (n++ === 0) undo = on();
      let done = false;
      return () => { if (done) return; done = true; if (--n === 0 && undo) { undo(); undo = null; } };
    },
    get held() { return n > 0; },
  };
})();

// Sheets that follow the visible area (Find's search, the Clip options
// sheet): iOS Safari slides the page while its keyboard opens or closes
// and only reports the final size at the end, so a sheet placed by the
// size it last reported sits behind the keyboard for half a second, then
// jumps. Re-fit every frame for a while after a field in the box gains or
// loses focus. Returns a function that stops it.
function followKeyboard(box, fit, ms = 900) {
  let until = 0, raf = 0;
  const tick = () => { raf = 0; if (!box.isConnected) return; fit(); if (performance.now() < until) raf = requestAnimationFrame(tick); };
  const go = e => {
    const t = e.target;
    if (!t || !(t.tagName === "INPUT" || t.tagName === "TEXTAREA")) return;
    until = performance.now() + ms;
    if (!raf) raf = requestAnimationFrame(tick);
  };
  box.addEventListener("focusin", go);
  box.addEventListener("focusout", go);
  return () => { box.removeEventListener("focusin", go); box.removeEventListener("focusout", go); if (raf) cancelAnimationFrame(raf); raf = 0; };
}

export {
  CHEV, CHEV_L, findIn, followKeyboard, FULL_SVG, INFO_FILL, INFO_SVG, markMatches, normText, PageLock, resetSpacer,
  slideSeg, Spacer, SW_FRAMES, SW_LINES, XSVG
};
