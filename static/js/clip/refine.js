// Media Clips: Clip screen, Refine: snap points, the film strip, the rough bar, Start / End tiles.

import {
  applyPicked, barStuck, bubFit, clamp01, dragStop, EDGE_W, edgeMode, endReframe, filmLit, filmS, frac,
  HOLD_MS, lastPageScroll, limFlash, lims, longClip, placeAt, reframe, selBlue, setRange, setTouch, tlBar, tlX,
  update, xCss
} from "./range.js";   // load order
import {$app} from "../core.js";
import {api, itemParams, Settings} from "../util.js";
import {MotionTokens} from "../devpanel.js";
import {Motion} from "../shared.js";
import {el, st} from "./clip.js";
import {paneFrame, syncSaveFrame, trimSettle, vpSync} from "./preview.js";
import {isGif, MIN_LEN, tileAttrib} from "./export.js";
import {dlgData, dlgMode, dlgStrip, fmtT, framesSync, r10, r3} from "./find.js";
import {dChanged, dGoClip, dJumpTo, layoutCheck, tileLines} from "./lines.js";

// ----- snap points -----
// Dragging Start or End on the Refine bar sticks to shot cuts and to the
// edges of dialogue lines nearby, so an edge lands exactly where the next
// shot (or the next subtitle) would show, without tenth-of-a-second
// fiddling. Ticks for them fade in on the bar only while a handle is held
// (nothing at rest: the screen is busy enough).
//
// The magnet: on (the default, kept per device), an edge being dragged
// sits on the nearest cut or line edge whenever the finger is within the
// zone (12 px either side), and follows the finger otherwise: no hold, no
// catch-up. Off: no snapping while dragging at all, nor on release. The GIF's
// frame-exact cut fix, End here / Start here and Include / Trim stay.
// Each snap pulses the tick it landed on.
// Points closer than two zones apart at this zoom are thinned (cuts kept
// over line edges), so zones never overlap.
// Dev panel → Snap zones shows the zones and can change their width.
// The bubble names what it stuck to: "Cut" or "Line". Only when 12 px is
// under SNAP_MAX seconds (Refine's windows, not the whole film).
// Cuts come from the server (GET /api/cuts, cuts.py) for SNAP_SCAN seconds
// round each edge, asked for once the clip settles (the GIF export reads
// the same cached scan, so a GIF's Preview loop and the GIF agree). A snapped edge keeps its exact time (not a tenth):
// End sits half a frame before a cut (that frame out), Start a third of a
// frame before it (that frame in); End 10 ms before a line starts, Start
// where a line ends. The export, previews and stills all take those times.
const COARSE_PX = 12, SNAP_MAX = 5, SNAP_SCAN = 15, SNAP_GAP = .6;
const SNAP_ZONE = 12;      // px either side
const snapW = () => ({zone: MotionTokens.snapTune.zone || SNAP_ZONE});
const magnetOn = () => Settings.get("magnet") !== "off";
// A snap's feedback is visual only (no buzzing anywhere; iPhones have none
// and the visuals are enough).
// The landing's look, on the film itself: a white line the film's height at
// the point, with a soft glow spreading sideways over the pictures, both
// fading (about 0.25 s). A cut's splice gap turns white for that moment
// too. Reduced motion: the line only.
function snapPulse(at) {
  if (!el.tl || at == null || at < st.w0 || at > st.w1 || !el.tl.offsetParent) return;
  const still = Motion.reduced();
  const n = document.createElement("i");
  n.className = still ? "snapflash still" : "snapflash";
  n.setAttribute("aria-hidden", "true");
  n.style.left = xCss(frac(at));
  el.tl.appendChild(n);
  // It stays on its moment of the film while the view moves under it (a
  // step re-fits the view, a release zooms out), not where the point was on
  // screen.
  let alive = true;
  // While a step's edge glides there with the view, it rides the stick.
  const follow = () => {
    if (!alive || !st || !el.tl || !n.isConnected) return;
    const x = st.show && st.show.step ? st.show.t : at;
    n.style.left = xCss(frac(x));
    n.style.visibility = x < st.w0 || x > st.w1 ? "hidden" : "";
    requestAnimationFrame(follow);
  };
  requestAnimationFrame(follow);
  const gone = () => { alive = false; n.remove(); };
  n.addEventListener("animationend", gone);
  setTimeout(gone, 1200);
  // The splice lights for the moment, through the film's redraws (a re-frame glides it).
  filmS().flash = {at, until: performance.now() + 260};
  tlBar();
  setTimeout(() => { if (st && st.d && !st.unset && el.track) tlBar(); }, 280);
}
const SNAP_SPAN = 40;    // the most one /api/cuts answers (cuts.MAX_SPAN)
// One cuts ask at a time from this page: the server keeps only an account's
// newest scan going, and an older ask cut off before its first chunk
// answers an empty span, which the page would take as "no cuts there" for
// good. Every ask (the settle's, a release's, padLater's) waits for the one
// before it.
let cutsQ = Promise.resolve();
const cutsApi = (a, b) => { const it = st.item; return (cutsQ = cutsQ.catch(() => {}).then(() => api(`/api/cuts?${new URLSearchParams({start: a.toFixed(1), end: b.toFixed(1), ...itemParams(it)})}`))); };
const snapS = () => st.snap || (st.snap = {cuts: [], spans: [], fr: null, busy: false, pend: [], got: new Map()});
// Cuts are boundaries [first, last] (cuts.boundaries): a flash or
// impact frame is one, End stops before its first and Start comes in
// after its last; most are a single time ([t, t]).
function snapAdd(cuts, a, b, fr) {
  const S = snapS();
  if (fr) S.fr = fr;
  if (a != null) S.spans.push([a, b]);
  const all = [...S.cuts, ...(cuts || []).map(c => (Array.isArray(c) ? c : [c, c]))].sort((x, y) => x[0] - y[0]);
  const had = new Set(S.cuts.map(c => c[0]));
  S.cuts = all.filter((c, i) => !i || c[0] - all[i - 1][0] > .005);
  // When each cut arrived, and that a scan just answered: the film fades
  // from its even tiles to the new split, and the new splices fade in
  // rather than pop in (range.js → filmDraw).
  const now = performance.now();
  for (const c of S.cuts) if (!had.has(c[0])) S.got.set(c[0], now);
  if (a != null) filmS().xf = now;
  if (st.drag) snapTicks(st.drag.which);
  if (!st.unset && el.track && (!dlgMode() || st.both)) tlBar();     // the film re-splits at the new cuts
}
// Whether the scans so far cover [a, b] between them (not just one of them).
function spansCover(a, b) {
  const sp = snapS().spans.filter(([x, y]) => y > a && x < b).sort((p, q) => p[0] - q[0]);
  let at = a;
  for (const [x, y] of sp) { if (x > at + .5) return false; at = Math.max(at, y); if (at >= b - .5) return true; }
  return at >= b - .5;
}
let snapT = null;
function snapEnsure() {
  clearTimeout(snapT);
  snapT = setTimeout(() => { trimSettle(); snapFetch(); }, 400);   // after the clip settles (update() runs every drag frame); the preview's sound ends at the new End
}
async function snapFetch() {
  if (!st || st.unset || !st.d || st.d.unclippable || st.drag) return;
  // Only where it's used: the Refine bar zoomed in enough to snap, or a
  // GIF (its Preview loop and export read the same cuts). Not in Find or
  // on the whole film: every line tapped there would cost a long decode.
  // Refine zoomed out too: an edge let go there snaps to the nearest point
  // within REL_T (releaseSnap).
  // Wide: Refine's film is on screen beside Find, and its splices and
  // snapping need the cuts there too.
  if (!isGif() && dlgMode() && !st.both) { snapS().pend = []; return; }
  const S = snapS();
  if (S.busy) return;
  const want = [];
  for (const t of [st.start, st.end]) {
    const a = Math.max(0, t - SNAP_SCAN), b = Math.min(st.dur, t + SNAP_SCAN), w = want[want.length - 1];
    if (w && a <= w[1] && b - w[0] <= SNAP_SPAN) w[1] = Math.max(w[1], b); else want.push([a, b]);   // one ask stays within the server's cap
  }
  // The rest of the window where it snaps live (a 30-45 s clip's whole view
  // does, and the asks round its edges leave out its middle), in asks within
  // the server's cap.
  if ((!dlgMode() || st.both) && !coarse()) for (let a = st.w0; a < st.w1 - .5; a += SNAP_SPAN) want.push([a, Math.min(st.w1, a + SNAP_SPAN)]);
  // What's still to scan (asked one at a time): the film shimmers there
  // until each answers (range.js → filmShim).
  S.pend = want.filter(([a, b]) => !spansCover(a, b));
  const need = S.pend[0];
  if (!st.unset && el.track) tlBar();
  if (!need) return;
  const mine = st, [a, b] = need;
  S.busy = true;
  try {
    const j = await cutsApi(a, b);
    if (st !== mine) return;
    snapAdd(j.cuts, j.start, j.end, j.fps);
    if (j.end <= a + .5) S.spans.push([a, b, 1]);    // nothing covered (server busy or capped to nothing): don't ask again in a loop
    relRetry();
  } catch (err) {
    // Too many asks (429): try again in a while, not "no cuts here" for good.
    if (st === mine && err.status === 429) { S.busy = false; setTimeout(() => { if (st === mine) snapEnsure(); }, 6000); return; }
    if (st === mine) S.spans.push([a, b, 1]);    // no snapping there rather than asking again and again
  } finally {
    if (st === mine && S.busy) { S.busy = false; snapEnsure(); }
  }
}
// Where each kind of point puts the edge (see above), from shot cuts ([first, last] frames) and lines
// ({s, e}): shared with Quick clip (its Paused row and its frames' release
// snap).
function snapPoints(which, cuts, fr, lines) {
  const out = [];
  for (const [f, l] of cuts || []) out.push(which === "end" ? {t: f - .5 / fr, at: f, kind: "Cut"} : {t: l - .3 / fr, at: l, kind: "Cut"});
  // Line edges: where a line starts and where one ends. A gap under
  // SNAP_GAP between two lines is one boundary, not two (dense dialogue
  // would leave no free space on the bar): End stops before the next line
  // appears, Start comes in after the last one clears.
  if (lines) {
    // [time, a line starts there]: End stops 10 ms before a line starts
    // (so it doesn't show), and sits on a line's end.
    const L = [...lines].sort((a, b) => a.s - b.s), xs = [];
    L.forEach((l, i) => {
      const nx = L[i + 1], close = nx && nx.s - l.e < SNAP_GAP;
      if (!close) xs.push([l.e, false]);
      else xs.push(which === "end" ? [nx.s, true] : [l.e, false]);
      if (i === 0 || L[i - 1].e < l.s - SNAP_GAP) xs.push([l.s, true]);
    });
    for (const [x, starts] of xs) if (!out.some(p => Math.abs(p.at - x) < 1e-3))
      out.push({t: which === "end" && starts ? x - .01 : x, at: x, kind: "Line"});
  }
  return out;
}
// The paused playhead: while an edge is dragged it catches like a cut
// ("Playhead"), so dragging an edge to where the playhead is lands on it
// exactly. Not while playing, not on an edge (where a play that stopped
// holds it), and only in reach and in view, as the others.
// Live only: no tick (the playhead is its own mark), no release snap, no
// step arrow stop.
// Where the playhead was when the drag began, paused (the live one is
// pulled along by an edge dragged past it, and a recompute mid-drag would
// then put a "Playhead" point on the edge itself); once it has been pulled,
// no point.
function phPoint(which) {
  const d = st.drag, t = d ? d.ph0 : null;
  if (t == null || st.ph == null || Math.abs(st.ph - t) > 1e-6) return [];
  // The edges as they were when the drag began: once the dragged edge
  // lands on the playhead, the point must stay.
  const [lo, hi] = dragRange(which), [s0, e0] = d.was;
  if (Math.abs(t - s0) < .05 || Math.abs(t - e0) < .05) return [];
  if (t < lo || t > hi || t < st.w0 || t > st.w1) return [];
  return [{t, at: t, kind: "Playhead"}];
}
function snapTargets(which, whole = false, any = false) {
  const S = snapS(), D = dlgData(), out = snapPoints(which, S.cuts, S.fr || 24, D ? D.lines : null);
  if (any) return out;
  const [lo, hi] = dragRange(which);
  return out.filter(p => p.t >= lo && p.t <= hi && (whole || (p.at >= st.w0 && p.at <= st.w1)));
}

// ----- snap on release -----
// Where live snapping can't work (Refine zoomed out, where 12 px is
// seconds; Find's frames, 2 to 10 s apart), an edge let go goes to the nearest
// cut or line edge within REL_T. A tie leans to the safe side: End to the
// point that keeps the next shot or line out (the earlier one), Start to
// the one that keeps the previous out (the later one). Nothing that near
// (a long shot with no talk): it stays where it was dropped. Line edges
// are known at once; cuts may need a scan (GET /api/cuts, saved after the
// first time): when one arrives and the edge hasn't moved since, a nearer
// cut wins.
// Refine: only after a rough move (the edge went over REL_MOVE in the
// drag), and only within REL_T_REFINE; a small adjustment lands where it's
// let go. Find's frames keep REL_T (seconds apart, the release snap is their
// precision).
// Any release on Refine's bar with the magnet on: within REL_NEAR of a cut,
// the edge lands on it, whatever the move's size (an edge let go a frame or
// two off a cut is never meant), unless held still to zoom in first
// (placing it on purpose). Cuts only, not line edges. The step arrows aren't
// a release, so a nudge can still put an edge a frame off a cut.
const REL_T = 2, REL_T_REFINE = 1, REL_MOVE = 1.5, REL_LEAN = .25, REL_NEAR = .15;
function relBest(which, v, reach = REL_T, cutsOnly = false) {
  const pts = snapTargets(which, true);
  return relPick(cutsOnly ? pts.filter(p => p.kind === "Cut") : pts, which, v, reach);
}
function relPick(pts, which, v, reach = REL_T) {
  let best = null, bs = Infinity;
  for (const p of pts) {
    const d = Math.abs(p.at - v);
    if (d > reach) continue;
    const wrong = which === "end" ? p.at > v : p.at < v;     // the side that lets the next (previous) thing in
    const sc = d + (wrong ? REL_LEAN : 0) + (p.kind === "Cut" ? 0 : .01);
    if (sc < bs) { bs = sc; best = p; }
  }
  return best;
}
async function cutsAround(t) {
  const S = snapS(), a = Math.max(0, t - SNAP_SCAN), b = Math.min(st.dur, t + SNAP_SCAN);
  if (spansCover(a, b)) return false;
  const mine = st;
  try {
    const j = await cutsApi(a, b);
    if (st !== mine) return false;
    snapAdd(j.cuts, j.start, j.end, j.fps);
    if (j.end <= a + .5) S.spans.push([a, b, 1]);
    return true;
  } catch (err) { if (st === mine && err.status !== 429) S.spans.push([a, b, 1]); return false; }
}
// note(kind, v): say what it stuck to (the owner's bubble).
function releaseSnap(which, note, reach = REL_T, cutsOnly = false) {
  if (which !== "start" && which !== "end") return;
  const v = which === "end" ? st.end : st.start;
  const apply = p => {
    if (!p || Math.abs(p.t - (which === "end" ? st.end : st.start)) < .005) return;
    snapSet(which, p.t);
    snapPulse(p.at);
    if (note) note(p.kind, which === "end" ? st.end : st.start);
  };
  const p0 = relBest(which, v, reach, cutsOnly);
  apply(p0);
  const a = Math.max(0, v - SNAP_SCAN), b = Math.min(st.dur, v + SNAP_SCAN);
  if (spansCover(a, b)) return;
  // Cuts not scanned there yet: once they are, a nearer cut wins (if
  // nothing moved meanwhile). In Refine the settle's own scan (snapFetch)
  // brings them, and a second ask would cancel it (the server keeps only
  // an account's newest scan going); in Find it's asked for here.
  st.relPend = {which, v, p0, a, b, reach, cutsOnly, after: [st.start, st.end], mode: st.mode, at: performance.now(), apply};
  if (dlgMode()) cutsAround(v).then(() => relRetry());
}
function relRetry() {
  const r = st && st.relPend;
  if (!r) return;
  if (performance.now() - r.at > 15000 || st.mode !== r.mode || st.start !== r.after[0] || st.end !== r.after[1]) { st.relPend = null; return; }
  if (st.drag || st.fdrag || !spansCover(r.a, r.b)) return;
  st.relPend = null;
  const p1 = relBest(r.which, r.v, r.reach, r.cutsOnly);
  if (p1 && (!r.p0 || p1.at !== r.p0.at)) r.apply(p1);
}
// Refine's handle bubble, briefly, naming what the edge landed on: "Cut",
// "Line", "Playhead" (no time: `0:42.5` reads as a 42-second clip).
// Landing on no point: no bubble.
function relNote(which) {
  return (kind, t) => {
    const h = which === "end" ? el.hEnd : el.hStart, b = h && h.querySelector(".tbub");
    if (!b || !h.offsetParent || !kind) return;
    b.textContent = kind;
    bubFit(b, tlX(frac(t)));
    b.classList.add("on");
    clearTimeout(b._relT);
    b._relT = setTimeout(() => { if (!(st && st.drag)) b.classList.remove("on"); }, 1100);
  };
}
const secPx = () => (st.w1 - st.w0) / Math.max(1, el.track.getBoundingClientRect().width);
// Live snapping wherever 12 px is at most 5 s of the film (a clip up to
// about two minutes on a phone; at 2 s nothing catches on a 1:01 clip);
// beyond that, snap on release.
function coarse() { return COARSE_PX * secPx() > SNAP_MAX; }
// The magnet (see the top of this section): the nearest point within the
// zone of the finger, {p}, or null (the edge follows the finger). A line
// edge right on a cut says Cut (it's the stronger reason). Caught, it stays
// on that point until the finger is beyond SNAP_OUT of it (otherwise a
// finger wobbling at the zone's edge flips it on and off); no glide,
// nothing else held.
const SNAP_OUT = 1.5;      // × the zone: 18 px for the shipped 12
// The flick guard (without it a fast drag lights every point it passes): no
// new catch while the finger moves faster than this, in px per ms (smoothed
// over the last moves). Both tunable in the Dev panel.
const SNAP_FAST = .6, STILL_MS = 60;
const snapFast = () => (MotionTokens.snapTune.speed || SNAP_FAST * 100) / 100;
const stillMs = () => MotionTokens.snapTune.still || STILL_MS;
function snapBump(d) {
  if (d.which === "both" || coarse() || !d.targets || !magnetOn()) return null;
  const Z = snapW().zone * secPx();
  const held = d.snap && d.targets.find(p => p.at === d.snap.at);
  if (held && Math.abs(d.raw - held.at) <= Z * SNAP_OUT) return {p: held};
  if (d.vx > snapFast() && performance.now() - (d.vt || 0) < stillMs()) return null;
  let best = null;
  for (const p of d.targets) if (Math.abs(d.raw - p.at) <= Z && (!best || Math.abs(d.raw - p.at) < Math.abs(d.raw - best.at))) best = p;
  if (best && best.kind === "Line") { const c = d.targets.find(q => q.kind === "Cut" && Math.abs(q.at - best.at) < .05); if (c) best = c; }
  return best ? {p: best} : null;
}
// Live points at this zoom: closer than two zones apart are thinned, the
// paused playhead kept over a cut (it's where the person put it), a cut
// over a line edge, else the first.
const SNAP_RANK = {Playhead: 2, Cut: 1, Line: 0};
function snapThin(pts) {
  const sep = 2 * snapW().zone * secPx(), out = [];
  for (const p of [...pts].sort((a, b) => a.at - b.at)) {
    const last = out[out.length - 1];
    if (!last || p.at - last.at >= sep) { out.push(p); continue; }
    if ((SNAP_RANK[p.kind] || 0) > (SNAP_RANK[last.kind] || 0)) out[out.length - 1] = p;
  }
  return out;
}

// Snap zones (Dev panel): drawn while an edge is dragged, to tune by feel
// and screen-record. Each point's zone: green,
// orange for the one the edge sits on. A blue line is the finger. The
// readout gives the width in px, and Magnet off when it is.
let zbox = null;
function snapZones(d) {
  const on = MotionTokens.snapZones && d && d.targets && d.which !== "both" && !coarse();
  if (!on) { if (zbox) zbox.hidden = true; return; }
  if (!zbox || !zbox.isConnected) {
    zbox = document.createElement("div");
    zbox.className = "snapzones";
    el.snapTicks.after(zbox);
  }
  zbox.hidden = false;
  const W = snapW(), Z = W.zone * secPx(), O = Z * SNAP_OUT;
  const pc = t => (100 * clamp01(frac(t))).toFixed(3) + "%";
  const wd = (a, b) => (100 * (clamp01(frac(b)) - clamp01(frac(a)))).toFixed(3) + "%";
  const out = [];
  for (const p of d.targets) {
    if (p.at < st.w0 - Z || p.at > st.w1 + Z) continue;
    const cls = d.snap && d.snap.at === p.at ? "hold" : "ready";
    out.push(`<i class="z ${cls}" style="left:${pc(p.at - Z)};width:${wd(p.at - Z, p.at + Z)}"></i><i class="pt ${cls}" style="left:${pc(p.at)}"></i>`);
    if (cls === "hold") out.push(`<i class="lg" style="left:${pc(p.at - O)}"></i><i class="lg" style="left:${pc(p.at + O)}"></i>`);   // where it lets go
  }
  out.push(`<i class="fg" style="left:${pc(d.raw)}"></i>`);
  out.push(`<b class="zt">zone ${W.zone} · lets go at ${Math.round(W.zone * SNAP_OUT)} px${magnetOn() ? "" : " · magnet off"}${d.snap ? `<br>on ${d.snap.kind}` : ""}</b>`);
  zbox.innerHTML = out.join("");
}
function snapTicks(which) {
  const box = el.snapTicks;
  if (!box) return;
  const d = st.drag, on = !!d && (which === "start" || which === "end") && !coarse();
  if (d) d.targets = on ? snapThin([...snapTargets(which), ...phPoint(which)]) : null;
  // The line ticks under the film, at rest too: every line edge, however
  // near a cut. The cuts are drawn on the film itself, so the two don't
  // collide, and a scene of quick cuts would otherwise show none. (What a
  // drag catches on is d.targets, still thinned, a cut first.)
  const rest = d ? null : restTicks();
  box.classList.toggle("on", on || !!rest);
  // A cut is lit only while an edge is dragged onto it. Cleared at rest with
  // ticks showing too, or it would stay blue after the drag, even once the
  // arrows or keys have moved the edge off it.
  if (!on && filmS().lit != null) { filmS().lit = null; filmLit(); }
  if (!on && !rest) { box.replaceChildren(); return; }
  // Line edges as short ticks just under the film; the cuts are the film's splices.
  // Each tick is kept by its time and moved, so a zoom slides them with the
  // film and ruler (staying put through the zoom and then jumping would look
  // as if the lines had moved); one that comes into view, or far enough from
  // its neighbour to show, fades in.
  const seen = new Set(), keep = new Map();
  for (const i of box.children) keep.set(i.dataset.at, i);
  const want = (rest ? rest.pts : tickThin(linePts(which), d.snap ? [d.snap.at] : [])).filter(p => !seen.has(p.at.toFixed(2)) && seen.add(p.at.toFixed(2)));
  const live = new Set();
  for (const p of want) {
    const k = String(p.at), left = `${(100 * clamp01(frac(p.at))).toFixed(3)}%`;
    let i = keep.get(k);
    if (!i) {
      i = document.createElement("i");
      i.className = box.children.length && !Motion.reduced() ? "ln in" : "ln";
      i.dataset.at = k;
      box.appendChild(i);
    }
    if (i.style.left !== left) i.style.left = left;
    i.classList.toggle("lit", rest ? rest.lit.has(k) : !!(d.snap && Math.abs(d.snap.at - p.at) < 1e-6));
    live.add(k);
  }
  for (const [k, i] of keep) if (!live.has(k)) i.remove();
}
// The line edges in the window for one edge (two lines under SNAP_GAP apart
// are one boundary: snapPoints). Without the cuts, or a line edge right on
// one would be left out.
const linePts = which => {
  const D = dlgData(), pad = 2 * SNAP_GAP;
  if (!D) return [];
  const near = D.lines.filter(l => l.e >= st.w0 - pad && l.s <= st.w1 + pad);
  return snapPoints(which, null, snapS().fr || 24, near).filter(p => p.at >= st.w0 && p.at <= st.w1).sort((a, b) => a.at - b.at);
};
// Ticks closer than TICK_GAP px would run together (a long clip zoomed out):
// one of them is kept, one in `keep` over any other.
const TICK_GAP = 5;
function tickThin(pts, keep = []) {
  const sep = TICK_GAP * secPx(), kept = p => keep.some(t => Math.abs(p.at - t) < 1e-6), out = [];
  for (const p of pts) {
    const last = out[out.length - 1];
    if (!last || p.at - last.at >= sep) out.push(p);
    else if (kept(p)) { if (kept(last)) out.push(p); else out[out.length - 1] = p; }
  }
  return out;
}
// Refine's ticks at rest: its film on screen, a clip, dialogue, zoomed in
// enough to snap. The armed edge's line edges, plus the one the other edge
// sits on; those an edge sits on lit.
function restTicks() {
  if (!st || !st.d || st.unset || !el.track || (dlgMode() && !st.both) || st.ddrag || st.fdrag) return null;
  const D = dlgData();
  if (!D || !D.lines.length) return null;
  // Called on every redraw of the film (glides included): only the lines
  // near the window, and the answer kept until something it reads changes.
  const S = snapS(), key = `${st.start}|${st.end}|${st.armed}|${st.w0}|${st.w1}|${S.cuts.length}|${el.track.clientWidth}`;
  if (st.restMemo && st.restMemo.key === key && st.restMemo.D === D) return st.restMemo.v;
  const v = restCalc();
  st.restMemo = {key, D, v};
  return v;
}
function restCalc() {
  if (coarse()) return null;
  const on = w => p => Math.abs(p.t - (w === "end" ? st.end : st.start)) < 1e-3;
  const a = st.armed === "start" ? "start" : "end", o = a === "end" ? "start" : "end";
  const pts = linePts(a), mine = pts.find(on(a)), other = linePts(o).find(on(o));
  if (other && !pts.some(p => Math.abs(p.at - other.at) < 1e-6)) { pts.push(other); pts.sort((x, y) => x.at - y.at); }
  const at = [mine, other].filter(Boolean).map(p => p.at);
  return {pts: tickThin(pts, at), lit: new Set(at.map(String))};
}
function snapLit(p) {
  if (!el.snapTicks) return;
  for (const i of el.snapTicks.children) i.classList.toggle("lit", !!p && Math.abs(+i.dataset.at - p.at) < 1e-6);
  filmS().lit = p && p.kind === "Cut" ? p.at : null;
  filmLit();
}
// A snapped End's own frame is the one before the cut: its still is taken
// half a frame before End (a still at End itself shows the next shot).
const onTenth = t => Math.abs(t * 10 - Math.round(t * 10)) < 1e-6;
const endFrameT = e => (onTenth(e) ? e : e - .5 / (snapS().fr || 24));
// Start's mirror (otherwise a Preview snapped onto a cut shows the previous
// shot for its first moment, which the export doesn't). The export's first
// frame is the first one at or after Start. The preview's frames sit a
// millisecond or two after the source's (its own frame grid), so a seek to
// exactly Start lands on the frame before: every time for a Start on a
// frame (a cut), and for a Start between frames that frame isn't in the
// export at all. The pane aims at the middle of the export's first frame
// instead, as the stop at End aims inside its last.
const startFrameT = s => {
  const fr = +snapS().fr || (st.ap && st.ap.vfDt ? 1 / st.ap.vfDt : 0);
  if (!(fr > 1)) return s + .015;                     // no frame rate yet: a nudge past a cut's rounding
  const j = Math.ceil(s * fr - .02);                  // a cut's ms-rounded time counts as on its frame
  return Math.min((j + .5) / fr, s + 1.5 / fr);
};
// Sets the dragged edge to a snap point: the same stops as a drag (limits).
function snapSet(which, t) {
  if (which === "start") setRange(dragStop("start", Math.min(t, st.end - MIN_LEN)), st.end);
  else setRange(st.start, dragStop("end", Math.max(t, st.start + MIN_LEN)));
  return which === "end" ? st.end : st.start;
}

// ----- step arrows -----
// A quick tap on Find's Start / End tab (released within STEP_TAP_MS
// without moving) puts round buttons either side of it: `|‹ ‹` before it,
// `› ›|` after. They stay while that edge is the last touched, and go on a
// tap elsewhere or when a drag starts.
// The snap arrows (|‹ ›|, 36 px): a tap moves the edge to the nearest cut
// or line edge that way (the magnet's points, with the magnet off too),
// with the burst and the naming bubble. Tap only: a hold does nothing, so
// letting go never jumps the edge (if a hold stepped frames, a release a
// moment too soon would snap instead).
// The nudge arrows (‹ ›, 28 px, inside the snap ones): a tap moves the
// edge one frame; held, a frame at a time until let go.
// Nothing plays, and the pane shows that edge's frame meanwhile. At the
// max length or the other edge: the red limit flash, no move. A step past
// Refine's window re-frames it.
// Quick clip's frames tabs have them too: show() takes what a step does
// there and when the arrows go (its own state, not the Clip screen's); the
// Clip screen's is the default.
const STEP_TAP_MS = 300, STEP_HOLD_MS = 400, STEP_REPEAT_MS = 90;
// Skip-style: a chevron with a bar on the side it stops at, |‹ and ›|.
const CHEV = d => `<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><path d="${d < 0 ? "M6.5 6v12M17 6l-6 6 6 6" : "M17.5 6v12M7 6l6 6-6 6"}" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
// A plain chevron for the one-frame nudge, ‹ and ›.
const NUDGE = d => `<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path d="${d < 0 ? "M15 6l-6 6 6 6" : "M9 6l6 6-6 6"}" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
const STEP_B = 36, STEP_N = 28, STEP_UNDER = 14;   // under a Refine grip: its touch area reaches 12 px below
const Step = (() => {
  let box = null, which = null, anchor = null, ad = null, raf = 0, rep = null;
  // Find's and Quick clip's lists scroll inside their own box, which the
  // arrows can't ride without being cut off at its edges: a scroll there
  // puts them away, like a tap elsewhere. A scroll the arrows caused
  // themselves (a step that brought the edge into view) doesn't.
  let scrollers = [], stepAt = 0;
  const onScroll = () => { if (which && performance.now() - stepAt > 700) hide(); };
  // The layout last chosen, and where its grip was: while the grip moves,
  // the layout is kept (the arrows ride along); it's chosen afresh only
  // with the grip still, so a glide never flips them.
  let mode = null, lastX = null;
  // The Clip screen's: steps through stepSnap / stepFrame; gone when that
  // edge isn't the last touched or a drag starts.
  const clipAd = () => {
    const mine = st;
    return {
      snap: stepSnap, frame: stepFrame,
      alive: w => st === mine && !!st && !st.unset && st.lastTouch === w && !st.drag && !st.ddrag && !st.fdrag,
      shown: w => { st.stepEdge = w; st.barEdge = false; cutsAround(w === "end" ? st.end : st.start).then(() => {}); updateTiles(); },   // Find doesn't scan cuts on its own
      hidden: () => { if (st) st.stepEdge = null; if (st && st === mine && st.d) updateTiles(); },
    };
  };
  // [snap back, nudge back, nudge on, snap on], left to right
  const btns = () => [...box.querySelectorAll(".stepb")];
  function build() {
    box = document.createElement("div");
    box.className = "steparr";
    box.hidden = true;
    // Jumps outside, nudges inside: `|‹ ‹ › ›|`, as Refine's arrow bar.
    box.innerHTML = `<button type="button" class="stepb" data-k="snap" data-d="-1">${CHEV(-1)}</button>`
      + `<button type="button" class="stepb nudge" data-k="nudge" data-d="-1">${NUDGE(-1)}</button>`
      + `<button type="button" class="stepb nudge" data-k="nudge" data-d="1">${NUDGE(1)}</button>`
      + `<button type="button" class="stepb" data-k="snap" data-d="1">${CHEV(1)}</button>`;
    document.body.appendChild(box);   // moved into the Clip screen's box by show()
    for (const b of btns()) {
      const d = +b.dataset.d, nudge = b.dataset.k === "nudge";
      b.addEventListener("pointerdown", e => {
        if (e.button || !which) return;
        e.preventDefault();
        try { b.setPointerCapture(e.pointerId); } catch {}
        const w = which;
        rep = {held: false, t: setTimeout(function again() {
          if (!rep || which !== w) return;
          rep.held = true;
          if (!nudge) return;              // a held snap arrow does nothing
          stepAt = performance.now();
          ad.frame(w, d);
          rep.t = setTimeout(again, STEP_REPEAT_MS);
        }, STEP_HOLD_MS)};
      });
      const up = e => {
        if (!rep) return;
        clearTimeout(rep.t);
        const held = rep.held;
        rep = null;
        stepAt = performance.now();
        if (!held && e.type === "pointerup" && which) { if (nudge) ad.frame(which, d); else ad.snap(which, d); }
        // The step moves the grip, and the arrows with it, before the
        // phone's click for this tap comes; that click then lands beside
        // them and would count as a tap elsewhere, clearing the last-touched
        // edge and the arrows. The page's tap-elsewhere rule skips clicks
        // this soon after a press here.
        if (st) st.touchEnd = performance.now();
      };
      b.addEventListener("pointerup", up);
      b.addEventListener("pointercancel", up);
      b.addEventListener("click", e => { e.stopPropagation(); });     // not a tap elsewhere (the blue stays)
      b.addEventListener("keydown", e => {
        if ((e.key === "Enter" || e.key === " ") && which) { e.preventDefault(); stepAt = performance.now(); if (nudge) ad.frame(which, d); else ad.snap(which, d); }
      });
    }
  }
  function show(w, a, own = null) {
    if (!a || (!own && st.unset)) return;
    if (!box || !box.isConnected) build();
    // Inside the Clip screen's own scroll box, so its scroll carries them
    // like the grip; the page elsewhere (Quick clip).
    const host = $app.classList.contains("clipbox") ? $app : document.body;
    if (box.parentElement !== host) host.appendChild(box);
    if (which && ad) ad.hidden();
    which = w; anchor = a; ad = own || clipAd();
    mode = null; lastX = null;
    const [bl, nl, nr, br] = btns();
    const name = w === "end" ? "End" : "Start";
    bl.setAttribute("aria-label", `${name}: back to the previous cut or line`);
    br.setAttribute("aria-label", `${name}: on to the next cut or line`);
    nl.setAttribute("aria-label", `${name}: back one frame`);
    nr.setAttribute("aria-label", `${name}: on one frame`);
    box.hidden = false;
    cancelAnimationFrame(raf);
    for (const s of scrollers) s.removeEventListener("scroll", onScroll);
    scrollers = [];
    // Not the Clip screen's box: its scroll carries them; only a list
    // scrolling inside it puts them away.
    for (let n = a.parentElement; n && n !== document.body && n !== $app; n = n.parentElement) {
      if (/auto|scroll/.test(getComputedStyle(n).overflowY)) { n.addEventListener("scroll", onScroll, {passive: true}); scrollers.push(n); }
    }
    ad.shown(w);
    follow();
  }
  function hide() {
    if (!which) return;
    which = null; anchor = null;
    if (rep) { clearTimeout(rep.t); rep = null; }
    if (box) box.hidden = true;
    cancelAnimationFrame(raf);
    for (const s of scrollers) s.removeEventListener("scroll", onScroll);
    scrollers = [];
    ad.hidden();
  }
  // Rides its anchor (a glide, a scroll, a re-frame) every frame while shown.
  function follow() {
    if (!which) return;
    if (!ad.alive(which) || !anchor.isConnected || !anchor.offsetParent) { hide(); return; }
    const r = anchor.getBoundingClientRect(), B = STEP_B, N = STEP_N, gap = 6, g2 = 4;
    const y = r.top + r.height / 2 - B / 2, W = document.documentElement.clientWidth;
    const [bl, nl, nr, br] = btns();
    // Either side of it, the jumps outermost: `|‹ ‹ [grip] › ›|`. All four
    // on its outer side when the inward pair would sit on the other grip or
    // tab, or off the card (on a short clip End's arrow would cover Start's
    // grip): `End |‹ ‹ › ›|`, `|‹ ‹ › ›| Start`. Position i's width: W(i).
    const card = (anchor.closest(".detail, .dpanel, .tl") || document.documentElement).getBoundingClientRect();
    const oth = otherAnchor(anchor), o = oth && oth.offsetParent ? oth.getBoundingClientRect() : null;
    const hits = (x, w) => !!o && x < o.right && x + w > o.left && y < o.bottom && y + B > o.top;
    // They may hang up to 16 px past the card's sides (into the page's
    // margin, never off the screen): with the nudges, a clip's End at rest
    // has about 60 px of card to its right on a phone, 74 needed.
    const L = Math.max(4, card.left - 16), R = Math.min(W - 4, card.right + 16);
    // xs: the four buttons' left edges, in order.
    const Wd = i => (i % 3 ? N : B);
    const fits = xs => xs.every((x, i) => x >= L && x + Wd(i) <= R && !hits(x, Wd(i)));
    const row = x0 => [x0, x0 + B + g2, x0 + B + N + 2 * g2, x0 + B + 2 * N + 3 * g2];
    const rowW = 2 * N + 2 * B + 3 * g2;
    const split = [r.left - gap - N - g2 - B, r.left - gap - N, r.right + gap, r.right + gap + N + g2];
    const side = row(which === "end" ? r.right + gap : r.left - gap - rowW);
    const above = row(Math.max(L, Math.min(R - rowW, r.left + r.width / 2 - rowW / 2)));
    const moving = lastX !== null && Math.abs(r.left - lastX) > .5;
    lastX = r.left;
    // When neither side layout fits (a 0.1 s clip at the item's very start
    // or end), all four sit in a row above the grip, on the card.
    // Refine's grips have a layout of their own ("under"), though nothing
    // shows the arrows on them (the arrow bar steps those edges): one row
    // under the grip, centred on it and kept inside the card, clear of the
    // grip's touch area (12 px below it), so they'd be where the thumb lifts
    // off. Find's tabs and Quick clip's use the layouts above.
    // Out of sight while their grip is: scrolled off the screen or under the
    // pinned Export bar, whose taps they'd take.
    let floor = innerHeight;
    for (const bar of document.querySelectorAll("#afterSel, .qbar")) {
      const q = bar.offsetParent || getComputedStyle(bar).position === "fixed" ? bar.getBoundingClientRect() : null;
      if (q && q.height && q.top < floor && q.bottom > y) floor = q.top;
    }
    // On a grip: under it unless that row would be under the pinned Export bar
    // or off the screen (a short window, the wide layout's card running to
    // the bar): then beside it as Find's tabs do, so they're still there.
    // Chosen once when they appear and kept while shown (otherwise a page
    // scroll toward the bar flips them back and forth); scrolled under the
    // bar after that, they hide (off).
    const grip = !!anchor.closest(".handle"), underY = r.bottom + STEP_UNDER;
    if (grip && !mode) mode = underY + B <= floor ? "under" : fits(split) ? "split" : fits(side) ? "side" : "above";
    else if (!grip && (!moving || !mode)) mode = fits(split) ? "split" : fits(side) ? "side" : "above";
    let xs = mode === "split" ? split : mode === "side" ? side : above, yy = y;
    if (mode === "above") yy = r.top - B - 6;
    if (mode === "under") {
      // Roomier than the side layouts: 10 px between buttons.
      const cl = card.left + 8, cr = card.right - 8, gu = 10, wu = 2 * N + 2 * B + 3 * gu;
      const x0 = Math.max(cl, Math.min(cr - wu, r.left + r.width / 2 - wu / 2));
      xs = [x0, x0 + B + gu, x0 + B + N + 2 * gu, x0 + B + 2 * N + 3 * gu];
      yy = r.bottom + STEP_UNDER;
    }
    // On the page, not the screen (pinned to the screen and re-placed each
    // frame, they'd trail behind a page scroll, as phones scroll ahead of
    // this code). Placed from the box's own origin, so
    // the page's scroll carries them like the grip.
    const org = box.getBoundingClientRect();
    [bl, nl, nr, br].forEach((n, i) => {
      const w = Wd(i);
      n.style.transform = `translate(${Math.max(2, Math.min(W - w - 2, xs[i])) - org.left}px, ${yy + (B - w) / 2 - org.top}px)`;
    });
    box.classList.toggle("off", yy < 0 || yy + B > floor);
    raf = requestAnimationFrame(follow);
  }
  return {show, hide, get which() { return which; }};
})();
// The other edge's grip or tab, beside a grip or tab the arrows ride.
function otherAnchor(a) {
  const h = a.closest(".handle");
  if (h) { const o = h.parentElement.querySelector(`.handle.${h.classList.contains("end") ? "start" : "end"} .tab`); return o; }
  const w = a.dataset && a.dataset.which, box = a.parentElement;
  return w && box ? box.querySelector(`[data-which="${w === "end" ? "start" : "end"}"]`) : null;
}
// The tap on a grip or tab that shows the arrows: down and up within
// STEP_TAP_MS, no move. (A hold-to-zoom isn't one.)
const stepTap = d => !!d && performance.now() - d.t0 < STEP_TAP_MS && !d.stepMoved;
// Every step re-fits the view, as a released drag or a key does (otherwise
// stepping End from 0:11 to 0:04 leaves the wide window).
function stepDone(which, from) {
  if (!dlgMode() || st.both) reframe({which, from});
  else dChanged();
}
// The paused playhead is a jump target too, as it is for a drag (phPoint):
// not while playing, not on an edge, and not in Find full screen, where
// neither the playhead nor the pane shows.
function phStop() {
  const t = st.ph;
  if (t == null || (st.ap && st.ap.playing) || Math.abs(t - st.start) < .05 || Math.abs(t - st.end) < .05
      || document.documentElement.classList.contains("findfull")) return [];
  return [{t, at: t, kind: "Playhead"}];
}
function stepSnap(which, dir) {
  const cur = which === "end" ? st.end : st.start, [lo, hi] = dragRange(which);
  let best = null;
  for (const p of [...snapTargets(which, true, true), ...phStop()]) {
    if (dir > 0 ? p.t > cur + 1e-3 : p.t < cur - 1e-3) {
      if (!best || Math.abs(p.t - cur) < Math.abs(best.t - cur) - 1e-6 || (Math.abs(p.t - best.t) < 1e-6 && p.kind === "Cut")) best = p;
    }
  }
  if (!best) return;
  if (best.t < lo - 1e-6 || best.t > hi + 1e-6) { limFlash("red", which); return; }
  const v = snapSet(which, best.t);
  st.limHit = null;
  snapPulse(best.at);
  relNote(which)(best.kind, v);
  stepDone(which, cur);
}
function stepFrame(which, dir) {
  const fr = +snapS().fr || 24, cur = which === "end" ? st.end : st.start, [lo, hi] = dragRange(which);
  const want = Math.round((cur + dir / fr) * 1000) / 1000;
  if (want < lo - 1e-6 || want > hi + 1e-6) { limFlash("red", which); return; }
  snapSet(which, want);
  st.limHit = null;
  stepDone(which, cur);
}

// ----- Refine's arrow bar -----
// `|‹ ‹ › ›|` in one bar right of the magnet, always there, in the armed
// grip's blue: they move the armed edge (st.armed, End on opening). The
// jumps (|‹ ›|) go to the next cut or line edge that way; the nudges a
// frame, held: a frame at a time until let go. An arrow that can't move
// (the edge at a limit) greys. After a step the pane shows that edge's
// frame, until the playhead, a drag, a play or a tap elsewhere takes it
// back.
function barShow(w) {
  if (!st || st.unset) return;
  st.stepEdge = w;
  st.barEdge = true;
  updateTiles();
}
function barRest() {
  if (!st || !st.barEdge) return;
  st.barEdge = false;
  st.stepEdge = null;
  if (st.d) updateTiles();
}
function barSync() {
  const b = el.stepBar;
  if (!b || !st || !st.d || st.unset) return;
  const w = st.armed === "start" ? "start" : "end", name = w === "end" ? "End" : "Start";
  const cur = w === "end" ? st.end : st.start, [lo, hi] = dragRange(w);
  if (b.dataset.w !== w) {
    b.dataset.w = w;
    const say = {"snap-1": "back to the previous cut or line", "nudge-1": "back one frame", "nudge1": "on one frame", "snap1": "on to the next cut or line"};
    for (const x of b.children) x.setAttribute("aria-label", `${name}: ${say[x.dataset.k + x.dataset.d]}`);
  }
  for (const x of b.children) {
    const off = +x.dataset.d < 0 ? cur <= lo + 1e-3 : cur >= hi - 1e-3;
    if (x.classList.contains("off") !== off) { x.classList.toggle("off", off); x.setAttribute("aria-disabled", String(off)); }
  }
}
function bindStepBar() {
  const b = el.stepBar;
  if (!b) return;
  let rep = null;
  const step = x => {
    if (!st || st.unset) return;
    const w = st.armed === "start" ? "start" : "end", d = +x.dataset.d;
    if (x.classList.contains("off")) {
      // A greyed arrow says why when it's the length limit: the red flash.
      const mx = lims().max, out = w === "end" ? d > 0 : d < 0;
      if (out && mx && st.end - st.start >= mx - 1e-3) limFlash("red", w);
      return;
    }
    if (x.dataset.k === "nudge") stepFrame(w, d); else stepSnap(w, d);
    barShow(w);
    barSync();
  };
  for (const x of b.children) {
    const nudge = x.dataset.k === "nudge";
    x.addEventListener("pointerdown", e => {
      if (e.button || !st || st.unset) return;
      e.preventDefault();
      try { x.setPointerCapture(e.pointerId); } catch {}
      rep = {held: false, t: setTimeout(function again() {
        if (!rep) return;
        rep.held = true;
        if (!nudge) return;              // a held jump does nothing, so letting go never jumps
        step(x);
        rep.t = setTimeout(again, STEP_REPEAT_MS);
      }, STEP_HOLD_MS)};
    });
    const up = e => {
      if (!rep) return;
      clearTimeout(rep.t);
      const held = rep.held;
      rep = null;
      if (!held && e.type === "pointerup") step(x);
      if (st) st.touchEnd = performance.now();
    };
    x.addEventListener("pointerup", up);
    x.addEventListener("pointercancel", up);
    x.addEventListener("click", e => { e.stopPropagation(); });     // not a tap elsewhere
    x.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); step(x); } });
  }
  barSync();
}

// The magnet's button: the left end of Refine's footer, an orange disc when
// on, a grey outline when off; remembered on this device. A tap says which
// in a small bubble above it for about 1.5 s.
function bindMagnet() {
  const b = el.magnetBtn, n = el.magNote;
  if (!b) return;
  const paint = () => { const on = magnetOn(); b.classList.toggle("on", on); b.setAttribute("aria-pressed", String(on)); };
  paint();
  b.addEventListener("click", () => {
    Settings.set("magnet", magnetOn() ? "off" : "on");
    paint();
    if (!n) return;
    n.textContent = magnetOn() ? "Snapping on" : "Snapping off";
    // The tail points at the magnet's centre.
    const g = (b.querySelector("svg") || b).getBoundingClientRect();
    n.style.setProperty("--mtail", `${((g.left + g.right) / 2 - n.getBoundingClientRect().left).toFixed(1)}px`);
    n.classList.add("on");
    clearTimeout(n._t);
    n._t = setTimeout(() => n.classList.remove("on"), 1500);
  });
}

// ----- the film: drag an edge's grip, arrow keys -----
// Only grabbing a grip does anything to the clip; the film itself moves
// the Preview playhead (bindKnob).

function timeAt(clientX, free = false) {
  const r = el.track.getBoundingClientRect(), f = (clientX - r.left) / r.width;
  return st.w0 + (free ? f : clamp01(f)) * (st.w1 - st.w0);     // free: past the bar's ends too
}

// tenths: rounds to tenths (as Refine does), else to whole seconds. Only
// what moves is rounded: the other edge keeps its exact time, and moving the
// whole selection keeps its length exactly.
// Returns the value it landed on (Start for "both").
const floorT = (x, tenths) => (tenths ? Math.floor(x * 10 + 1e-6) / 10 : Math.floor(x + 1e-6));
const ceilT = (x, tenths) => (tenths ? Math.ceil(x * 10 - 1e-6) / 10 : Math.ceil(x - 1e-6));
function moveTo(which, t, tenths = false) {
  const rnd = tenths ? r10 : Math.round, step = MIN_LEN;
  t = rnd(t);
  if (which === "start") {
    let v = Math.min(Math.max(0, t), st.end - step);
    v = dragStop("start", floorT(v, tenths));
    setRange(r10(v), st.end);
    return st.start;
  } else if (which === "end") {
    let v = Math.max(Math.min(st.dur, t), st.start + step);
    v = dragStop("end", Math.min(st.dur, ceilT(v, tenths)));
    setRange(st.start, r10(v));
    return st.end;
  }
  // "both": t is the new Start; the length stays as it is.
  // Moved by a rounded amount, not rounded to it: a snapped edge stays
  // exact (rounding would put a snapped End back past its cut).
  const len = Math.max(step, st.end - st.start);
  const s = Math.min(Math.max(0, st.start + rnd(t - st.start)), st.dur - len);
  setRange(r3(s), r3(s + len));
  return st.start;
}

// No fine drag (moving the finger up or down off the bar to slow the edge):
// hold-to-zoom gives the tenths, and pulling the thumb down to see the Start
// pill would slow it by surprise. Only sideways movement counts, always at
// full speed.
// Where the handle can go while dragging (unsnapped): the item's ends, a
// second from the other edge, the max clip length. The finger's own
// position (d.u) is never clamped: past a stop the handle waits there and
// moves again only once the finger is back on it, so finger and pill stay
// together (clamping d.u would let the pill run ahead of the finger after
// swiping into the other edge and back).
function dragRange(which) {
  const {max} = lims();
  if (which === "start") return [max ? Math.max(0, st.end - max) : 0, st.end - MIN_LEN];
  if (which === "end") return [st.start + MIN_LEN, max ? Math.min(st.dur, st.start + max) : st.dur];
  return [0, st.dur - Math.max(MIN_LEN, st.end - st.start)];
}
// The bubble over the dragged edge's stick while it's stuck to a snap
// point, naming it (Cut, Line, Playhead); letting go hides it.
function dragTabs() {
  const d = st.drag;
  for (const [h, w, v] of [[el.hStart, "start", st.start], [el.hEnd, "end", st.end]]) {
    // Moving the whole selection: Start's bubble only (on a short clip the
    // two would stack).
    const mine = !!d && (d.which === w || (d.which === "both" && w === "start"));
    const b = h.querySelector(".tbub"), on = mine && !!d.snap;
    // Stuck to a snap point: shown at once, naming it (Cut); no time.
    if (on) { const txt = d.snap.kind; if (b.textContent !== txt) b.textContent = txt; bubFit(b, tlX(frac(st.show ? st.show.t : v))); }   // kept while it fades
    b.classList.toggle("on", on);
  }
}
// The handle follows the finger, not the snapped value (within a snap of
// it: past a stop or a limit it stays at the stop); on release it settles
// on the snapped value. st.show: {which, t} drawn instead of the value.
function settleShow() {
  const sh = st.show;
  if (!sh) return;
  const to = sh.which === "end" ? st.end : st.start;
  if (Motion.reduced() || Math.abs(sh.t - to) < 1e-3) { st.show = null; tlBar(); return; }
  const mine = st, from = sh.t, t0 = performance.now(), D = Motion.ms("quick"), job = st.show = {which: sh.which, t: from};
  const step = now => {
    if (st !== mine || st.show !== job) return;
    const q = Math.min(1, (now - t0) / (D || 1)), to2 = job.which === "end" ? st.end : st.start;
    job.t = from + (to2 - from) * Motion.ease(q);
    if (q < 1) { tlBar(); requestAnimationFrame(step); }
    else { st.show = null; tlBar(); }
  };
  requestAnimationFrame(step);
}

function bindTimeline() {
  const tl = el.tl;
  tl.addEventListener("pointerdown", e => {
    if (e.button !== 0) return;
    // Only an edge's grip (with a mouse, its stick too) moves anything here.
    // The film between them belongs to the Preview playhead (bindKnob); the
    // whole clip is moved in Find.
    const target = e.target.closest(".handle");
    if (!target) return;
    // One finger drags: a second one (on either edge) is ignored, and so are
    // its moves and its lift below (otherwise it jumps the dragged edge, and
    // lifting it ends the drag).
    if (st.drag) return;
    endReframe();
    const which = target.dataset.which;
    // Mouse: focus it, so the arrow keys carry on from here (and it stays
    // highlighted to show that). Touch: no lingering focus/highlight.
    if (e.pointerType === "mouse") target.focus({preventScroll: true});
    // Relative from here, so grabbing never jumps.
    e.preventDefault();
    tl.setPointerCapture(e.pointerId);
    st.show = null;
    const raw = which === "end" ? st.end : st.start;
    // g0: where the handle sits from the finger at the grab, so re-syncing
    // lands back on that, not on the finger itself.
    Step.hide();               // a drag starts
    barRest();
    // off: the pointer's distance from the stick at the grab (the grip hangs
    // outward). Only movement within the bar, shifted by that, moves the
    // edge (onMove), so the grip is back under the pointer when it returns.
    const stk = target.querySelector(".stick"), off = stk ? e.clientX - stk.getBoundingClientRect().left : 0;
    st.drag = {which, target, pid: e.pointerId, x: e.clientX, x00: e.clientX, y0: e.clientY, off, raw, u: raw, g0: raw - timeAt(e.clientX, true), tenths: !!st.zoom, slow: false,
               was: [st.start, st.end], t0: performance.now(),
               ph0: st.ph != null && !(st.ap && st.ap.playing) ? st.ph : null};   // the paused playhead, a snap point (phPoint)
    st.lastTouch = which;
    applyPicked();
    target.classList.add("active");
    tl.classList.add("dragging");
    if (which !== "both") tl.classList.toggle("grab-end", which === "end");   // snap ticks on the far side
    snapTicks(which);
    updateTiles();
    if (which !== "both") { const d = st.drag; requestAnimationFrame(() => pan(d)); armHold(d); }
  });
  // An edge held still for HOLD_MS while dragged zooms the bar to a third
  // of the view, at most EDGE_W s, round it, the edge staying where it is
  // on screen. Short clips too: their whole-clip view is about three times
  // the clip, so a held edge gains the most there.
  const holdW = () => Math.min(EDGE_W, (st.w1 - st.w0) / 3);
  const armHold = d => {
    clearTimeout(d.hold);
    if (!st.zoom || st.unset || st.hz) return;
    if (globalThis.__holdLongOnly && !longClip()) return;   // headless checks that drag slowly at a fixed scale set this
    // Not while pushing past the bar's end to pan: that edge is moving.
    const r = el.track.getBoundingClientRect();
    if (d.x < r.left || d.x > r.right) return;
    d.hx = d.x;
    d.hold = setTimeout(() => zoomIn(d), HOLD_MS);
  };
  const zoomIn = d => {
    if (!st || st.drag !== d || st.hz || !st.zoom || st.unset) return;
    const tr = el.track.getBoundingClientRect();
    if (d.x < tr.left || d.x > tr.right) return;
    const v = d.which === "end" ? st.end : st.start, f = (v - st.w0) / Math.max(1e-6, st.w1 - st.w0);
    // Caught on a point with the finger up to 18 px off it: the finger takes
    // the snapped time, or the first move after the zoom would let go and
    // jump the edge to the finger.
    if (d.snap) { d.u = d.raw = v; d.fedAt = d.snap.at; d.fedClear = false; }
    const ZW = holdW();
    let a = v - f * ZW;
    a = Math.max(0, Math.min(Math.max(0, st.dur - ZW), a));
    const from = [st.w0, st.w1], to = [a, Math.min(st.dur, a + ZW)];
    st.hz = {which: d.which};
    // The finger keeps its place on the time it holds as the scale changes.
    const regrip = () => { d.g0 = d.u - timeAt(d.x, true); };
    if (Motion.reduced()) { [st.w0, st.w1] = to; regrip(); snapTicks(d.which); update(); return; }
    const t0 = performance.now(), D = Motion.ms("base");
    const step = now => {
      if (!st || st.drag !== d || !st.hz) return;
      const k = Motion.ease(Math.min(1, (now - t0) / (D || 1)));
      st.w0 = from[0] + (to[0] - from[0]) * k;
      st.w1 = from[1] + (to[1] - from[1]) * k;
      regrip();
      st.tlOnly = true; update(); st.tlOnly = false;
      snapTicks(d.which);                 // the line ticks ride the zoom too
      if (k < 1) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  };
  const onMove = e => {
    if (!st || !st.drag) return;
    if (e.pointerId != null && e.pointerId !== st.drag.pid) return;   // another finger (the re-runs here carry none)
    const d = st.drag, r = el.track.getBoundingClientRect(), mdx = Math.abs(e.clientX - d.x);
    d.cy = e.clientY;
    // The finger's speed over the last moves (the flick guard, snapBump).
    const now = performance.now();
    // A finger that stopped sends no moves: a gap over STILL_MS starts afresh
    // (otherwise a flick that stops dead by a cut never catches).
    const inst = mdx / Math.max(1, now - (d.vt || now - 16));
    d.vx = now - (d.vt || now) > stillMs() ? inst : (d.vx || 0) * .3 + .7 * inst;
    d.vt = now;
    if (Math.abs(e.clientX - d.x00) > 4) d.stepMoved = true;
    const [lo, hi] = dragRange(d.which);
    // Sideways only, full speed, and only what happens over the bar
    // (otherwise a mouse taken off the side and brought back leaves the grip
    // ahead of it). Past the bar's end the pan moves the edge (pan, below),
    // or it waits at the bar's end; coming back, the pointer counts again
    // from there, so the grip is under it.
    const inBar = x => Math.min(r.right + d.off, Math.max(r.left + d.off, x));
    d.u += (inBar(e.clientX) - inBar(d.x)) * (st.w1 - st.w0) / Math.max(1, r.width);
    d.raw = Math.min(hi, Math.max(lo, d.u));
    d.x = e.clientX;
    if (d.which !== "both" && !st.hz && (Math.abs(d.x - (d.hx ?? d.x)) > 3 || d.panning)) armHold(d);   // still moving: not held yet
    // Quiet until the finger has moved past the tap threshold: a tap or a
    // still press on a grip (arming it, hold-to-zoom) never moves its edge,
    // so a frame-exact step isn't pulled onto a cut.
    if (!d.stepMoved) return;
    d.tenths = !!st.zoom;
    // Dragged into a stretch not scanned for cuts yet (panned past it): ask
    // for it, one ask at a time per drag (the server keeps only an
    // account's newest scan going); the points come in when it answers.
    if (!d.asking && magnetOn() && !coarse() && !spansCover(Math.max(0, d.raw - 2), Math.min(st.dur, d.raw + 2))) {
      d.asking = true;
      cutsAround(d.raw).finally(() => { d.asking = false; if (st && st.drag === d) snapTicks(d.which); });
    }
    const sb = snapBump(d), sn = sb && sb.p;
    const v = sn ? snapSet(d.which, sn.t) : moveTo(d.which, d.raw, d.tenths);
    // The window pans with an edge dragged to its side: zoomed in, or a long
    // clip's whole-clip view.
    if (edgeMode() || (longClip() && d.which !== "both")) {
      // The whole clip moved: the framed edge stays on the bar.
      const W = st.w1 - st.w0, m = .6, ev = d.which !== "both" ? v : st.start;
      let a = ev < st.w0 + m ? ev - m : ev > st.w1 - m ? ev + m - W : st.w0;
      a = Math.max(0, Math.min(st.dur - W, a));
      if (Math.abs(a - st.w0) > 1e-6) { st.w0 = a; st.w1 = a + W; snapTicks(d.which); }
    }
    // Feedback once per landing: a different point than the last one fed
    // back in this drag, or the same one after the finger went clear of it.
    if (d.fedAt != null && Math.abs(d.raw - d.fedAt) > snapW().zone * secPx() * SNAP_OUT) d.fedClear = true;
    if ((sn && sn.at) !== (d.snap && d.snap.at)) {
      if (sn && (sn.at !== d.fedAt || d.fedClear)) { snapPulse(sn.at); d.fedAt = sn.at; d.fedClear = false; }
      d.snap = sn;
      snapLit(sn);
    }
    snapZones(d);
    // Drawn at the finger while that's within a snap of the value (on the
    // point itself while stuck to one).
    st.show = {which: d.which, t: sn ? v : Math.abs(d.raw - v) <= (d.tenths ? .05 : .5) + 1e-6 ? d.raw : v};
    tlBar();
    dragTabs();
    // Held still: snap again with the speed gone (one more pass, not a loop).
    clearTimeout(d.settleT);
    if (!e.again) d.settleT = setTimeout(() => { if (st && st.drag === d) onMove({clientX: d.x, clientY: d.cy, again: true}); }, stillMs() + 20);
  };
  tl.addEventListener("pointermove", onMove);
  // Held past the bar's end on a long clip: the edge keeps going (faster
  // the further out), the window panning with it.
  const pan = d => {
    if (!st || st.drag !== d) return;
    const r = el.track.getBoundingClientRect(), over = d.x < r.left ? d.x - r.left : d.x > r.right ? d.x - r.right : 0;
    const now = performance.now(), dt = Math.min(.05, (now - (d.pt || now)) / 1000);
    d.pt = now;
    const was = d.panning;
    d.panning = !!over && (edgeMode() || longClip()) && d.which !== "both";
    if (d.panning) clearTimeout(d.hold);
    else if (was) armHold(d);                     // back on the bar: a hold can start again
    if (over && (edgeMode() || longClip()) && d.which !== "both" && dt > 0) {
      const [lo, hi] = dragRange(d.which);
      d.u = Math.min(hi, Math.max(lo, d.u + Math.sign(over) * Math.min(12, 1.5 + Math.abs(over) / 8) * dt));   // never past a stop
      onMove({clientX: d.x, clientY: d.cy != null ? d.cy : d.y0});
    }
    requestAnimationFrame(() => pan(d));
  };
  const end = e => {
    if (e && e.pointerId != null && st && st.drag && e.pointerId !== st.drag.pid) return;   // another finger lifted
    if (!st || !st.drag) return;
    clearTimeout(st.drag.settleT);
    // Lifted after stopping: one last pass at the finger, the speed by now (a flick lifted mid-move doesn't catch).
    if (st.drag.stepMoved && st.drag.which !== "both") onMove({clientX: st.drag.x, clientY: st.drag.cy ?? st.drag.y0, again: true});
    st.touchEnd = performance.now();
    st.drag.target.classList.remove("active");
    clearTimeout(st.drag.hold);
    const {which: dw, was: dwas, snap: dsnap} = st.drag;
    const tapped = stepTap(st.drag) && !st.hz;
    const zoomedOut = coarse(), zoomedIn = !!st.hz;
    st.drag = null;
    if (st.dRenderOwed) update();       // the lines list skipped during the drag (range.js update)
    snapTicks(null);
    snapZones(null);
    dragTabs();
    // Zoomed out, live snapping can't help: the edge goes to the nearest cut or line on release.
    if (dw === "start" || dw === "end") {
      const v0 = dw === "end" ? dwas[1] : dwas[0], v = dw === "end" ? st.end : st.start;
      // Also where the cuts aren't scanned yet at the release point: live
      // snapping had no cuts there to use.
      const unscanned = !spansCover(Math.max(0, v - SNAP_SCAN), Math.min(st.dur, v + SNAP_SCAN));
      if ((zoomedOut || unscanned) && !dsnap && Math.abs(v - v0) > REL_MOVE && magnetOn()) { st.show = null; releaseSnap(dw, relNote(dw), REL_T_REFINE); }
      // Let go just off a cut (any move, any zoom): onto it.
      // Not after a hold-to-zoom: zoomed in, the edge is being placed on
      // purpose; live snapping still catches there.
      else if (!dsnap && !tapped && !zoomedIn && v !== v0 && magnetOn()) releaseSnap(dw, relNote(dw), REL_NEAR, true);
    }
    settleShow();
    st.limHit = null;
    tl.classList.remove("dragging");
    vpSync();          // the pane's Preview icon catches up (held during the drag)
    if (st.hz && !Motion.reduced()) st.rulerOut = performance.now() + Motion.ms("base");   // the ruler rides the glide out
    st.hz = null;      // zoomed in on a held edge: back out to the whole clip
    reframe();         // re-frame only on release, never under the finger (and glide there)
    // A quick tap on a grip only arms it (the arrows are in the footer), and
    // the pane shows that edge's frame, as after a step.
    if (tapped && (dw === "start" || dw === "end")) barShow(dw);
  };
  tl.addEventListener("pointerup", end);
  tl.addEventListener("pointercancel", end);
  // The finger's capture lost with no lift seen: the drag ends all the same,
  // or "one finger per drag" would lock out every drag after.
  tl.addEventListener("lostpointercapture", end);

  for (const h of [el.hStart, el.hEnd]) {
    const which = h.dataset.which;
    h.addEventListener("keydown", e => {
      // Alt+←/→ a tenth, in Full too.
      const tenth = e.altKey && /^Arrow(Left|Right)$/.test(e.key);
      const step = tenth ? .1 : e.shiftKey ? 10 : 1;
      const delta = {ArrowLeft: -step, ArrowDown: -step, ArrowRight: step, ArrowUp: step,
                     PageDown: -10, PageUp: 10}[e.key];
      if (delta == null) return;
      e.preventDefault();
      if (st.lastTouch !== which) setTouch(which);
      st.show = null;
      moveTo(which, (which === "end" ? st.end : st.start) + delta, tenth || !!st.zoom);
      reframe();          // every press re-frames, as a released drag does
    });
  }
}

// ----- full strip (the rough bar) -----
// Find: scrolls the list or frames. Refine: with nothing selected a tap
// places a clip (the only way in for a file with neither subtitles nor
// thumbnails); with a selection it only shows where the clip and the
// window sit (dragging the clip's box here is fiddly, and Find picks
// far-off spots better). Nothing in Refine moves the whole clip (the film
// only moves the playhead).

function bindStrip() {
  const strip = el.strip;
  const timeOn = clientX => {
    const r = strip.getBoundingClientRect();
    return clamp01((clientX - r.left) / r.width) * st.dur;
  };
  // Refine before a selection: just scrub; the selection lands on release.
  const place = clientX => {
    st.scrub = timeOn(clientX);          // shown in the Start tile above
    updateTiles();
  };
  let dragging = false, listing = false, dtap = null;
  // Find's bar only scrolls the list or frames, also before a selection.
  // Wide: the same, Find being there beside Refine.
  const scrolls = () => dlgStrip() || !!st.both;
  // Dialogue mode: the clip's own hit zone is its drawn box, at least 20 px wide.
  const onClip = (x, min = 20) => {
    const r = el.ssel.getBoundingClientRect(), pad = Math.max(0, (min - r.width) / 2);
    return x >= r.left - pad && x <= r.right + pad;
  };
  strip.addEventListener("pointerdown", e => {
    if (e.button !== 0) return;
    if (!scrolls() && !st.unset) return;     // Refine with a selection: display only
    e.preventDefault();
    if (scrolls()) {
      // Nothing happens yet: a tap acts on release, a sideways drag scrubs
      // the list, a vertical swipe is the page scrolling (pointercancel).
      // A touch that lands while the page is still flinging just stops it.
      dtap = {x: e.clientX, y: e.clientY, fling: performance.now() - lastPageScroll < 250, dlg: true};
      return;
    }
    if (e.pointerType !== "mouse") {
      // Timeline mode by touch, and no selection yet in either mode: the
      // same wait (a mouse can't scroll, so it acts at once). A tap places
      // the first selection; a sideways drag previews, placing on release.
      dtap = {x: e.clientX, y: e.clientY, fling: performance.now() - lastPageScroll < 250, dlg: false};
      return;
    }
    if (e.pointerType === "mouse") strip.focus({preventScroll: true});   // arrows carry on from here
    startDrag(e);
  });
  function startDrag(e) {
    try { strip.setPointerCapture(e.pointerId); } catch {}
    strip.classList.add("active");
    dragging = true;
    st.stripDragging = true;
    place(e.clientX);
  }
  strip.addEventListener("pointermove", e => {
    if (dtap && !listing && !dragging) {
      const dx = Math.abs(e.clientX - dtap.x), dy = Math.abs(e.clientY - dtap.y);
      if (dx > 10 && dx > dy * 1.5) {
        if (dtap.dlg) { listing = true; try { strip.setPointerCapture(e.pointerId); } catch {} }
        else { startDrag(e); return; }
      }
    }
    if (listing) dJumpTo(timeOn(e.clientX));
    else if (dragging) place(e.clientX);
  });
  const end = e => {
    if (dtap) {
      const t = dtap;
      dtap = null;
      if (listing) { listing = false; st.touchEnd = performance.now(); return; }
      if (!dragging) {
        const tap = e.type === "pointerup" && !t.fling
          && Math.abs(e.clientX - t.x) < 10 && Math.abs(e.clientY - t.y) < 10;
        if (!tap) return;
        // A tap landing in the bar's top 8 px was most likely meant for the
        // row above (Find | Refine); a drag from there still works.
        if (e.pointerType !== "mouse" && e.clientY - strip.getBoundingClientRect().top < 8) return;
        st.touchEnd = performance.now();
        if (t.dlg) { if (!st.unset && onClip(e.clientX)) dGoClip(true); else dJumpTo(timeOn(e.clientX)); }
        else if (st.unset) placeAt(timeOn(e.clientX));
        return;
      }
    }
    if (listing) { listing = false; st.touchEnd = performance.now(); return; }
    if (!dragging) return;
    dragging = false;
    st.touchEnd = performance.now();
    strip.classList.remove("active");
    st.stripDragging = false;
    if (st.unset && e.type === "pointerup") placeAt(timeOn(e.clientX));
    else { st.scrub = null; updateTiles(); }
  };
  strip.addEventListener("pointerup", end);
  strip.addEventListener("pointercancel", end);
  // Refine with nothing selected: the first arrow press places a selection.
  strip.addEventListener("keydown", e => {
    const k = /^(Arrow(Left|Right|Up|Down)|Page(Up|Down))$/.test(e.key);
    if (!k || scrolls() || !st.unset) return;
    e.preventDefault();
    placeAt(0);
  });
}

// ----- Start / End tiles above the timeline -----
// Preview: Plex's preview thumbnails, updated live while dragging (one
// request in flight per tile). Exact: full-quality frames from the server
// (Render exact frames), until the range or image-subtitle setting changes.
// No selection yet: the Start tile shows the spot being scrubbed.

// The preview pane: one full-width 16:9 frame. It shows the edge being
// dragged, else the playhead's frame (paneFrame): End's tile for a playhead
// on End, the Start tile (its thumbnail following the playhead) otherwise.
// Both tiles stay built; the other is only hidden, so switching is instant.
function paneShow() {
  if (!el.tileS) return;
  // Playing: the tile holding the video stays (moving it mid-play would only jolt it).
  if (st.ap && st.ap.playing && !st.drag && !st.ddrag && !st.fdrag && !st.phHeld) return;
  const tile = st.unset ? "start" : paneFrame().tile;
  el.tileS.classList.toggle("shown", tile === "start");
  el.tileE.classList.toggle("shown", tile === "end");
}

function fadePic(img) {
  const go = () => img.animate([{opacity: 0}, {opacity: 1}], {duration: Motion.ms("base"), easing: Motion.EASE});
  if (img.complete && img.naturalWidth) { go(); return; }
  img.style.opacity = "0";
  const done = ok => { img.style.opacity = ""; if (ok) go(); };
  img.addEventListener("load", () => done(true), {once: true});
  img.addEventListener("error", () => done(false), {once: true});
}

function setTile(tile, src, cap, ph, err = false, html = false) {
  const img = tile.querySelector("img"), phEl = tile.querySelector(".tile-ph");
  if (src) {
    // The pane going from no picture to one (opening a screen, a first
    // frame): the picture fades in once it has loaded, rather than popping
    // on. A picture replacing another (scrubbing) swaps straight away.
    const fresh = img.hidden || !img.getAttribute("src");
    if (img.getAttribute("src") !== src) img.src = src;
    img.hidden = false; phEl.hidden = true;
    if (fresh && !Motion.reduced()) fadePic(img);
  } else {
    img.hidden = true; img.removeAttribute("src");
    phEl.hidden = false; phEl.classList.toggle("err", err);
    if (html) phEl.innerHTML = ph; else phEl.textContent = ph || "";
  }
  if (cap != null) tile.querySelector(".cap-t").textContent = cap;
}

function updateTiles() {
  if (!el.tileS || !st.thumbS) return;
  const k = st.drag ? st.drag.which : st.ddrag ? st.ddrag.which : st.stripDragging ? "strip" : st.unset ? null : st.lastTouch;
  el.tileS.classList.toggle("active", k === "start" || selBlue(k));
  el.tileE.classList.toggle("active", !st.unset && (k === "end" || selBlue(k)));
  paneShow();
  vpSync();
  syncSaveFrame();
  setOneTile(st.unset);                         // no selection yet: one big Start tile
  drawScrub();
  if (st.unset) {
    // Holding on the strip previews that spot; otherwise Dialogue mode shows
    // the middle of the list (dScrub), Timeline a plain "No selection".
    if (st.scrub != null) previewTile(st.thumbS, "Start", Math.round(st.scrub));
    else if (dlgMode() && st.listT != null) previewTile(st.thumbS, "No selection ·", st.listT);
    else { st.thumbS.tile.dataset.mode = ""; st.thumbS.loaded = null; setTile(el.tileS, null, "No selection", ""); }
    tilePrompt(st.scrub == null);
    st.thumbE.tile.dataset.mode = ""; st.thumbE.loaded = null;
    setTile(el.tileE, null, "", "End");
    tileLines();
    tileAttrib();
    return;
  }
  tilePrompt(false);
  const pf = paneFrame();
  previewTile(st.thumbS, "Start", pf.mid ? pf.t : st.start);
  previewTile(st.thumbE, "End", st.end);
  tileLines();
  tileAttrib();
}

// One big Start tile <-> two tiles. After the first draw, the switch is
// animated: the Start tile glides between full and half width and the
// timeline below slides to its new place (both FLIP), and whatever appears
// fades in where it stands (opacity only, no movement).
// No selection yet in Refine: the prompt sits in the picture, over a dimmed
// frame, with a blue ↓ at the bar (the bar is under the picture). Off while
// a hold on the bar previews a spot. Find has no prompt: its bar only
// scrolls, and a frame or a line is the way in.
function tilePrompt(on) {
  const pr = el.tileS.querySelector(".tile-prompt");
  if (!pr) return;
  on = on && !dlgMode();
  el.tileS.classList.toggle("prompting", on);
  pr.hidden = !on;
  if (!on) return;
  pr.innerHTML = `<span>Tap the bar to start</span><b aria-hidden="true">↓</b>`;
}

function setOneTile(one) {
  const tiles = el.tileS.parentElement, exactRow = el.exactBox;
  const stripRow = el.tlwrap.previousElementSibling;
  const changed = tiles.classList.contains("one") !== one;
  const animate = changed && st.tilesDrawn && typeof el.tileS.animate === "function"
    && !matchMedia("(prefers-reduced-motion: reduce)").matches;
  const top = n => n.getBoundingClientRect().top;
  const before = animate ? el.tileS.getBoundingClientRect() : null;
  const tilesBottom0 = animate ? tiles.getBoundingClientRect().bottom : 0;
  const rowTop0 = animate ? top(stripRow) : 0;
  tiles.classList.toggle("one", one);
  el.tileE.hidden = one;
  exactRow.hidden = one;          // settle the layout now, so the slide below is measured right
  st.tilesDrawn = true;
  if (!animate) return;
  const after = el.tileS.getBoundingClientRect();
  if (!before.width || !after.width) return;
  // Everything below the tiles rides the tiles' bottom edge: one curve, one
  // duration. Things that stay (the strip row and the timeline block, which
  // holds the card, prompt and labels) start where they were; things that
  // appear start where their neighbour above was, and fade in over the same
  // move, from the first frame, so nothing pops in after the motion ends.
  const ease = Motion.EASE, opts = {duration: Motion.SWAP_MS, easing: ease};
  const slide = (n, dy, fade) => {
    if (n.hidden) return;
    const from = {transform: `translateY(${dy}px)`}, to = {transform: "none"};
    if (fade) { from.opacity = 0; to.opacity = 1; }
    if (dy || fade) n.animate([from, to], opts);
  };
  el.tileS.animate([
    {transformOrigin: "0 0", transform: `translate(${before.left - after.left}px, ${before.top - after.top}px) scale(${before.width / after.width})`},
    {transformOrigin: "0 0", transform: "none"}], opts);
  const dyTiles = tilesBottom0 - tiles.getBoundingClientRect().bottom;   // the tiles' bottom edge
  const dyRow = rowTop0 - top(stripRow);                                  // the timeline's own move
  // End emerges from behind the shrinking Start tile, never over it.
  if (!el.tileE.hidden) el.tileE.animate([{opacity: 0}, {opacity: 0, offset: .35}, {opacity: 1}], opts);
  slide(exactRow, dyTiles, true);
  slide(stripRow, dyRow, false);
  slide(el.tlwrap, dyRow, false);
  slide(el.afterSel, barStuck() ? 0 : dyRow, true);    // pinned: fades in where it stands
  for (const n of one ? [el.unsetMsg] : [st.noCardFade ? null : el.detail, el.ssel, el.win].filter(Boolean)) {
    if (!n.hidden) n.animate([{opacity: 0}, {opacity: 1}], opts);
  }
}

// Blue marker on the strip at the spot being scrubbed (or typed) before a
// selection exists.
function drawScrub() {
  const on = st.unset && st.scrub != null;
  el.scrubMk.hidden = !on;
  if (on) el.scrubMk.style.left = `${st.scrub / st.dur * 100}%`;
}

function previewTile(th, label, t) {
  const cap = `${label} ${fmtT(t)}`;
  if (st.thumbsOff) { th.tile.dataset.mode = "preview"; setTile(th.tile, null, cap, "No preview"); return; }
  if (th.tile.dataset.mode !== "preview") { th.loaded = null; setTile(th.tile, null, cap, ""); }
  else { const c = th.tile.querySelector(".cap-t"); if (c.textContent !== cap) c.textContent = cap; }   // every scroll step: only on a change
  if (th.tile.dataset.mode !== "preview") th.tile.dataset.mode = "preview";
  const want = Math.round(t / 2) * 2;          // Plex indexes every few seconds; fewer requests
  if (want !== th.loaded) { th.want = want; pumpThumb(th); }
}

// One request in flight per tile; when it lands, fetch the latest wanted time.
function pumpThumb(th) {
  if (th.busy || th.want == null || st.thumbsOff) return;
  const t = th.want, mine = st;
  th.want = null;
  th.busy = true;
  const img = new Image();
  img.onload = () => {
    if (st !== mine) return;
    th.busy = false;
    if (th.tile.dataset.mode === "preview") { setTile(th.tile, img.src); th.loaded = t; }
    pumpThumb(th);
  };
  img.onerror = () => {
    if (st !== mine) return;
    // 404 = no preview thumbnails for this file: tiles say so; exact frames still work.
    th.busy = false;
    // Not once the grid's frames have loaded: one failed tile (a timeout)
    // would stop the grid and hide the switcher.
    if (st.fok) return;                        // the tile keeps its picture; the next move asks again
    st.thumbsOff = true;
    updateTiles();
    layoutCheck();                             // wide, frames only: back to one column
    framesSync();
  };
  img.src = `/api/thumb/${st.d.part_id}/${t}`;
}

// A typed time, for dialogue search's Go to.
// Seconds, or null if empty or a field is out of range (14:75). A tenth
// after "." counts ("14:10.3").
function textToSecs(text) {
  const [ip, dp = ""] = text.split(".");
  // With colons, by its fields (1:5 is 1:05, 1:2:3 is 1:02:03; read as bare
  // digits they'd be 0:15 and 1:23).
  if (ip.includes(":")) {
    const f = ip.split(":").map(x => x.trim());
    if (f.length > 3 || f.some(x => !/^\d{1,2}$/.test(x) && x !== f[0]) || !/^\d+$/.test(f[0])) return null;
    const n = f.map(Number), sec = n[n.length - 1], min = n.length > 1 ? n[n.length - 2] : 0;
    if (sec >= 60 || (n.length === 3 && min >= 60)) return null;
    return (n.length === 3 ? n[0] * 3600 : 0) + min * 60 + sec + (+(dp.replace(/\D/g, "").slice(0, 1) || 0)) / 10;
  }
  const dg = ip.replace(/\D/g, "");
  if (!dg) return null;
  const s = +dg.slice(-2), m = +(dg.slice(-4, -2) || 0), h = +(dg.slice(0, -4) || 0);
  if (s >= 60 || (dg.length > 4 && m >= 60)) return null;
  return h * 3600 + m * 60 + s + (+(dp.replace(/\D/g, "").slice(0, 1) || 0)) / 10;
}

export {
  bindMagnet, bindStrip, bindTimeline, cutsAround, endFrameT, magnetOn, paneShow, previewTile, releaseSnap, snapEnsure,
  barRest, barShow, barSync, bindStepBar, relPick, snapPoints, Step, stepTap,
  snapS, snapTicks, spansCover, startFrameT, textToSecs, timeAt, updateTiles
};
