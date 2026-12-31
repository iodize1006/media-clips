// Media Clips: Clip screen: Start and End, the pinned Export bar, length limits.

import {
  confirmFit, GIF_LEN, GIF_MAX, isGif, MIN_LEN, renderAttrib, renderLines, syncSave
} from "./export.js";   // load order
import {$app, pageH, pageTo, pageTop} from "../core.js";
import {shortTime} from "../util.js";
import {endWithin, holdEdge, limitsOf, Motion, tapFit} from "../shared.js";
import {Spacer} from "../ui.js";
import {DEFAULT_LEN, drafts, el, memo, onScreen, PAD_MAX, PAD_MIN, st} from "./clip.js";
import {phSync} from "./preview.js";
import {barRest, barSync, releaseSnap, snapEnsure, snapS, snapTicks, spansCover, updateTiles} from "./refine.js";
import {dlgMode, dlgStrip, framesSync, unavailSync} from "./find.js";
import {FindFull, fPaint, fSet, fv} from "./frames.js";
import {dCenterSel, dPaint, dPlace, dRender, dScrub, dSearchRow, goDraw, segInd, WIDE} from "./lines.js";

// ----- range state -----

// Refine's window: the whole clip at rest, with room either side, so both
// edges and the playhead are always on the bar. A clip up to EDGE_FIT s gets
// its own length as room (PAD_MIN to PAD_MAX s); a longer one gets 15% of
// its length (3 s to PAD_MAX). On any clip, an edge held still for HOLD_MS
// while dragged zooms the bar to a third of the view, at most EDGE_W s,
// round it (the edge staying under the finger): live snapping and cut ticks
// to set it to the frame; letting go zooms back out. A fast drag stays at
// the whole-clip scale and snaps on release.
const EDGE_FIT = 20, EDGE_W = 16, HOLD_MS = 300;
const longClip = () => !!st && !!st.zoom && !st.unset && st.end - st.start > EDGE_FIT;
const edgeMode = () => !!st && !!st.zoom && !st.unset && !!st.hz;     // zoomed in on a held edge
function rezoom() {
  if (st.zoom && edgeMode()) return;            // the held edge's window: the drag owns it
  if (st.zoom) {
    const span = st.end - st.start;
    st.pad = longClip() ? Math.min(PAD_MAX, Math.max(3, span * .15)) : Math.min(PAD_MAX, Math.max(PAD_MIN, span));
    st.w0 = Math.max(0, st.start - st.pad);
    st.w1 = Math.min(st.dur, st.end + st.pad);
  } else {
    st.w0 = 0; st.w1 = st.dur;
  }
}

// The window glide: the card's window moves between two spans over Motion.ms("base") (200 ms)
// (handles slide, the selection stretches), the strip kept up meanwhile.
// Used by Pick new spot (out to the whole item) and Cancel (back in).
// The selection was moved or resized: the card's window glides to its new
// framing (handles slide, the bar rescales) instead of jumping there.
// endReframe() jumps to where it was going (before anything else moves the
// window: a new drag, a zoom, Pick new spot).
// edge ({which, from}): that edge just moved from `from` (a step arrow);
// it's drawn gliding from there in step with the window, so it never sits
// at the card's side between (otherwise a jump to a cut outside the window
// puts Start against the card's edge for a moment, and its arrows flip
// above it and back).
function reframe(edge = null) {
  const from = [st.w0, st.w1];
  rezoom();
  const to = [st.w0, st.w1];
  if (Motion.reduced() || (from[0] === to[0] && from[1] === to[1])) { st.reframe = null; update(); return; }
  const mine = st, job = st.reframe = {to};
  st.w0 = from[0]; st.w1 = from[1];
  const sh = edge && !st.show ? st.show = {which: edge.which, t: edge.from, step: true} : null;
  const t0 = performance.now(), D = Motion.ms("base");
  const step = now => {
    if (st !== mine || st.reframe !== job) { if (sh && st && st.show === sh) st.show = null; return; }
    const q = Math.min(1, (now - t0) / (D || 1)), k = Motion.ease(q);
    st.w0 = from[0] + (to[0] - from[0]) * k;
    st.w1 = from[1] + (to[1] - from[1]) * k;
    if (sh && st.show === sh) {
      sh.t = edge.from + ((sh.which === "end" ? st.end : st.start) - edge.from) * k;
      if (q >= 1) st.show = null;
    }
    // Only the timeline's window moves: the dialogue side (wide) keeps its own
    // eased snap instead of being redrawn, and restarted, every frame.
    st.tlOnly = true; update(); st.tlOnly = false;
    if (q < 1) requestAnimationFrame(step);
    else st.reframe = null;
  };
  update();
  requestAnimationFrame(step);
}
function endReframe() {
  if (st && st.reframe) { [st.w0, st.w1] = st.reframe.to; st.reframe = null; }
}

function glide(from, to, done) {
  endReframe();
  const mine = st;
  st.gliding = true;
  st.keepStrip = true;
  const t0 = performance.now(), D = Motion.ms("base");
  const step = now => {
    if (st !== mine) return;
    const q = Math.min(1, (now - t0) / (D || 1)), k = 1 - (1 - q) ** 3;
    st.w0 = from[0] + (to[0] - from[0]) * k;
    st.w1 = from[1] + (to[1] - from[1]) * k;
    if (q < 1) { update(); requestAnimationFrame(step); return; }
    st.w0 = to[0]; st.w1 = to[1];
    st.gliding = false;
    st.keepStrip = false;
    done();
  };
  requestAnimationFrame(step);
}

// A copy of the strip flown from one box to another ({x, y, w}: where the
// strip element sits, or a function re-read every frame). cls0 -> cls1
// reshape it on the way (see .strip.flying in the CSS), so its line
// becomes the card's bar or the big bar, markers and selection riding along.
// opts: delay (it waits at its start box, drawn), job (job.dead = true
// drops it at once), copy ({node, w}: a copy of the strip taken earlier,
// when the real one is about to be hidden and would measure 0).
function flyStrip(cls0, cls1, from, to, duration = Motion.ms("move"), {delay = 0, job = null, copy = null} = {}) {
  const W0 = copy ? copy.w || 1 : el.strip.getBoundingClientRect().width || 1;
  const c = copy ? copy.node : el.strip.cloneNode(true);
  c.removeAttribute("id");
  c.querySelectorAll("[id]").forEach(n => n.removeAttribute("id"));
  c.setAttribute("aria-hidden", "true");
  c.hidden = false;
  c.style.visibility = "visible";
  c.style.width = `${W0}px`;
  const pk = st.lastTouch === "strip" ? " picked" : "";   // a blue strip stays blue on the way
  c.className = `strip flying ${cls0}${pk}`;
  c.style.setProperty("--fly", `${duration}ms`);       // the CSS reshaping keeps time with the move
  const box = b => (typeof b === "function" ? b() : b);
  const place = k => {
    const a = box(from), b = box(to), L = (u, v) => u + (v - u) * k;
    c.style.transform = `translate(${L(a.x, b.x)}px, ${L(a.y, b.y)}px) scaleX(${L(a.w, b.w) / W0})`;
  };
  place(0);
  document.body.appendChild(c);
  c.getBoundingClientRect();                // start from cls0, then let the CSS reshape it
  c.className = `strip flying ${cls1}${pk}`;
  if (delay) c.style.setProperty("--fly-delay", `${delay}ms`);
  return new Promise(done => {
    const t0 = performance.now() + delay;
    const step = now => {
      if (job && job.dead) { c.remove(); done(); return; }
      const q = Math.min(1, Math.max(0, (now - t0) / (duration || 1)));
      place(job && job.ease ? job.ease(q) : q < .5 ? 4 * q ** 3 : 1 - (-2 * q + 2) ** 3 / 2);
      if (q < 1) requestAnimationFrame(step);
      else { c.remove(); done(); }
    };
    requestAnimationFrame(step);
  });
}
// The card's bar <-> the big Tap where clip starts bar, in one move (Pick
// new spot; Cancel and the first tap go backwards). A copy of the big strip
// (the whole item, stop markers on it) starts out drawn as the card's bar:
// stretched so the card's window fills the card's track, clipped to it,
// the selection on it. Over one move the clip opens out to the whole item,
// the selection fills the line, and the line reshapes into the big bar.
// card: {box() -> track rect, w0, w1, start, end}; big: a strip box or box().
// selColor {card, big}: the selection's colour at each end (blue fading to
// orange when what was picked goes away; blue throughout when the blue tap
// marker becomes the selection).
function flyBar(card, big, toBig, selColor = null, duration = Motion.SWAP_MS, {noMarker = false} = {}) {
  const D = st.dur, W0 = el.strip.getBoundingClientRect().width || 1;
  const c = el.strip.cloneNode(true);
  c.removeAttribute("id");
  c.querySelectorAll("[id]").forEach(n => n.removeAttribute("id"));
  c.setAttribute("aria-hidden", "true");
  c.hidden = false;
  c.style.visibility = "visible";
  c.style.setProperty("--fly", `${duration}ms`);
  c.style.setProperty("--fly-ease", Motion.EASE);
  // Positions in % of the strip, so markers keep their own size however wide it gets.
  c.querySelectorAll(".mk").forEach(m => {
    for (const k of ["left", "width"]) if (m.style[k].endsWith("px")) m.style[k] = `${parseFloat(m.style[k]) / W0 * 100}%`;
  });
  const sel = c.querySelector(".sel"), line = c.querySelector(".line"), scrub = c.querySelector(".scrubmk");
  // The stop marker is redrawn from its real times every frame. Its copy
  // from the strip carries the strip's minimum width (8 px, so it shows on a
  // long film), which the card's stretch would blow up to a wide band that
  // snaps back at the end. So the minimum applies in step with the move:
  // none at the card's end (as the card draws it), full at the big bar's.
  const mkEl = c.querySelector(".mk"), mkr = noMarker ? null : st.marker;
  if (noMarker && mkEl) mkEl.hidden = true;        // the rough strip brings it instead
  // Pick new spot: no selection on the moving bar at all; its fill would
  // read as a second bar with square ends. Only the rounded line moves and reshapes.
  // (Cancel / first tap keep it: the selection grows back as it lands.)
  sel.hidden = toBig;
  c.querySelector(".win").hidden = true;
  line.style.right = "auto";
  const fa = card.w0 / D, fb = card.w1 / D, s0 = card.start / D, s1 = card.end / D;
  const box = b => (typeof b === "function" ? b() : b);
  const CARD = "strip flying bar-move big as-card", BIG = "strip flying bar-move big";
  // The visible bar's ends travel straight from the card's track to the
  // big bar, while the stretch of the item shown in it opens from the
  // card's window to the whole; the strip behind is sized to match and
  // clipped to the visible part, so nothing reaches past the page.
  const place = k => {
    const u = toBig ? k : 1 - k;                     // 0 = the card's bar, 1 = the big bar
    const r = card.box(), b = box(big), L = (p, q) => p + (q - p) * u;
    const vx = L(r.x, b.x), vw = L(r.w, b.w), va = L(fa, 0), vb = L(fb, 1);
    const w = vw / Math.max(1e-6, vb - va);
    c.style.width = `${w}px`;
    c.style.transform = `translate(${vx - va * w}px, ${L(r.y, b.y)}px)`;
    c.style.clipPath = `inset(-40px ${(1 - vb) * w}px -40px ${va * w}px)`;
    // The line is drawn only over the visible stretch, so its ends stay
    // rounded all the way: the big bar's 8 px easing to the card track's 6.
    line.style.left = `${va * 100}%`;
    line.style.width = `${(vb - va) * 100}%`;
    line.style.borderRadius = `${L(6, 8)}px`;
    sel.style.borderRadius = `${L(0, 8)}px`;
    if (scrub) scrub.style.opacity = String(u);    // the blue tap marker fades on the way into the card
    if (mkEl && mkr) {
      if (mkr.exact) { mkEl.style.left = `${mkr.t / D * w}px`; mkEl.style.width = ""; }
      else {
        const mid = (mkr.lo + mkr.hi) / 2 / D * w, mw = Math.max((mkr.hi - mkr.lo) / D * w, 8 * u);
        mkEl.style.left = `${mid - mw / 2}px`;
        mkEl.style.width = `${mw}px`;
      }
    }
    // Pick new spot: the selection fills the line early on. Cancel / first
    // tap: it shrinks back evenly over the whole move, landing exactly as
    // the bar does (no late narrowing after it arrives).
    const f = toBig ? Math.min(1, u / .7) : u;
    sel.style.left = `${s0 * (1 - f) * 100}%`;
    sel.style.width = `${(s1 - s0 + (1 - (s1 - s0)) * f) * 100}%`;
    sel.style.opacity = String(1 - Math.min(1, Math.max(0, (u - .7) / .3)));   // then gives way to the big bar
    if (selColor) {
      const a = rgbOf(selColor.card), b2 = rgbOf(selColor.big);
      sel.style.backgroundColor = `rgb(${L(a[0], b2[0])}, ${L(a[1], b2[1])}, ${L(a[2], b2[2])})`;
    }
  };
  c.className = toBig ? CARD : BIG;
  place(0);
  document.body.appendChild(c);
  c.getBoundingClientRect();
  c.className = toBig ? BIG : CARD;
  return new Promise(done => {
    const t0 = performance.now();
    const step = now => {
      const q = Math.min(1, (now - t0) / (duration || 1));
      place(Motion.ease(q));
      if (q < 1) requestAnimationFrame(step);
      else { c.remove(); done(); }
    };
    requestAnimationFrame(step);
  });
}

const rgbOf = c => (String(c).match(/[\d.]+/g) || [0, 0, 0]).map(Number);

// Tap where clip starts -> a selection (first tap, Set, Cancel), in one
// move: the big bar shrinks back into the card's bar while the card slides
// down to uncover the rough strip, as if it had been behind the card all
// along; the tiles do their own move at the same time.
// The last thing touched (Start, End, the selection, or the rough strip)
// stays blue after release, and so do the tile(s) it moves, so the last
// input is always readable. Dragging and keyboard focus still show blue too.
function setTouch(k) {
  st.lastTouch = k;
  applyPicked();
  updateTiles();
}
function applyPicked() {
  if (!el.hStart) return;
  const k = st.unset ? null : st.lastTouch;
  // Refine's grips: the armed edge stays blue, unless the selection
  // itself is what's blue.
  const g = st.unset || k === "both" || k === "strip" ? null : st.armed;
  el.hStart.classList.toggle("picked", g === "start");
  el.hEnd.classList.toggle("picked", g === "end");
  barSync();
  // In Full view the card's bar is the rough bar, so the strip's blue is
  // shown on it there (and back on the strip in Precise selection).
  el.span.classList.toggle("picked", k === "both" || (k === "strip" && el.strip.hidden));
  el.strip.classList.toggle("picked", k === "strip" && !el.strip.hidden);
  if (el.tabS) {
    el.tabS.classList.toggle("picked", k === "start");
    el.tabE.classList.toggle("picked", k === "end");
    // The frames' tabs too.
    if (el.ftabS) { el.ftabS.classList.toggle("picked", k === "start"); el.ftabE.classList.toggle("picked", k === "end"); }
    if (st.vis) dPaint(st.vis);              // the bars to the rails follow the tab colour
  }
}
// A tap or click anywhere else on the Clip screen clears the blue. Not the
// timeline controls themselves (they set it), Pick new spot / Cancel (they
// handle it), or Full episode ⇄ Precise selection (a view change, not a
// new input).
document.addEventListener("click", e => {
  // The pane back to the playhead. Not the click that ends a press on a grip
  // (the timeline captures the pointer, so it lands on #tl), nor one in Find.
  if (st && st.d && st.barEdge && !e.target.closest(".handle, .stepbar, #tl, .rtab, .dpanel")
      && !(st.touchEnd && performance.now() - st.touchEnd < 400)) barRest();
  if (!st || !st.d || !el.hStart || !st.lastTouch) return;
  if (e.target.closest("#zoomBtn, .handle, .span, #strip, .rtab, .dpanel, .modeseg")) return;
  // A drag captures the pointer on the timeline, so the click that closes
  // it lands on the timeline itself, not the handle: not a click elsewhere.
  if (st.touchEnd && performance.now() - st.touchEnd < 400) return;
  const f = document.activeElement;
  if (f && f.matches && f.matches(".handle, .span, #strip")) f.blur();
  setTouch(null);
});

// Is the selection itself (card span or strip) what's blue?
const selBlue = k => k === "both" || k === "strip";

// touch: what is blue once it lands. The first tap and Set make the
// selection blue (the blue tap marker becomes the selection); Cancel
// brings back whatever was blue before Pick new spot.
function settle(start, end, touch = "both") {
  // The first pick stays in Find's full screen (leaving it would have End
  // picked small, under a pane that isn't looked at while picking); ▶ Play
  // clip or the Full screen button leaves it.
  // The armed edge isn't a pick's: it stays as it was (End on opening).
  const armed = st.armed;
  st.lastTouch = touch;
  st.armed = armed;
  Object.assign(st, {unset: false, scrub: null, start, end});
  // From a tap or Start here, End was filled in; from End here, Start was.
  st.auto = touch === "start" ? {edge: "end", t: end} : touch === "end" ? {edge: "start", t: start} : null;
  drafts.add(st.key);
  remember();
  rezoom();
  if (st.both) requestAnimationFrame(() => { if (st && st.d) dCenterSel(); });   // the list follows
  if (Motion.reduced() || dlgStrip() || FindFull.isOn()) {
    update();
    if (dlgMode()) requestAnimationFrame(() => { if (st && st.d) dCenterSel(); });
    return;
  }
  const mine = st;
  st.gliding = true;
  const blue = Motion.toRgb(Motion.css("--active")), orange = Motion.toRgb(Motion.css("--accent"));
  const flight = flyBar({box: trackBox, w0: st.w0, w1: st.w1, start, end},
                        stripBoxNow(), false, {card: selBlue(touch) ? blue : orange, big: blue});
  // Zoomed: the card arrives covering the rough strip and slides down off
  // it. Whole item (no strip): the card fades in where it lands.
  st.noCardFade = true;        // the rough strip is always there
  snapStrip(update);
  st.noCardFade = false;
  cardBar().forEach(n => { n.style.visibility = "hidden"; });
  if (!el.strip.hidden) {
    const dy = Motion.rect(el.strip).y - Motion.rect(el.detail).y;
    el.detail.animate([{transform: `translateY(${dy}px)`}, {transform: "none"}],
                      {duration: Motion.SWAP_MS, easing: Motion.EASE});
  }
  flight.then(() => {
    cardBar().forEach(n => { n.style.visibility = ""; });
    Motion.fadeIn([el.hStart, el.hEnd]);          // the tabs come in, not pop in
    if (st !== mine) return;
    st.gliding = false;
    // A mouse click on the big bar focused the strip (for the arrow keys):
    // hand the keys to the selection that just landed, which is what's blue.
    if (document.activeElement === el.strip) el.hStart.focus({preventScroll: true});
  });
}

// Change the strip between big and normal at once, not with its CSS
// transition: during Pick new spot / Cancel it is hidden or under the card,
// and its height easing would move everything below it while the card is
// being animated too (the two moves would fight and stutter).
function snapStrip(change) {
  const parts = [el.strip, ...el.strip.querySelectorAll(".line, .mk")];
  parts.forEach(n => { n.style.transition = "none"; });
  change();
  el.strip.getBoundingClientRect();
  requestAnimationFrame(() => parts.forEach(n => { n.style.transition = ""; }));
}

// Boxes for flyStrip: the strip where it is, the card's bar (track) as a strip box.
const stripBoxNow = () => { const r = Motion.rect(el.strip); return {x: r.x, y: r.y, w: r.w}; };
// (A 12 px bar's box along the film's middle: what the flying strip lands as.)
const trackBox = () => { const r = Motion.rect(el.track); return {x: r.x, y: r.y + r.h / 2 - 6, w: r.w, h: 12}; };
const cardBar = () => [el.track, el.span, el.mkTl, el.hStart, el.hEnd];
// Preview's marks on the bar: out of sight while the strip flies into the
// card (Precise -> Full), faded back in with the handles when it lands.
const pvMarks = () => [el.playhead].filter(Boolean);

// The card's tail (::before) flattening into the card's top edge (its ^
// squashed into the border line it sits on), or rising back out of it.
// Same transform list at both ends, so the browser interpolates each part.
const TAIL = "translateX(-50%) translateY(0px) scaleY(1) rotate(45deg)";
const TAIL_FLAT = "translateX(-50%) translateY(1.5px) scaleY(0.04) rotate(45deg)";
const foldTail = (out, delay = 0) => el.detail.animate(
  out ? [{transform: TAIL_FLAT}, {transform: TAIL}] : [{transform: TAIL}, {transform: TAIL_FLAT}],
  {duration: Motion.ms("base"), delay, easing: Motion.EASE, pseudoElement: "::before", fill: out ? "backwards" : "forwards"});

// Full episode: the strip slides down into the card and becomes its bar
// (the card closes up to meet it; its zoomed bar fades out, the tail
// flattens into the edge). Precise selection: the card slides down off the
// strip, as if it had been behind the card all along, while the card's bar
// zooms in to the selection. Markers and selection ride along.
function animateZoom() {
  if (st.zooming || st.gliding) return;
  endReframe();
  st.zoom = !st.zoom;
  rezoom();
  if (Motion.reduced()) { update(); return; }
  st.zooming = true;
  const mine = st, fade = {duration: Motion.ms("base"), easing: Motion.EASE};
  const show = () => { cardBar().forEach(n => { n.style.visibility = ""; }); };
  if (!st.zoom) {
    const from = stripBoxNow();
    const tail = foldTail(false);
    // The zoomed bar fades out where it is (a copy riding the card).
    const old = el.tl.cloneNode(true);
    old.querySelectorAll("[id]").forEach(n => n.removeAttribute("id"));
    Object.assign(old.style, {position: "absolute", left: `${el.tl.offsetLeft}px`, top: `${el.tl.offsetTop}px`,
                              width: `${el.tl.offsetWidth}px`, pointerEvents: "none"});
    old.setAttribute("aria-hidden", "true");
    st.keepTail = true;                     // flattened by the animation, not hidden at once
    const flight = flyStrip("", "as-card", from, trackBox);
    el.strip.style.visibility = "hidden";
    slideAround(() => {
      update();
      cardBar().forEach(n => { n.style.visibility = "hidden"; });
      pvMarks().forEach(n => { n.style.visibility = "hidden"; });
      el.detail.appendChild(old);
    }, false);
    old.animate([{opacity: 1}, {opacity: 0}], {...fade, fill: "forwards"});
    flight.then(() => {
      old.remove();
      el.strip.style.visibility = "";
      if (st !== mine) return;
      st.keepTail = false;
      update();
      tail.cancel();
      show();
      pvMarks().forEach(n => { n.style.visibility = ""; });
      Motion.fadeIn([el.hStart, el.hEnd, ...pvMarks().filter(n => !n.hidden)]);
      st.zooming = false;
    });
    return;
  }
  // Full -> Precise: the strip doesn't move or fade. The card was covering
  // it (opaque, above it); the card slides down to uncover it while its own
  // bar zooms in to the selection, and the tail rises.
  const to = [st.w0, st.w1];
  st.w0 = 0; st.w1 = st.dur;
  st.keepStrip = true;
  slideAround(update, false);
  foldTail(true, Motion.ms("base"));
  glide([0, st.dur], to, () => {
    if (st !== mine) return;
    update();
    st.zooming = false;
  });
}

// ----- the pinned Export bar -----
// #barEnd sits where the bar's own place ends: while it's below the
// screen, the bar is pinned to the bottom (and gets its top shadow).
let barObs = null;
function watchBar() {
  if (barObs) barObs.disconnect();
  const end = document.getElementById("barEnd");
  if (!end || !window.IntersectionObserver) return;
  barObs = new IntersectionObserver(([e]) => {
    if (el.afterSel) el.afterSel.classList.toggle("stuck", !e.isIntersecting && e.boundingClientRect.top > 0);
  });
  barObs.observe(end);
  if (!st.focusClear) { st.focusClear = true; onScreen(document, "focusin", focusClear); }
}
const barStuck = () => !!(el.afterSel && el.afterSel.classList.contains("stuck"));
// Keyboard focus never sits behind the pinned bar (on an 800 px window
// Refine's tabs and Snapping are under it, and the browser doesn't scroll
// to something it counts as on screen). The bar and its own controls are
// left alone; anything else focused under it is brought up above it.
function focusClear(e) {
  const n = e.target, bar = el.afterSel;
  if (!bar || bar.hidden || !barStuck() || !(n instanceof Element) || bar.contains(n) || !n.closest("#clip")) return;
  const r = n.getBoundingClientRect(), br = bar.getBoundingClientRect(), over = r.bottom - br.top + 8;
  if (r.right <= br.left || r.left >= br.right) return;          // beside the bar (wide: Find's column)
  if (over > 0 && r.top - over > 0) pageTo({top: ($app.classList.contains("clipbox") ? $app.scrollTop : scrollY) + over, behavior: "auto"});
}
// While the on-screen keyboard is up for a field (dialogue search, a
// caption) the bar is hidden: the page moves up to make room above the
// keyboard, past the end of the bar's own place, so a visible bar would
// ride up with it into the middle of the screen. Only while the keyboard
// is up: closing it with the back gesture leaves the field focused, so
// going by focus alone would keep the bar hidden until a tap elsewhere.
function barKeyboard() {
  const vv = window.visualViewport, bar = el && el.afterSel;
  if (!bar || !bar.isConnected) return;
  const a = document.activeElement, field = a && (a.tagName === "INPUT" || a.tagName === "TEXTAREA");
  // The keyboard's height, without the visual viewport's pan (iOS Safari
  // pans it while typing, which would make this read small with the keyboard up).
  const kb = vv ? Math.max(0, innerHeight - vv.height * (vv.scale || 1)) : 0;
  bar.classList.toggle("typing", !!field && kb > 100);
}
if (window.visualViewport) {
  visualViewport.addEventListener("resize", barKeyboard);
  visualViewport.addEventListener("scroll", barKeyboard);
}
document.addEventListener("focusin", barKeyboard);
document.addEventListener("focusout", () => setTimeout(barKeyboard, 50));
// Dialogue mode: the list is as tall as fits between its top (page
// scrolled to the top) and the Export bar, so the screen holds the tiles,
// strip, list and Export together; jump to clip covers the rest. At least
// DLIST_MIN px (short screens scroll the page). No cap: on a tall narrow
// window one leaves empty room under the list.
// 200, not 220: at 220 Find is 5.5 px too tall for an 843 px browser tab.
const DLIST_MIN = 200;
function fitDlist() {
  // Before a selection too (at its default height the list makes the whole
  // page scroll until a line or the bar is tapped).
  if (!el.dscroll || !dlgMode()) return;
  // Refine's gap trim (fillNow) stays on in Find at the same screen height,
  // so the list is measured where it is.
  const top = pageTop((fv() ? el.dfscroll : el.dscroll).getBoundingClientRect());
  const foot = el.dscroll.scrollHeight ? 4 : 0;
  let h = Math.round(Math.max(DLIST_MIN, pageH() - el.afterSel.offsetHeight - top - foot - 12));
  if (Math.abs((st.dlistH || 0) - h) > 2) { st.dlistH = h; el.dpanel.style.setProperty("--dlist-h", `${h}px`); }
  // Measured, not worked out: whatever the sum above misses (the bar's own
  // padding) would leave the list's foot under the Export bar.
  const box = fv() ? el.dfscroll : el.dscroll;
  // Wide (#clip.both): Find's column sits beside the bar, never under it.
  const cover = () => (el.afterSel.hidden || (clip && clip.classList.contains("both")) ? 0
    : box.getBoundingClientRect().bottom - el.afterSel.getBoundingClientRect().top);
  let ov = cover();
  if (ov > .5 && h > DLIST_MIN) {
    h = Math.max(DLIST_MIN, h - Math.ceil(ov));
    st.dlistH = h; el.dpanel.style.setProperty("--dlist-h", `${h}px`);
    ov = cover();
  }
  // A screen too short for the list at its least (a small phone): in the
  // first moments after the screen opens with a selection, it scrolls just
  // enough to bring the whole list above the bar (a swipe on the list
  // scrolls only the list). Not once the page has been scrolled by hand.
  const now = performance.now();
  if (!st.dlistShown) st.dlistShown = {until: now + 3000, y: 0};
  const sh = st.dlistShown;
  if (now < sh.until) {
    const y = $app.classList.contains("clipbox") ? $app.scrollTop : scrollY;
    if (!st.unset && ov > .5 && Math.abs(y - sh.y) < 2) { sh.y = Math.round(y + ov); pageTo({top: sh.y, behavior: "auto"}); }
    // The screen settles over its first moments (the lines, the bar's rows,
    // the picture): checked again until then.
    if (!sh.timer) { const mine = st; sh.timer = setTimeout(() => { sh.timer = 0; if (st === mine) fitDlist(); }, 250); }
  }
  // Whatever still sits under the bar (a file note, margins) would leave the
  // page a few pixels taller than the screen: a scroll with nothing to see.
  // (exact height: scrollHeight rounds, and a fraction over still scrolls)
  const over = contentEnd() - pageH();
  if (over > 0.01 && over < 120 && h > DLIST_MIN && !Spacer.px) {
    h = Math.max(DLIST_MIN, h - Math.ceil(over));
    st.dlistH = h; el.dpanel.style.setProperty("--dlist-h", `${h}px`);
  }
}

const FIT_TRIM = 12;   // px Refine's gaps can give on a short screen (fillNow)
let fitTrimSeen = {h: 0, t: 0};   // Refine's trim at a screen height, kept in Find too
// Where what scrolls ends, exactly (scrollHeight rounds): in the Clip
// screen's own box, the end of #clip and main's padding; elsewhere the
// page's height.
function contentEnd() {
  const c = document.getElementById("clip");
  if (!$app.classList.contains("clipbox") || !c) return document.documentElement.getBoundingClientRect().height;
  return pageTop(c.getBoundingClientRect()) + c.getBoundingClientRect().height
    + (parseFloat(getComputedStyle(c).marginBottom) || 0) + (parseFloat(getComputedStyle($app).paddingBottom) || 0);
}

// The Export bar sits at the bottom of the screen in Timeline mode too:
// when the page is shorter than the screen, a filler before the bar takes
// up the difference, so the bar doesn't hang under the card and jump when
// the mode switches. Once a frame at most.
function fitFill() {
  if (!el.barFill || st.fillRaf) return;
  const mine = st;
  st.fillRaf = requestAnimationFrame(() => {
    if (st !== mine) return;
    st.fillRaf = 0;
    fillNow();
  });
}
// fitFill's work, at once: barSwap needs the bar where it settles before
// measuring (the filler otherwise catches up two frames later, and the rows
// jump then).
function fillNow() {
  const f = el.barFill;
  if (!f) return;
  if (el.afterSel.hidden) { f.style.height = ""; return; }   // nothing selected too
  // #barEnd marks where the bar's own place ends (in the flow, even
  // while the bar is pinned): grow the filler until that's the screen's bottom.
  // Exact sizes, not whole pixels: what's above the filler ends on a
  // fraction of a pixel, and a rounded filler (or a 1 px tolerance) leaves
  // the page up to a pixel taller than the screen: a scroll bar, and
  // Android's stretch on a scroll of nothing.
  // Rounded down to the layout's 1/64 px, so the page never ends past it.
  const end = document.getElementById("barEnd");
  if (!end) return;
  const was = f.getBoundingClientRect().height;
  // Refine a few px taller than the screen: tighten two gaps (up to
  // FIT_TRIM) rather than scroll. From the content's height with no trim
  // and no filler, so it settles in one pass. Find sizes its list instead
  // (fitDlist) and works out no trim of its own.
  // Find keeps Refine's trim for this screen height (dropping it in Find
  // would move everything under the title ~1.5 px at each Find | Refine
  // switch); its list takes the room. Before Refine has been seen at this
  // height there's no trim yet, so the first switch to Refine can still
  // move it, once.
  const c = document.getElementById("clip");
  if (c) {
    const t0 = parseFloat(c.style.getPropertyValue("--fit-trim")) || 0;
    let t;
    if (dlgMode()) t = fitTrimSeen.h === pageH() ? fitTrimSeen.t : t0;
    else {
      // Only when the trim saves the scroll: a page taller than that
      // scrolls anyway, and a trim there would only move things at the first
      // switch from Find (12 px at each reopen on a small phone, as Find
      // keeps the trim only once Refine was seen).
      const over = Math.ceil((contentEnd() - was + t0 - pageH()) * 64) / 64;
      t = over > 0 && over <= FIT_TRIM ? over : 0;
      fitTrimSeen = {h: pageH(), t};
    }
    if (Math.abs(t - t0) > .01) { if (t) c.style.setProperty("--fit-trim", `${t}px`); else c.style.removeProperty("--fit-trim"); }
  }
  const h = Math.max(0, Math.floor((was + pageH() - pageTop(end.getBoundingClientRect())) * 64) / 64);
  if (Math.abs(h - was) > 0.01) f.style.height = `${h}px`;
}
window.addEventListener("resize", () => { if (st && el.confirmBox) confirmFit(); });
window.addEventListener("resize", () => { if (st && el.barFill) { if (el.dscroll && dlgMode()) { st.dlistH = 0; fitDlist(); } fitFill(); } });

// Run change(), then slide the card and what's under it from where they
// were to where they are now; a strip that just appeared fades in.
function slideAround(change, fadeStrip = true) {
  const nodes = [el.detail, el.afterSel], tops = nodes.map(n => n.getBoundingClientRect().top);
  const stripWas = el.strip.hidden;
  change();
  const opts = {duration: Motion.ms("base"), easing: Motion.EASE};
  nodes.forEach((n, i) => {
    const dy = tops[i] - n.getBoundingClientRect().top;
    if (dy && !n.hidden && !(n === el.afterSel && barStuck())) n.animate([{transform: `translateY(${dy}px)`}, {transform: "none"}], opts);
  });
  if (fadeStrip && stripWas && !el.strip.hidden) el.strip.animate([{opacity: 0}, {opacity: 1}], opts);
}

const frac = t => (t - st.w0) / Math.max(1, st.w1 - st.w0);
const clamp01 = f => Math.min(1, Math.max(0, f));
// Same inset as the film (.tl's --tli each side), so the sticks line up with it.
const TLI = 10, GRIP_W = 68;
const xCss = f => `calc(${TLI}px + (100% - ${2 * TLI}px) * ${clamp01(f)})`;
const wCss = df => `calc((100% - ${2 * TLI}px) * ${Math.max(0, df)})`;
const tlX = f => { const W = el.tl.clientWidth; return TLI + (W - 2 * TLI) * clamp01(f); };
// A time bubble kept on the card: shifted sideways (--bx) when its stick is
// near the card's side, its tail staying on the stick.
function bubFit(b, x) {
  const w = b.offsetWidth, W = el.tl.clientWidth;
  b.style.setProperty("--bx", `${Math.max(4 - (x - w / 2), Math.min(0, W - 4 - (x + w / 2)))}px`);
}
// The film's edges: the sticks and grips, the clip's stretch (rails, the
// greyed film outside it, the scrub area), then the film's pictures. An
// edge outside the window stays pinned at the film's end until the window
// re-fits (on release).
// The edges as drawn: at the finger while one is dragged or settles
// (st.show), else the values. The sticks, the rails and the greyed film all
// use these, so they move together (rails following the values, a tenth at a
// time, would skip along beside the smooth sticks).
function shownEdges() {
  let {start, end} = st;
  const sh = st.show;
  if (sh && !st.unset) {
    if (sh.which === "start") start = Math.min(sh.t, end);
    else if (sh.which === "end") end = Math.max(sh.t, start);
    else { end = sh.t + (end - start); start = sh.t; }
  }
  return {start, end};
}
// Hidden (Find on a phone), the card measures 0 wide: nothing is placed, so
// the card fading out to Find keeps the grips, film and ticks it had (both
// grips would slide in under their sticks and the film would empty). It's
// drawn again as soon as Refine shows.
function tlBar() {
  if (!el.tl.clientWidth) { phSync(); return; }      // the playhead is kept in step for Find and the pane
  const {start, end} = shownEdges();
  el.hStart.style.left = xCss(frac(start));
  el.hEnd.style.left = xCss(frac(end));
  // An edge off the window (zoomed in on the other edge while it's held):
  // its grip is a grey pill at the card's side until the film zooms back out.
  const em = edgeMode() || (longClip() && !!st.drag), offS = em && start < st.w0 - .01, offE = em && end > st.w1 + .01;
  el.hStart.classList.toggle("offwin", offS);
  el.hEnd.classList.toggle("offwin", offE);
  // Grips hang outward (Start's to the left of its stick, End's to the
  // right); one that would hang off the card slides along under its stick.
  // Both slid toward each other (a short clip at the item's very start or
  // end): side by side, the one at the card's side keeping its place.
  const W = el.tl.clientWidth, lo = 4, hi = W - 4 - GRIP_W;
  const wS = tlX(frac(start)) + 1.25 - GRIP_W, wE = tlX(frac(end)) - 1.25;
  let aS = Math.max(lo, Math.min(hi, wS)), aE = Math.max(lo, Math.min(hi, wE));
  if (!offS && !offE && aS + GRIP_W > aE) { if (aS > wS) aE = Math.min(hi, aS + GRIP_W); if (aS + GRIP_W > aE) aS = Math.max(lo, aE - GRIP_W); }
  for (const [h, want, at, off] of [[el.hStart, wS, aS, offS], [el.hEnd, wE, aE, offE]]) {
    const slide = off ? 0 : at - want;
    h.style.setProperty("--slide", `${slide}px`);
    h.classList.toggle("free", Math.abs(slide) > .5);
  }
  filmDraw(start, end);
  ruler();
  phSync();
  if (!st.drag) snapTicks(null);      // Refine's line ticks at rest follow the film
}
// The film. The clip's stretch is bright between amber rails, the rest
// greyed. Pictures are the preview thumbnails Find's frames use (one every
// FILM_STEP s; no new renders), split at the shot cuts, so the picture always
// changes exactly at a splice: each shot shows a thumbnail that falls inside
// it (FILM_CLEAR s clear of its edges) if one does, otherwise the nearest
// one, repeated sideways to fill a long shot. (A shot under 5 s may show a
// neighbour's picture: they're there for looks; the pane shows the real
// frame while an edge is dragged.)
// Where the cuts aren't scanned yet (and on a long clip's middle, which is
// never scanned), even 16:9 tiles, each the nearest thumbnail, and no
// splices; it re-splits when a scan answers. Zoomed out so far that cuts
// would average under FILM_DENSE px apart: even tiles and no cuts at rest
// (a row of ticks there is a solid comb); hold-to-zoom brings them apart.
// No thumbnails for the file: plain film, the clip a step lighter, splices
// still drawn.
// While cuts load (splices popping in unannounced look random): a light
// band sweeps across each stretch still to be scanned (filmShim; never the
// middle of a long clip, which isn't asked for), and when a scan answers the
// film fades from its even tiles to the new split and the new splices fade
// in (`base`). Reduced motion: a steady faint veil for the shimmer, and no
// fades.
const FILM_STEP = 5, FILM_CLEAR = .3, FILM_DENSE = 8, FILM_TILE = (64 - 18) * 16 / 9, FILM_SEAM = 8;
const filmS = () => st.film || (st.film = {th: new Map(), want: new Set(), busy: 0, ok: false, fail: 0, off: false, pics: "", cuts: "", lit: null, xf: 0, shim: new Map()});
// Thumbnails load six at a time (as Find's frames), and only the ones the
// latest draw wants: a zoom or a glide passes through many 5 s spots it
// never rests on (31 asks for one hold-to-zoom otherwise).
// Until its own is in, a tile shows the nearest one already loaded. A
// failed one may be asked again after FILM_RETRY ms.
const FILM_LOADS = 6, FILM_RETRY = 10000;
const filmKey = t => {
  const last = Math.floor(Math.max(0, Math.ceil(st.dur) - 1) / FILM_STEP) * FILM_STEP;
  return Math.min(last, Math.max(0, Math.round(t / FILM_STEP) * FILM_STEP));
};
function filmThumb(t) {
  const F = filmS();
  if (st.thumbsOff || F.off || st.d.part_id == null) return null;
  const k = filmKey(t), s = F.th.get(k), url = q => `/api/thumb/${st.d.part_id}/${q}`;
  if (s === "ok") return url(k);
  if (s === undefined || (s !== "load" && performance.now() - s > FILM_RETRY)) F.want.add(k);
  let best = null;
  for (const [q, v] of F.th) if (v === "ok" && (best == null || Math.abs(q - k) < Math.abs(best - k))) best = q;
  return best != null ? url(best) : null;
}
function filmPump() {
  const F = filmS(), mine = st;
  const again = () => { if (st === mine) requestAnimationFrame(() => { if (st === mine && !st.unset && el.track) tlBar(); }); };
  for (const k of F.want) {
    if (F.busy >= FILM_LOADS) break;
    F.want.delete(k);
    if (F.th.get(k) === "ok" || F.th.get(k) === "load") continue;
    F.th.set(k, "load");
    F.busy++;
    const img = new Image();
    img.onload = () => { F.busy--; F.th.set(k, "ok"); F.ok = true; again(); };
    // The first three tried all failed, none loaded: plain film for this
    // file (as Find's frames decide it; one timeout doesn't).
    img.onerror = () => { F.busy--; F.th.set(k, performance.now()); if (!F.ok && ++F.fail >= 3) F.off = true; again(); };
    img.src = `/api/thumb/${st.d.part_id}/${k}`;
  }
}
function filmDraw(start, end) {
  if (!el.filmPics) return;
  const F = filmS(), S = snapS(), w0 = st.w0, w1 = st.w1, span = Math.max(1e-6, w1 - w0);
  const W = el.track.clientWidth || 1, pps = W / span;
  const pc = t => 100 * clamp01((t - w0) / span), n3 = v => +v.toFixed(3);
  const a = pc(start), b = pc(end);
  el.filmOutL.style.width = `${a}%`;
  el.filmOutR.style.width = `${100 - b}%`;
  for (const r of [el.railT, el.railB]) { r.style.left = `${a}%`; r.style.width = `${Math.max(0, b - a)}%`; }
  const plain = st.thumbsOff || F.off || st.d.part_id == null;
  F.want.clear();              // only what this draw shows
  el.filmIn.hidden = !plain;
  if (plain) { el.filmIn.style.left = `${a}%`; el.filmIn.style.width = `${Math.max(0, b - a)}%`; }
  // The scanned stretches of the window, merged.
  const sc = [];
  for (const [x, y] of S.spans.filter(z => !z[2]).sort((p, q) => p[0] - q[0])) {      // [a, b, 1]: asked, nothing scanned
    const lo = Math.max(w0, x), hi = Math.min(w1, y), z = sc[sc.length - 1];
    if (hi - lo < .05) continue;
    if (z && lo <= z[1] + .05) z[1] = Math.max(z[1], hi); else sc.push([lo, hi]);
  }
  const cuts = S.cuts.filter(c => c[0] > w0 + 1e-3 && c[0] < w1 - 1e-3 && sc.some(([x, y]) => c[0] >= x && c[0] <= y));
  // Dense: over the scanned stretches, or over the cuts' own extent (a burst of quick cuts).
  const dense = cuts.length > 0 && Math.min(sc.reduce((n, [x, y]) => n + (y - x), 0) * pps / cuts.length,
    cuts.length > 2 ? (cuts[cuts.length - 1][0] - cuts[0][0]) * pps / (cuts.length - 1) : Infinity) < FILM_DENSE;
  // Soft seams: a picture repeated sideways to fill a
  // long shot, or the same picture on neighbouring even tiles, is drawn as
  // copies that overlap by FILM_SEAM px, each one after the first fading in
  // over that overlap, so only a real cut shows a hard edge. join: may run
  // on from the segment before when it's the same picture (even tiles; a
  // shot after a cut never does).
  const segs = [], pic = (x, w, t, join = false) => {
    const u = plain ? null : filmThumb(t);
    if (!u || w <= .25) return;
    const z = segs[segs.length - 1];
    if (join && z && z.join && z.u === u && Math.abs(z.x + z.w - x) < .6) { z.w = x + w - z.x; return; }
    segs.push({x, w, u, join});
  };
  const even = (x, y) => {                      // 16:9 tiles, each the thumbnail nearest its middle
    const x0 = (x - w0) * pps, x1 = (y - w0) * pps;
    for (let l = x0; l < x1 - .25; l += FILM_TILE) { const w = Math.min(FILM_TILE, x1 - l); pic(l, w, w0 + (l + w / 2) / pps, true); }
  };
  if (!plain) {
    let at = w0;
    for (const [x, y] of dense ? [] : sc) {
      if (x > at + .05) even(at, x);
      const ed = [x, ...cuts.map(c => c[0]).filter(c => c > x && c < y), y];
      for (let i = 0; i < ed.length - 1; i++) {
        const p = ed[i], q = ed[i + 1];
        let own = null;
        for (let k = Math.ceil((p + FILM_CLEAR) / FILM_STEP) * FILM_STEP; k < q - FILM_CLEAR; k += FILM_STEP) if (k > p + FILM_CLEAR) { own = k; break; }
        pic((p - w0) * pps, (q - p) * pps, own != null ? own : (p + q) / 2);
      }
      at = y;
    }
    if (at < w1 - .05) even(at, w1);
  }
  const out = segs.map(g => {
    const n = Math.max(1, Math.ceil((g.w - FILM_SEAM) / (FILM_TILE - FILM_SEAM) - 1e-6)), cp = [];
    for (let k = 0; k < n; k++) cp.push(`<b${k ? ' class="soft"' : ""} style="left:${n3(k * (FILM_TILE - FILM_SEAM))}px"></b>`);
    return `<i style="left:${n3(g.x)}px;width:${n3(g.w)}px;--u:url(${g.u})">${cp.join("")}</i>`;
  });
  const ph = out.join("");
  if (ph !== F.pics) {
    // A scan just answered (not a zoom or a pan): the old tiles fade out over the new split.
    const now = performance.now();
    if (F.pics && now - F.xf < 100 && !st.drag && !Motion.reduced() && el.filmGhost) {
      const g = el.filmGhost;
      g.getAnimations().forEach(x => x.cancel());
      g.innerHTML = F.pics;
      g.animate([{opacity: 1}, {opacity: 0}], {duration: Motion.ms("base"), easing: "cubic-bezier(.2,.7,.2,1)", fill: "forwards"})
        .finished.then(() => { g.innerHTML = ""; }, () => {});
    }
    F.xf = 0;
    F.pics = ph; el.filmPics.innerHTML = ph;
  }
  filmShim();
  filmPump();
  const fl = F.flash && performance.now() < F.flash.until ? F.flash.at : null;   // a snap's moment (snapPulse)
  // Too dense to tell apart: still placed (so they ride a zoom with the
  // film), faded out; spreading apart, they fade in where they are (instead
  // of popping in all at once part-way through a zoom).
  el.filmCuts.classList.toggle("dense", dense);
  // A splice that just arrived fades in, carried on through redraws by a
  // negative delay (a redraw mid-fade doesn't restart or cut it).
  const now = performance.now(), fade = Motion.ms("base");
  const ch = cuts.map(c => {
    const age = now - (S.got.get(c[0]) || -1e9), fresh = age < fade ? " in" : "";
    return `<div class="cut${fl != null && (Math.abs(c[0] - fl) < 1e-6 || Math.abs(c[1] - fl) < 1e-6) ? " flash" : ""}${fresh}" data-at="${c[0]}" data-l="${c[1]}" style="left:${n3(pc(c[0]))}%${fresh ? `;animation-delay:-${Math.round(age)}ms` : ""}"><i></i><i></i></div>`;
  }).join("");
  if (ch !== F.cuts) { F.cuts = ch; el.filmCuts.innerHTML = ch; filmLit(); }
}
// The shimmer over each stretch still to be scanned (see filmDraw). One
// element per stretch, kept while it's pending so its sweep isn't
// restarted by a redraw; it shows after a moment (a scan already saved
// answers at once, with nothing to show).
function filmShim() {
  const box = el.filmShim, F = filmS(), S = snapS();
  if (!box) return;
  const w0 = st.w0, span = Math.max(1e-6, st.w1 - w0);
  // Overlapping asks (round each edge, the window's own) shown as one stretch.
  const pend = [];
  for (const [a, b] of (S.pend || []).filter(([x, y]) => !spansCover(x, y)).sort((p, q) => p[0] - q[0])) {
    const z = pend[pend.length - 1];
    if (z && a <= z[1]) z[1] = Math.max(z[1], b); else pend.push([a, b]);
  }
  const keep = new Set();
  for (const [a, b] of pend) {
    const lo = Math.max(a, w0), hi = Math.min(b, st.w1);
    if (hi - lo < .05) continue;
    const k = `${a}-${b}`;
    keep.add(k);
    let n = F.shim.get(k);
    if (!n) { n = document.createElement("i"); F.shim.set(k, n); box.appendChild(n); }
    n.style.left = `${100 * (lo - w0) / span}%`;
    n.style.width = `${100 * (hi - lo) / span}%`;
    n.style.setProperty("--shim-w", `${Math.round((hi - lo) / span * (el.track.clientWidth || 1))}px`);   // the band crosses the whole stretch
  }
  for (const [k, n] of F.shim) if (!keep.has(k)) { n.remove(); F.shim.delete(k); }
}
// The splice a dragged edge is on lights (a boundary's first or last time).
function filmLit() {
  if (!el.filmCuts) return;
  const at = filmS().lit;
  for (const c of el.filmCuts.children) c.classList.toggle("lit", at != null && (Math.abs(+c.dataset.at - at) < 1e-6 || Math.abs(+c.dataset.l - at) < 1e-6));
}
// The ruler on the card's top edge, on while zoomed in on a held edge (the
// whole glide in and out included, so the ticks are seen spreading). Two
// gradient layers: a tick each second, a taller one each 5 s, both placed
// from the window's start so they stay put on the clip's time as it pans.
function ruler() {
  const r = el.ruler;
  if (!r) return;
  const on = edgeMode() || !!(st.rulerOut && performance.now() < st.rulerOut);
  if (on && !r.classList.contains("on")) {      // read once per zoom, not every frame
    st.rulerW = el.track.clientWidth || 1;
    // Hung from just inside the card's top border.
    const card = r.closest(".detail"), tl = r.offsetParent;
    if (card && tl) r.style.top = `${Math.round(card.getBoundingClientRect().top + card.clientTop - tl.getBoundingClientRect().top)}px`;
  }
  r.classList.toggle("on", on);
  // MAGNIFIED in the card's corner while zoomed (the ruler alone doesn't
  // make clear what happened).
  if (el.magTag) el.magTag.classList.toggle("on", on);
  if (!on) return;
  const w = st.rulerW || el.track.clientWidth || 1, span = Math.max(1e-6, st.w1 - st.w0), pps = w / span;
  // One tick per whole second in the window (five-second ticks taller),
  // on whole pixels; the elements are reused across frames.
  const s0 = Math.ceil(st.w0 - 1e-6), n = Math.max(0, Math.floor(st.w1 + 1e-6) - s0 + 1);
  while (r.children.length < n) r.appendChild(document.createElement("i"));
  while (r.children.length > n) r.lastChild.remove();
  for (let k = 0; k < n; k++) {
    const sec = s0 + k, i = r.children[k];
    i.style.left = `${Math.round((sec - st.w0) * pps)}px`;
    i.classList.toggle("five", sec % 5 === 0);
  }
}

function remember() {
  // Reset as soon as the clip is changed, not only on the next open (Reset
  // is how to pick a new spot). Plain Reset: the Draft pill means "left
  // unsaved from before", so it waits for a reopen.
  if (drafts.has(st.key)) { const box = document.getElementById("draftBox"); if (box) box.hidden = false; }
  memo.set(st.key, {start: st.start, end: st.end, unset: st.unset, subs: st.subs, dlgOpen: st.dlgOpen,
                    subId: st.subId, res: st.res, audio: st.audio, mode: st.mode, dlgPick: st.dlgPick,
                    attrib: st.attrib, fmt: st.fmt, caption: st.caption, auto: st.auto, burnAuto: st.burnAuto, burnOffAuto: !!st.burnOffAuto, src: st.src});
}

window.addEventListener("resize", () => { if (st && st.d) { st.dgeo = null; st.dspan = null; update(); } });
// When the page last scrolled (Dialogue mode's strip ignores a tap that only stops a fling).
let lastPageScroll = 0;
// The Clip screen's own box too: a box's scroll reaches a capturing listener only.
window.addEventListener("scroll", e => { if (e.target === document || e.target === $app) lastPageScroll = performance.now(); },
                        {passive: true, capture: true});

// ----- length limits -----
// max: the account's max clip length (a hard stop; 0 = none, the owner).
// conf: the long-clip length (a tap stops there first; 0 = none).
// A GIF: 10 s is a hard stop like the max (or the account's max when
// that's shorter), with no long-clip stop before it.
function lims() {
  const L = limitsOf(st && st.d && st.d.limits);
  const max = Number(L.max_clip_seconds) || 0;
  if (isGif()) return {max: max ? Math.min(max, GIF_MAX) : GIF_MAX, conf: 0};
  return {max, conf: Number(L.confirm_above_seconds) || 0};
}
// A new selection's length where nothing sizes it: 10 s; in GIF mode the
// GIF length (2 s), within the GIF's limit.
const defLen = () => (isGif() ? Math.min(GIF_LEN, lims().max || GIF_MAX) : DEFAULT_LEN);
let limTimer = 0;
function limFlash(tone, which, fade = false) {
  const root = document.getElementById("clip");
  if (!root) return;
  root.removeAttribute("data-lim");
  void root.offsetWidth;                  // restart the animation
  root.dataset.limAt = which;
  root.toggleAttribute("data-lim-fade", fade);   // from its fade on (after a hold at the max)
  root.dataset.lim = tone;
  clearTimeout(limTimer);
  limTimer = setTimeout(() => root.removeAttribute("data-lim"), Motion.hold("flash") + 20);   // the reduced colour cue too
}
// Find's tabs: red for as long as the dragged edge sits at the max; off
// it, or let go, the red fades back.
function limHold(which) {
  const root = document.getElementById("clip");
  if (!root) return;
  if (which) { root.dataset.limHold = which; return; }
  if (!root.dataset.limHold) return;
  const w = root.dataset.limHold;
  root.removeAttribute("data-lim-hold");
  limFlash("red", w, true);
}
// Dragging an edge: a hard stop at the max. Flashes once on reaching it
// (again only after moving off it). Returns the allowed value.
function dragStop(which, v, hit = false) {
  const {max} = lims();
  // Reaching the max counts, not only passing it: Refine's drag is held to
  // the max before it gets here (dragRange), so a strict "past" would never
  // fire there (no red at the limit in Refine or frames).
  const h = holdEdge(which, v, st.start, st.end, max);
  v = h.v; hit = hit || h.hit;
  if (hit && st.limHit !== which) limFlash("red", which);
  st.limHit = hit ? which : null;
  if (st.ddrag || st.fdrag) limHold(hit ? which : null);
  return v;
}
// Start here / End here: the tapped edge lands where tapped; if that would
// pass the next limit, the other end is pulled along to exactly that
// length. Under the long-clip length, the next limit is that length
// (amber); at or past it, the max (red). No long-clip length: the max.
// fit(t): optional, moves a pulled end inside the limit onto a clean cut.
// prev: the range before the tap ([start, end]).
// The rule itself: shared.js → tapFit (Quick clip's too).
function tapLimit(which, start, end, fit, prev = [st.start, st.end]) {
  // A tap that just stopped at the long-clip length counts as at it, even
  // when Dialogue mode pulled the other end in onto a clean cut.
  const r = tapFit(which, start, end, lims(), prev[1] - prev[0], st.limAt === `${prev[0]}-${prev[1]}`, fit);
  if (!r.tone) return [start, end];
  ({start, end} = r);
  limFlash(r.tone, which);
  st.limAt = `${start}-${end}`;
  return [start, end];
}

// The first pick in Find: just what was tapped, a line padded as a search
// result's, a frame's 5 s tile; both edges placed (no edge filled in by
// length, so a switch to GIF doesn't re-fit it), held to the length limit
// at End.
function firstPick(start, end) {
  const mx = lims().max;
  if (mx && end - start > mx + 1e-6) end = Math.min(st.dur, endWithin(start, mx));
  settle(start, end, "start");
  st.auto = null;
  remember();
}

function setRange(start, end) {
  st.start = start; st.end = end;
  drafts.add(st.key);
  remember();
  update();
}

// The Export bar coming in on the first pick: up its own height from the
// screen's bottom, fading in, unless the pick's own motion already moves it
// (Timeline's first pick slides it; checked a frame later, after that ran).
function barRise() {
  const mine = st, n = el.afterSel;
  requestAnimationFrame(() => {
    if (st !== mine || n.hidden || Motion.reduced() || n.getAnimations().length) return;
    n.animate([{transform: "translateY(100%)", opacity: 0}, {opacity: 1, offset: .5}, {transform: "none", opacity: 1}],
              {duration: Motion.SWAP_MS, easing: Motion.EASE});
  });
}
function update() {
  if (!st || !st.d || st.d.unclippable) return;
  stopEndSync();
  if (FindFull.isOn()) FindFull.sync();   // the opening screen's look ends with the first pick; ▶ Play clip
  if (!st.unset) snapEnsure();
  const {start, end, dur, w0, w1} = st;
  // No selection yet (nothing to anchor to): the editor as usual, minus the
  // selection. Dialogue mode lists the lines to pick from; Timeline has only
  // the strip until a tap places one (the card has nothing to zoom on).
  // The Export bar (Clip options, Video | GIF, Export / Share) only once
  // there's a clip (before that there's nothing to export, and Find's card
  // takes its room). It rises in on the first pick.
  const barIn = el.afterSel.hidden && !st.unset;
  el.afterSel.hidden = !!st.unset;
  if (barIn) barRise();
  el.detail.hidden = st.unset || (dlgMode() && !st.both);
  // Find's pane only once something is selected: before that there's nothing
  // to preview. Wide screens keep it (the frame in the middle of the view).
  document.getElementById("clip").classList.toggle("nopane", !!st.unset && dlgMode() && !st.both && !WIDE.matches);
  el.dpanel.hidden = !dlgMode();
  // The filler is re-measured on the next frame; until then it would count
  // as overflow in fitDlist and shorten the list.
  if (el.barFill && el.barFill.style.height && dlgMode() && !st.both) el.barFill.style.height = "";
  fitDlist();
  fitFill();
  el.modeseg.hidden = !!st.both;
  unavailSync();      // the ⓘ on the greyed Find (frames only: the switcher's badge says it)
  segInd();
  if (st.unset) el.strip.hidden = false;
  el.unsetMsg.hidden = true;           // the prompt is in the picture (tilePrompt)
  dSearchRow();
  framesSync();
  // Find opening on its frames (no dialogue track; or kept from before): built on first show.
  if (dlgMode() && st.fview === "frames" && el.dfscroll && (!st.fbuilt || el.dfscroll.hidden)) fSet("frames");
  const ro = !st.unset && !dlgStrip() && !st.both;     // Refine with a selection: display only
  el.strip.title = dlgStrip() || st.both ? "Tap or drag to scroll the list" : st.unset ? "Tap to start" : "";
  el.strip.classList.toggle("ro", ro);
  el.strip.tabIndex = ro ? -1 : 0;
  if (ro) el.strip.setAttribute("aria-readonly", "true"); else el.strip.removeAttribute("aria-readonly");
  if (el.stripEnds) el.stripEnds.hidden = el.strip.hidden;
  el.ssel.hidden = st.unset;
  el.win.hidden = st.unset && !dlgStrip();     // Dialogue mode: the band is where the list is
  applyPicked();
  drawMarkers();
  if (st.unset) {
    el.strip.setAttribute("aria-valuetext", "No selection yet");
    if (el.dwrap) el.dwrap.classList.add("nosel");
    renderLines();
    updateTiles();
    syncPreview();
    syncSave();
    if (dlgMode() && !st.ddrag) { dRender(); dScrub(true); }
    return;
  }
  if (el.dwrap) el.dwrap.classList.remove("nosel");
  tlBar();
  for (const [h, v, lo, hi] of [[el.hStart, start, 0, end - MIN_LEN], [el.hEnd, end, start + MIN_LEN, dur]]) {
    h.setAttribute("aria-valuenow", v);
    h.setAttribute("aria-valuetext", shortTime(v));
    h.setAttribute("aria-valuemin", lo);
    h.setAttribute("aria-valuemax", hi);
  }
  // The rough bar stays, also when the film shows the whole item (a clip as
  // long as the episode): it's an orientation point, not a selection bar.
  // So the card always keeps its tail and the strip its band.
  const whole = false;
  el.strip.hidden = whole && !st.keepStrip && !dlgStrip();   // kept up while a zoom animation runs
  applyPicked();
  // Full strip (minimum sizes so a long film doesn't shrink them to nothing)
  const [wl, ww] = stripBox(w0, w1, 20);
  const [sl, sw] = stripBox(start, end, 8);
  el.win.style.left = `${wl}px`; el.win.style.width = `${ww}px`;
  el.ssel.style.left = `${sl}px`; el.ssel.style.width = `${sw}px`;
  el.strip.setAttribute("aria-valuenow", start);
  el.strip.setAttribute("aria-valuetext", `${shortTime(start)} to ${shortTime(end)}`);
  // The detail card's tail sits under the window band and follows it.
  const W = el.detail.clientWidth || el.tlwrap.clientWidth || 1;
  // (Whole timeline: no tail, so full corners; the strip is hidden and measures 0.)
  if (!st.keepTail) setTail(el.detail, whole ? W / 2 : wl + ww / 2, W);
  // Whole timeline in the card: same scale as the strip, nothing magnified,
  // so the card loses its tail and the strip its window band.
  el.detail.classList.toggle("whole", whole && !st.keepTail);
  el.win.style.visibility = whole && !dlgStrip() ? "hidden" : "";
  // Detail card header: its own range, and the control for it
  const full = w0 === 0 && w1 === dur;
  const p = st.pad;
  const kind = st.d.media_type === "movie" ? "movie" : "episode";
  // Where the zoomed window sits in the item (the strip shows it roughly).
  // The rough bar's end labels (0:00 and the full length) go with the strip.
  el.detRange.textContent = "";
  el.detRange.title = full ? "" : `Zoomed ±${p < 60 ? `${p} s` : shortTime(p)} around the selection`;
  el.stripEnds.hidden = el.strip.hidden || st.unset;
  el.zoomBtn.textContent = st.zoom ? `Full ${kind}` : "Precise selection";
  el.zoomBtn.hidden = true;                   // one automatic window: no Full / Precise
  el.detHead.hidden = true;
  renderLines();
  renderAttrib();
  updateTiles();
  syncPreview();
  syncSave();
  // During a Refine drag (the wide layout shows Find beside it), only the
  // box over the lines follows: rebuilding every row each step is a long
  // task on a film. The list is rebuilt once on release.
  if (dlgMode() && !st.ddrag && !st.tlOnly) {
    // Frames showing: their band follows too, straight to the edge (fBand:
    // no glide during a drag); only the tiles' marks are set, nothing rebuilt.
    if (st.drag) { st.dRenderOwed = true; if (fv()) fPaint(); else dPlace(false); } else { st.dRenderOwed = false; dRender(); }
    dScrub();
  }
  if (st.goMark) goDraw();             // Find's Go to marker: redrawn, or gone once the selection changed
}

// The card's tail points at the window band's centre, all the way to the
// strip's ends: near an edge, that top corner rounds less so the tail fits.
function setTail(node, x, W) {
  placeTail(node, x, W);
}
// hidden: the tail is folded away (a mode switch), so the corners keep
// their full round instead of tightening round an unseen tail.
function placeTail(node, x, W, hidden = false) {
  // The tail is about 9 px either side of its centre, and must sit on the
  // straight part of the top edge: at the very end the corner keeps a 5 px
  // round and the tail stops 15 px in (the full 12 px round would need 22 px).
  x = Math.min(W - 15, Math.max(15, x));
  // The tail is the card's own element (a ::before reading an inherited
  // custom property goes stale in Safari on iOS).
  let tail = node.querySelector(":scope > .ctail");
  if (!tail) { tail = document.createElement("i"); tail.className = "ctail"; tail.setAttribute("aria-hidden", "true"); node.prepend(tail); }
  const px = `${Math.round(x * 4) / 4}px`;
  if (tail.style.left !== px) tail.style.left = px;
  if (!tail.classList.contains("placed")) tail.classList.add("placed");
  // The corners: written only when they change (near the strip's ends), on
  // the card and on its inner box each (no inherit).
  const rl = `${hidden ? 12 : Math.min(12, Math.max(5, Math.round(x - 10)))}px`, rr = `${hidden ? 12 : Math.min(12, Math.max(5, Math.round(W - x - 10)))}px`;
  for (const n of [node, node.querySelector(":scope > .dinner")]) {
    if (!n) continue;
    if (n.style.getPropertyValue("--rl") !== rl) n.style.setProperty("--rl", rl);
    if (n.style.getPropertyValue("--rr") !== rr) n.style.setProperty("--rr", rr);
  }
}

// A span of time on the strip, in px, at least minPx wide and centred on
// its true position (taps and drags still use real times, not this box).
function stripBox(a, b, minPx) {
  const W = el.strip.clientWidth || 1;
  const w = Math.min(W, Math.max(minPx, (b - a) / st.dur * W));
  const mid = (a + b) / 2 / st.dur * W;
  return [Math.min(Math.max(0, mid - w / 2), W - w), w];
}

// Red stop marker: a line when exact, a dashed band when estimated.
function drawMarkers() {
  const m = st.marker;
  el.mkStrip.hidden = el.mkTl.hidden = !m;
  if (!m) return;
  const kind = m.exact ? "exact" : "approx";
  el.mkStrip.className = el.mkTl.className = `mk ${kind}`;
  const pct = t => `${t / st.dur * 100}%`;
  if (m.exact) {
    el.mkStrip.style.left = pct(m.t); el.mkStrip.style.width = "";   // a line needs no minimum
    el.mkTl.style.left = xCss(frac(m.t)); el.mkTl.style.width = "";
    el.mkTl.hidden = st.unset || m.t < st.w0 || m.t > st.w1;
  } else {
    const [ml, mw] = stripBox(m.lo, m.hi, 8);
    el.mkStrip.style.left = `${ml}px`; el.mkStrip.style.width = `${mw}px`;
    const a = clamp01(frac(m.lo)), b = clamp01(frac(m.hi));
    el.mkTl.style.left = xCss(a);
    el.mkTl.style.width = wCss(b - a);
    el.mkTl.hidden = st.unset || m.hi < st.w0 || m.lo > st.w1;
  }
}

// The stop row's End here: a clip ending on the stop spot, defLen() long
// (the GIF length in GIF). Also a tap on the stop row in the Dialogue
// list. End then goes to the nearest clean point within STOP_REACH, either
// side (a clip ending mid-line looks broken, and a couple of seconds past
// the stop spoils nothing with the lines already on screen): a line's
// start or end, or a shot cut (a cut not yet scanned there can still win
// when it comes). Nothing that near: on the stop, to the tenth. An estimate
// ("Stopped around") isn't snapped: it's off by more than the reach anyway.
// Hidden while the clip already ends there.
const STOP_REACH = 3;
function stopEnd() {
  const m = st && st.marker;
  if (!m) return;
  const end = Math.min(st.dur, Math.max(1, m.exact ? Math.round(m.t * 10) / 10 : Math.round(m.t)));
  // One tap for the whole clip (the last few seconds before the stop): the
  // editor, not Find full screen.
  if (st.unset && FindFull.isOn()) FindFull.exit();
  settle(Math.max(0, end - defLen()), end, "end");
  if (m.exact) releaseSnap("end", null, STOP_REACH);
  stopEndSync();
}
// The header's End here, and Find full screen's (its stop line under the top row).
function stopEndSync() {
  const m = st.marker, off = !m || (!st.unset && Math.abs(st.end - m.t) <= (m.exact ? STOP_REACH : .5) + .05);
  for (const b of [el.stopEnd, el.stopEndF]) if (b) b.hidden = off;
}

// First selection on an unset item: the tap is Start, defLen() running
// forward (pulled back if it would run past the end), in the current mode.
function placeAt(t) {
  const start = Math.max(0, Math.min(Math.round(t), st.dur - 1));
  if (st.unset) {
    const end = Math.min(st.dur, start + defLen());
    settle(Math.max(0, Math.min(start, end - defLen())), end, "start");
    return;
  }
  st.unset = false;
  st.scrub = null;
  drafts.add(st.key);
  st.end = Math.min(st.dur, start + defLen());
  st.start = Math.max(0, Math.min(start, st.end - defLen()));
  st.auto = {edge: "end", t: st.end};
  remember();
  rezoom();
  update();
}

// Each tile's caption: its time and "Thumbnail" (the caption button is
// hidden in the preview pane, app.css; exact frames are Save frame's job).
function syncPreview() {
  if (!el.exactBox) return;
  el.exactBox.hidden = st.unset;
  for (const [tile, w] of [[el.tileS, "s"], [el.tileE, "e"]]) {
    const k = tile.querySelector(".cap-k");
    k.hidden = st.unset;
    tile.querySelector(".cap-dot").hidden = st.unset;
    if (st.unset) continue;
    k.disabled = false; k.className = "cap-k"; k.textContent = "Thumbnail";
    k.setAttribute("aria-label", `${w === "s" ? "Start" : "End"}: thumbnail`);
  }
  for (const t of [el.tileS, el.tileE]) t.classList.toggle("tappable", !st.unset);
}

export {
  animateZoom, applyPicked, barStuck, bubFit, clamp01, defLen, dragStop, EDGE_W, edgeMode, endReframe,
  fillNow, filmLit, filmS, firstPick, fitDlist, fitFill, frac, HOLD_MS, lastPageScroll, limFlash, limHold, lims,
  longClip, placeAt, reframe, remember, rezoom, selBlue, setRange, setTail, settle, setTouch,
  shownEdges, stopEnd, STOP_REACH, stripBox, syncPreview, tapLimit, tlBar, tlX, update, watchBar, xCss
};
