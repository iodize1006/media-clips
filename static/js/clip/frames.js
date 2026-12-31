// Media Clips: Clip screen, Find: the frames view and Find full screen.

import {dlgData, dlgMode, dlgTrack, FR_LOADS, FR_OPEN, FR_STEP, framesSync, frameTimes, setFrStep} from "./find.js";   // load order
import {ActPop, pageTo} from "../core.js";
import {api, shortTime} from "../util.js";
import {Motion} from "../shared.js";
import {FULL_SVG} from "../ui.js";
import {drafts, el, onScreen, st} from "./clip.js";
import {
  applyPicked, defLen, dragStop, firstPick, fitDlist, fitFill, limHold, lims, reframe, remember, rezoom, setTail,
  stripBox, tapLimit, update
} from "./range.js";
import {magnetOn, previewTile, releaseSnap, Step, stepTap, updateTiles} from "./refine.js";
import {apPlay} from "./preview.js";
import {
  dCenterSel, dChanged, dGeo, dJumpBtn, dJumpTo, dRender, dScrub, dSearchRow, goDraw, layoutCheck, setMode, tAt, WIDE
} from "./lines.js";
import {Nav} from "../main.js";

// ----- Find's frames -----
// Find shows either the dialogue lines or the item's frames (the server's
// preview thumbnails, one every FR_STEP s), switched by the corner button.
// Everything else about Find holds: the rough bar scrolls the grid and its
// band shows what's in view; with nothing selected the pane shows the
// frame in the middle of the view; the first tap on a frame makes the
// clip that frame's stretch (FR_STEP s); after that a tap opens Start here / End here over
// that frame (as a line's do), so no row moves. Frames in the clip have the
// amber outline, Start / End tags on the edge frames.
// A silence row switches to frames at that silence. Frames load as they
// come near the view, FR_LOADS at a time, nearest the middle first.
const fv = () => dlgMode() && st.fview === "frames";
const FPAD = 56;                                      // the grid's top padding: the corner buttons float over it
const PLAY_ROW = 48;                                  // the row ▶ Play clip takes under the search field (app.css: .playlow)
// The room the floating buttons take over the top of the list or grid.
function topRoom() {
  const c = el.dpanel && el.dpanel.classList;
  return FPAD + (c && c.contains("playlow") && !c.contains("imgside") ? PLAY_ROW : 0);
}
const FGUT = 44;                                      // the row times' gutter (the grid's left padding past 12 px)
function fCols() { return Math.max(3, Math.floor((el.dfscroll.clientWidth - 24 - FGUT) / 150)); }
function fBuild() {
  if (st.fbuilt) return;
  st.fbuilt = true;
  setFrStep(st.fstep || FR_OPEN);
  if (!st.fsteps) fSteps();
  st.ffail = 0; st.fbusy = 0; st.fwant = new Set();
  const gen = st.fgen = {};                 // loads begun for an earlier step don't count (fPump)
  // The stop spot: a red line across the frame it falls in, at its place
  // within the frame's stretch; dashed for an estimate, as on the strip.
  const m = st.marker, mk = t => m && m.t >= t && (m.t < t + FR_STEP || t + FR_STEP >= st.dur)
    ? `<i class="fmk${m.exact ? "" : " approx"}" style="left:${(100 * Math.min(1, (m.t - t) / FR_STEP)).toFixed(1)}%" aria-hidden="true"></i>` : "";
  // As few nodes a tile as will do (a 3-hour film at 2 s is 5,400 tiles):
  // the picture is added when it loads (fPump), the row's time is the tile's ::before.
  el.dframes.innerHTML = frameTimes(st.dur).map((t, k) => { const at = shortTime(t); return `<li data-k="${k}" data-t="${t}" data-at="${at}"><button class="dfr" type="button" tabindex="${k ? -1 : 0}" aria-label="${at}"><span class="frs-img">${mk(t)}</span></button></li>`; }).join("");
  const mine = st;
  const io = st.fio = new IntersectionObserver(es => {
    if (st !== mine || st.fgen !== gen) { io.disconnect(); return; }
    for (const x of es) { if (x.isIntersecting) st.fwant.add(x.target); else st.fwant.delete(x.target); }
    fPump();
  }, {root: el.dfscroll, rootMargin: "50% 0px"});
  el.dframes.querySelectorAll(":scope > li").forEach(li => io.observe(li));
  fKeys();
}
// The grid is one tab stop (with one per frame, Clip options and Export
// would be a thousand presses away on a film): the arrow keys move between
// frames, Home / End to the first and last; Enter picks as a tap.
function fKeys() {
  const g = el.dframes;
  if (g._keys) return;
  g._keys = true;
  const roam = b => {
    for (const x of g.querySelectorAll('.dfr[tabindex="0"]')) if (x !== b) x.tabIndex = -1;
    b.tabIndex = 0;
  };
  g.addEventListener("focusin", e => { const b = e.target.closest(".dfr"); if (b) roam(b); });
  g.addEventListener("keydown", e => {
    const b = e.target.closest(".dfr");
    if (!b || e.altKey || e.ctrlKey || e.metaKey) return;
    const lis = g.children, k = +b.parentElement.dataset.k, cols = +g.style.getPropertyValue("--fcols") || fCols();
    const to = {ArrowRight: k + 1, ArrowLeft: k - 1, ArrowDown: k + cols, ArrowUp: k - cols, Home: 0, End: lis.length - 1}[e.key];
    if (to == null) return;
    e.preventDefault();
    const li = lis[Math.max(0, Math.min(lis.length - 1, to))], nb = li && li.querySelector(".dfr");
    if (!nb) return;
    roam(nb);
    nb.focus({preventScroll: true});
    li.scrollIntoView({block: "nearest"});
  });
}
function fPump() {
  if (!fv() || st.thumbsOff) return;
  const g = el.dfscroll, mid = g.scrollTop + g.clientHeight / 2, mine = st, gen = st.fgen;
  while (st.fbusy < FR_LOADS && st.fwant.size) {
    let best = null, bd = Infinity;
    for (const li of st.fwant) { const d = Math.abs(li.offsetTop + li.offsetHeight / 2 - mid); if (d < bd) { bd = d; best = li; } }
    st.fwant.delete(best);
    if (best.dataset.st) continue;
    best.dataset.st = "load";
    st.fbusy++;
    const img = document.createElement("img"), li = best;
    img.alt = "";
    img.hidden = true;
    li.querySelector(".frs-img").prepend(img);
    img.onload = () => {
      if (st !== mine || st.fgen !== gen) return;
      st.fbusy--; st.fok = true;
      img.hidden = false; li.classList.add("on"); li.dataset.st = "on";
      fPump();
    };
    img.onerror = () => {
      if (st !== mine || st.fgen !== gen) return;
      st.fbusy--;
      li.dataset.st = "miss";
      // The first three tried all failed, none loaded: no preview
      // thumbnails for this file (one Plex timeout doesn't decide it).
      if (!st.fok && ++st.ffail >= 3) { fNone(); return; }
      li.classList.add("miss");
      fPump();
    };
    img.src = `/api/thumb/${st.d.part_id}/${li.dataset.t}`;
  }
}
// ----- how far apart the frames are -----
// Steps side by side at the grid's top left: 10 s, 5 s, and as close as the
// server's own thumbnails go (2 s on Plex's usual setting; FR_CLOSEST at
// the least, or a long film is ten thousand tiles). A step they're too far
// apart for isn't offered; with one step left there's no switch.
const FR_CLOSEST = 2;
function stepsFor(spacing) {
  if (!spacing) return [10, 5];                          // not known: nothing finer than was always shown
  const near = Math.max(FR_CLOSEST, Math.ceil(spacing - .25)), out = [10, 5].filter(s => s >= near);
  if (near < 5) out.push(near);
  return out.length ? out : [10];
}
async function fSteps() {
  const mine = st;
  st.fsteps = [];
  let spacing = null;
  try { spacing = (await api(`/api/thumbs/${st.d.part_id}`)).spacing; } catch { /* not known */ }
  if (st !== mine) return;
  st.fsteps = stepsFor(spacing);
  if (!st.fsteps.includes(FR_STEP)) fStep(st.fsteps[0]);     // opened closer than there are thumbnails for
  stepDraw();
}
function stepDraw() {
  if (!el.dstep) return;
  const s = st.fsteps || [];
  el.dstep.hidden = s.length < 2 || !!st.thumbsOff;
  if (el.dstep.childElementCount !== s.length) el.dstep.innerHTML = s.map(x => `<button type="button" data-step="${x}">${x} s</button>`).join("");
  for (const b of el.dstep.children) b.setAttribute("aria-pressed", String(+b.dataset.step === FR_STEP));
}
// The grid again at another step, on what was in the middle of the view:
// the clip when it's in view, else the time there.
function fStep(s) {
  if (s === FR_STEP || !st.fbuilt || st.fdrag) return;
  const g = el.dfscroll, G = fGeo(), c = fClipY();
  const inView = c && c.b > g.scrollTop + topRoom() && c.a < g.scrollTop + g.clientHeight;
  // Not scrolled since the last switch: the time that one kept, or each step's rounding adds up.
  const mid = st.fmid != null ? st.fmid : inView ? (st.start + st.end) / 2 : G ? fTAt(G, g.scrollTop + (topRoom() + g.clientHeight) / 2) : st.start;
  if (st.fpop) { st.fpop = false; ActPop.hide(); }
  st.ftap = null;
  st.fstep = s;
  st.fbuilt = false;
  if (st.fio) st.fio.disconnect();
  st.fbv = st.fbTw = null;                               // the outline is drawn afresh, not slid across
  st.fcolsK = null;
  fBuild();
  stepDraw();
  fPaint();
  fScrollTo(mid);
  st.fmid = mid;
  fScrub();
  st.fplayK = null;
  st.fUserAt = performance.now();                        // the playhead's border comes back without moving the grid
  fFollow(st.fplayT);
  fPump();
}

function fNone() {
  st.thumbsOff = true;
  stepDraw();
  if (st.fio) st.fio.disconnect();
  st.fwant = new Set();
  if (dlgTrack()) fSet("lines");
  layoutCheck();                               // wide, frames only: back to one column
  framesSync();
  updateTiles();
}
// Rows are all one height: times to and from scroll positions.
function fGeo() {
  // The grid's own column count (--fcols, set in fPaint), not one worked out
  // from a width that may have just changed (mid-resize the rows would go wrong).
  return gridGeo(el.dframes, +el.dframes.style.getPropertyValue("--fcols") || fCols(), FR_STEP);
}
// ----- the frames' selection, shared with Quick clip's frames -----
// A grid of equal tiles (its children, `cols` across): its geometry, the
// clip's band over it in flow coordinates (row × row width + x in the
// row), its pieces and the Start / End tabs on its ends. Quick clip passes
// its own grid, layer and tabs; tile indices are the grid's children.
function gridGeo(grid, cols, step) {
  const lis = grid.children;
  if (!lis.length) return null;
  if (!lis[0].offsetWidth) return null;                 // hidden (lines or Refine showing): nothing to measure
  // Row pitch from the first row to the last, not row 0 to row 1: the tiles
  // are 16:9 at a fractional width, so one row's offsetTop step is rounded
  // (64 for 63.875) and that error added up per row puts the outline ~20 px
  // off by row 42 on a phone. Over the whole grid the rounding spreads to
  // nothing.
  const nRows = Math.floor((lis.length - 1) / cols), lastRow = lis[nRows * cols];
  const top0 = lis[0].offsetTop, h = lis[0].offsetHeight, rowH = nRows > 0 && lastRow ? (lastRow.offsetTop - top0) / nRows : h + 8;
  // Each column's left and right, read off the first row (whole pixels per
  // tile, as fSegs reads them, so the band lines up with the outline);
  // a short file's missing columns extrapolated. Flow coordinates (fBand).
  const x0 = lis[0].offsetLeft, w = lis[0].offsetWidth, gx = cols > 1 && lis[1] ? lis[1].offsetLeft - x0 - w : 6, cx = [], cw = [];
  for (let c = 0; c < cols; c++) { const li = lis[c]; cx.push(li ? li.offsetLeft - x0 : c * (w + gx)); cw.push(li ? li.offsetWidth : w); }
  return {cols, top0, h, rowH: Math.max(1, rowH), per: cols * step, x0, w, gx, cx, cw, rowW: cx[cols - 1] + cw[cols - 1]};
}
// A tile's start in flow coordinates; the row at a y in the grid (a gap
// counts for the row below's top half); the tile at a point in the grid.
const gridFl = (G, k) => Math.floor(k / G.cols) * G.rowW + G.cx[k % G.cols];
const gridRow = (G, y) => Math.max(0, Math.floor((y - G.top0 + (G.rowH - G.h) / 2) / G.rowH));
function gridKAt(G, x, y, n) {
  const col = Math.max(0, Math.min(G.cols - 1, Math.floor((x - G.x0 + G.gx / 2) / (G.w + G.gx))));
  return Math.max(0, Math.min(n - 1, gridRow(G, y) * G.cols + col));
}
// The dashed spans in flow coordinates: a split edge tile's outer half
// (Start's left, End's right); both edges split in one tile: all of it.
function bandHalves(G, kS, kE, pS, pE) {
  const out = [];
  if (pS && pE && kS === kE) { out.push([gridFl(G, kS), gridFl(G, kS) + G.cw[kS % G.cols]]); return out; }
  if (pS) { const a = gridFl(G, kS); out.push([a - 1e6, a + G.cw[kS % G.cols] / 2]); }
  if (pE) { const a = gridFl(G, kE); out.push([a + G.cw[kE % G.cols] / 2, a + 1e6]); }
  return out;
}
const fTAt = (G, y) => Math.min(st.dur, Math.max(0, (y - G.top0) / G.rowH * G.per));
function fScrollTo(t, where = .5) {
  const G = fGeo();
  if (!G) return;
  const y = G.top0 + Math.floor(t / G.per) * G.rowH, g = el.dfscroll;
  st.fAutoUntil = performance.now() + 300;              // not a hand scroll (fFollow)
  st.fmid = null;                                       // (a step switch sets its own again, fStep)
  g.scrollTop = Math.max(0, where === .5 ? y + G.rowH / 2 - g.clientHeight / 2 : y - g.clientHeight * where);
}
// The clip's top and bottom in the grid (its first and last frames' rows),
// in the grid's scroll space.
function fClipY() {
  const G = fGeo();
  if (!G || st.unset) return null;
  const ra = Math.floor(st.start / G.per), rb = Math.floor(Math.max(st.start, st.end - 1e-3) / G.per);
  return {a: G.top0 + ra * G.rowH, b: G.top0 + rb * G.rowH + G.h};
}
function fScrollSmooth(top, smooth = true) {
  const g = el.dfscroll, sm = smooth && !Motion.reduced();
  st.fmid = null;
  st.fAutoUntil = performance.now() + (sm ? 700 : 300);   // not a hand scroll (fFollow)
  g.scrollTo({top: Math.max(0, top), behavior: sm ? "smooth" : "auto"});
}
// The rough bar's band: what's in view (Find's band for lines does the same).
function fScrub() {
  dJumpBtn();
  const G = fGeo(), g = el.dfscroll;
  if (!G || el.dfscroll.hidden) return;
  const a = fTAt(G, g.scrollTop + topRoom() / 2), b = fTAt(G, g.scrollTop + g.clientHeight);
  const mid = (a + b) / 2;
  if (st.unset && st.scrub == null && st.thumbS) { st.listT = mid; previewTile(st.thumbS, "No selection ·", Math.round(mid)); }
  if (st.both || !el.win) return;
  cancelAnimationFrame(st.bandRaf);
  st.bandRaf = 0;
  st.bandC = st.bandTo = mid;
  const [l, w] = stripBox(a, b, 20);
  el.win.hidden = false;
  el.win.style.visibility = "";
  el.win.style.left = `${l}px`;
  el.win.style.width = `${w}px`;
  setTail(el.dpanel, l + w / 2, el.dpanel.clientWidth || 1);
}
function fPaint() {
  if (!st.fbuilt) return;
  dJumpBtn();
  if (st.goMark) goDraw();
  const g = el.dframes, cols = fCols();
  if (+g.style.getPropertyValue("--fcols") !== cols || st.fcolsK !== cols) {
    g.style.setProperty("--fcols", cols);
    st.fcolsK = cols;
    [...g.children].forEach((li, k) => li.classList.toggle("rowstart", k % cols === 0));   // the row's time in the gutter
  }
  const sel = !st.unset, a = st.start, b = st.end;
  let first = -1, last = -1;
  [...g.children].forEach((li, k) => {
    const t = +li.dataset.t, on = sel && t + FR_STEP > a && t < b;
    if (on) { if (first < 0) first = k; last = k; }
    if (li.classList.contains("in") !== on) li.classList.toggle("in", on);
  });
  fBand(first, last);
  fGhost();
  // The action bubble for the tapped frame.
  const want = fv() && st.ftap != null && !st.unset && !el.dfscroll.hidden && !el.dpanel.hidden ? g.children[st.ftap] : null;
  if (!want) { if (st.fpop) { st.fpop = false; ActPop.hide(); } return; }
  const k = st.ftap, t = +want.dataset.t;
  st.fpop = true;
  ActPop.show(want.querySelector(".dfr"), [["start", "Start here"], ["end", "End here"]], {
    scroller: el.dfscroll,
    onAct: a => { st.fpop = false; fAct(t, a); },
    onDismiss: () => { st.fpop = false; if (st.ftap === k) { st.ftap = null; fPaint(); } },
  });
}
// One box per row from frame `first` to frame `last`, 4 px round the pictures.
function fSegs(first, last) {
  const lis = el.dframes.children, segs = [];
  let row = null;
  for (let k = first; k <= last; k++) {
    const li = lis[k], im = li.querySelector(".frs-img"), y = li.offsetTop;
    const x0 = li.offsetLeft, x1 = x0 + li.offsetWidth, h = im.offsetHeight;
    if (row && row.y === y) row.x1 = x1;
    else { row = {y, x0, x1, h}; segs.push(row); }
  }
  return segs;
}
const fBoxes = segs => segs.map(r => `<i style="left:${r.x0 - 4}px;top:${el.dframes.offsetTop + r.y - 4}px;width:${r.x1 - r.x0 + 8}px;height:${r.h + 8}px"></i>`).join("");
// A silence opened with its row's View frames: its frames outlined (grey,
// dashed) until a pick or the switch back to lines.
function fGhost() {
  const L = el.dfghost;
  if (!L) return;
  // Gone once the clip changes any way (a pick, a tab drag, Refine).
  if (st.fghost && (st.fghost.s !== st.start || st.fghost.e !== st.end || st.fghost.u !== st.unset)) st.fghost = null;
  const gh = st.fghost, lis = el.dframes.children;
  let first = -1, last = -1;
  if (gh) for (let k = 0; k < lis.length; k++) {
    const t = +lis[k].dataset.t;
    const mid = t + FR_STEP / 2;               // frames mostly in the silence (not one mostly dialogue)
    if (mid >= gh.a && mid <= gh.b) { if (first < 0) first = k; last = k; }
  }
  L.innerHTML = first < 0 ? "" : fBoxes(fSegs(first, last));
}
// The highlight: one outline per row from the first to the last frame in
// the clip on that row, 4 px round the pictures; the tabs on its two ends.
// An edge inside its tile covers half that tile, dashed there. The ends
// live in flow coordinates (row × row width + x in the row), so a change
// glides like the lines' box (Motion "glide"): an end crossing rows runs
// out one side of its row and grows in from the other side of the next, the
// tab riding it. A tab being dragged has its end under the finger
// (st.fdrag.flow), no glide; let go, it glides from there to where the edge
// landed.
const fMid = t => Math.abs(t / FR_STEP - Math.round(t / FR_STEP)) > 1e-6;
// That edge splits its tile (End at the file's end never does).
const fSplit = which => which === "end" ? fMid(st.end) && st.end < st.dur - 1e-3 : fMid(st.start);
function fBand(first, last) {
  const L = el.dfsel, tS = el.ftabS, tE = el.ftabE, G = fGeo();
  if (!L) return;
  st.fbF = first; st.fbL = last;
  if (first < 0 || st.unset || !G) { L.innerHTML = ""; tS.hidden = tE.hidden = true; st.fbv = null; st.fbTw = null; return; }
  let s = gridFl(G, first), e = gridFl(G, last) + G.cw[last % G.cols];     // whole tiles; a split one dashed from its middle out (fHalves)
  const d = st.fdrag;
  if (d && d.moved && d.flow != null) { if (d.which === "end") e = Math.max(s + 1, d.flow); else s = Math.min(e - 1, d.flow); }
  const to = {s, e}, key = `${G.cols}:${G.rowW}:${G.rowH}:${G.x0}:${G.top0}`;
  const cur = st.fbv;
  tS.hidden = tE.hidden = false;
  if (!cur || cur.key !== key || Motion.reduced() || (d && d.moved) || (st.drag && st.drag.stepMoved) || (Math.abs(cur.s - to.s) < .5 && Math.abs(cur.e - to.e) < .5)) {
    st.fbTw = null;
    st.fbv = {...to, key};
    fBandDraw(G, to);
    return;
  }
  if (st.fbTw && st.fbTw.to.s === to.s && st.fbTw.to.e === to.e) { fBandDraw(G, st.fbv); return; }   // already on its way there
  const from = {s: cur.s, e: cur.e}, t0 = performance.now(), job = st.fbTw = {to}, mine = st, D = Motion.ms("base");
  const step = now => {
    if (st !== mine || st.fbTw !== job) return;
    const q = Math.min(1, (now - t0) / (D || 1)), k = Motion.ease(q), G2 = fGeo();
    if (!G2) { st.fbTw = null; return; }
    st.fbv = {s: from.s + (to.s - from.s) * k, e: from.e + (to.e - from.e) * k, key};
    fBandDraw(G2, st.fbv);
    if (q < 1) requestAnimationFrame(step); else st.fbTw = null;
  };
  requestAnimationFrame(step);
}
// The band again with the same tiles (a finger moved within its tile).
function fBandLive() { if (st.fbF != null) fBand(st.fbF, st.fbL); }
// The dashed spans in flow coordinates: a split tile's outer half (Start's
// left, End's right), so the box still holds the whole tile but goes
// dashed from its middle out; both edges in one tile: all of it.
function fHalves(G) {
  const n = el.dframes.children.length;
  const d = st.fdrag && st.fdrag.moved ? st.fdrag.which : null;
  const kS = Math.min(n - 1, Math.floor(st.start / FR_STEP)), kE = Math.min(n - 1, Math.floor(st.end / FR_STEP));
  return bandHalves(G, kS, kE, d !== "start" && fSplit("start"), d !== "end" && fSplit("end"));
}
// Pieces of the band's rows: [x0, x1, row, dashed, joinsLeft, joinsRight]
// in the row's x, split where a half tile begins or ends.
const fPieces = (G, v) => bandPieces(G, v, fHalves(G));
function bandPieces(G, v, halves) {
  const W = G.rowW;
  if (!(W > 0) || !(v.e >= v.s)) return [];
  const rs = Math.floor(v.s / W + 1e-9), re = Math.max(rs, Math.ceil(v.e / W - 1e-9) - 1);
  if (!(re - rs < 10000)) return [];
  const out = [];
  for (let r = rs; r <= re; r++) {
    const a = Math.max(0, v.s - r * W), b = Math.min(W, v.e - r * W);
    if (b - a < .5 && r !== rs && r !== re) continue;
    const cuts = [a, Math.max(a, b)];
    for (const [h0, h1] of halves) for (const c of [h0 - r * W, h1 - r * W]) if (c > a + .5 && c < b - .5) cuts.push(c);
    cuts.sort((x, y) => x - y);
    const row = [];
    for (let i = 0; i + 1 < cuts.length; i++) {
      const x0 = cuts[i], x1 = cuts[i + 1], m = r * W + (x0 + x1) / 2;
      if (x1 - x0 < .5 && cuts.length > 2) continue;
      row.push({r, x0, x1, dash: halves.some(([h0, h1]) => m > h0 && m < h1)});
    }
    // Next to each other with the same look: one piece.
    const merged = [];
    for (const p of row) { const q = merged[merged.length - 1]; if (q && q.dash === p.dash) q.x1 = p.x1; else merged.push({...p}); }
    merged.forEach((p, i) => { p.nl = i > 0; p.nr = i < merged.length - 1; out.push(p); });
  }
  return out;
}
function fBandDraw(G, v) {
  const ps = fPieces(G, v);
  if (!ps.length) return;
  fTabText();
  bandDraw(G, ps, el.dfsel, el.ftabS, el.ftabE, el.dframes.offsetTop);
  el.ftabS.setAttribute("aria-valuetext", shortTime(Math.floor(st.start)));
  el.ftabE.setAttribute("aria-valuetext", shortTime(Math.floor(st.end)));
}
// The pieces drawn in `layer`, 4 px round the tiles, and the tabs on the
// band's two ends (their words set first: End's width places it). oy: the
// grid's top in the layer.
function bandDraw(G, ps, layer, tS, tE, oy) {
  const P = 4;
  const box = p => {
    const l = G.x0 + p.x0 - (p.nl ? 0 : P), r = G.x0 + p.x1 + (p.nr ? 0 : P), y = oy + G.top0 + p.r * G.rowH - P;
    const cls = [p.dash && "dash", p.nl && "nl", p.nr && "nr"].filter(Boolean).join(" ");
    return `<i${cls ? ` class="${cls}"` : ""} style="left:${l}px;top:${y}px;width:${Math.max(0, r - l)}px;height:${G.h + 2 * P}px"></i>`;
  };
  layer.innerHTML = ps.map(box).join("");
  const a = ps[0], b = ps[ps.length - 1], ya = oy + G.top0 + a.r * G.rowH, yb = oy + G.top0 + b.r * G.rowH;
  tS.style.transform = `translate(${G.x0 + a.x0 + 4}px, ${ya - P - tS.offsetHeight / 2}px)`;
  tE.style.transform = `translate(${G.x0 + b.x1 - 4 - tE.offsetWidth}px, ${yb + G.h + P - tE.offsetHeight / 2}px)`;
}
// The tabs' words: the edge's time while it's dragged, `End · Cut` while a
// release snap holds that edge inside its tile (it says why the tile is
// split), else Start / End.
function fTabText() {
  const nt = st.fnotes || {};
  for (const [tab, which, name] of [[el.ftabS, "start", "Start"], [el.ftabE, "end", "End"]]) {
    const v = which === "end" ? st.end : st.start, n = nt[which];
    if (n && (Math.abs(n.t - v) > 1e-6 || !fSplit(which))) delete nt[which];   // the edge moved: the note goes
    const txt = st.fdrag && st.fdrag.which === which && st.fdrag.moved ? shortTime(Math.round(v)) : nt[which] ? nt[which].text : name;
    if (tab.textContent !== txt) tab.textContent = txt;
  }
}
// The tabs' words changed with nothing else: drawn again where they are
// (an End tab is right-aligned, so its width moves it).
function fTabRedraw() { const G = fGeo(); if (G && st.fbv) fBandDraw(G, st.fbv); else fTabText(); }
function fNote(which, kind) {
  const v = which === "end" ? st.end : st.start;
  if (!fSplit(which)) return;                  // on a tile's edge: nothing split, nothing to say
  (st.fnotes || (st.fnotes = {}))[which] = {t: v, text: `${which === "end" ? "End" : "Start"} · ${kind}`};
  fPaint();
}
// Dragging a tab (like the lines' marquee): the tile under the finger is
// the edge tile, Start taking its start, End its end; they keep a tile
// apart and within the length limits. Across, it's the tile under the
// finger itself (a gap counts for its nearer side);
// down, the finger is measured from where it grabbed as if it held the
// edge tile's row (the tab sits in the gap, half on the next row: a nudge
// mustn't jump a row). Across, the finger counts from where it grabbed
// too (it held the tile's edge). The band's end stays under the finger,
// within the edge tile (as the lines' box does); the grid scrolls near its
// top or bottom; the pane shows the edge. Let go: the edge goes to the
// nearest cut or line edge within 2 s (releaseSnap) and the band glides
// there; a snap inside a tile covers half of it and the tab says why
// (`End · Cut`) for as long as it stays there.
function fWireTab(tab) {
  const which = tab.dataset.which;
  const kAt = (cx, cy) => {
    const G = fGeo(), g = el.dfscroll, r = g.getBoundingClientRect();
    if (!G) return null;
    return gridKAt(G, cx - r.left - el.dframes.offsetLeft, cy - r.top + g.scrollTop - el.dframes.offsetTop, el.dframes.children.length);
  };
  // The finger in flow coordinates (fBand), held to the edge tile.
  const live = d => {
    const G = fGeo(), g = el.dfscroll, r = g.getBoundingClientRect();
    if (!G || !d.moved) return;
    const row = gridRow(G, d.cy + d.oy - r.top + g.scrollTop - el.dframes.offsetTop);
    const x = d.cx + d.ox - r.left - el.dframes.offsetLeft - G.x0;
    const n = el.dframes.children.length, k = which === "end" ? Math.ceil(st.end / FR_STEP - 1e-6) - 1 : Math.floor(st.start / FR_STEP + 1e-6);
    const kk = Math.max(0, Math.min(n - 1, k)), t0 = gridFl(G, kk);
    d.flow = Math.max(t0, Math.min(t0 + G.cw[kk % G.cols], row * G.rowW + Math.max(0, Math.min(G.rowW, x))));
    fBandLive();
  };
  const place = d => {
    const k = kAt(d.cx + d.ox, d.cy + d.oy);
    if (k == null || k === d.k) return;
    d.k = k;
    const t = +el.dframes.children[k].dataset.t, {max} = lims();
    let a = st.start, b = st.end;
    // The max: a hard stop that flashes red on reaching it, as the lines' and Refine's drags do (dragStop).
    if (which === "start") { a = Math.max(0, Math.min(t, b - FR_STEP)); if (max) a = Math.max(0, dragStop("start", a)); }
    else { b = Math.max(Math.min(st.dur, t + FR_STEP), a + Math.min(FR_STEP, st.dur - a)); if (max) b = dragStop("end", b); }
    if (a === st.start && b === st.end) return;
    st.start = a; st.end = b;
    drafts.add(st.key);
    update();
  };
  // Scrolling at the grid's edges must not take off too soon or too fast,
  // least of all on the short grid under the pane. The zone is the grid's own
  // top and bottom 28 px (at most a sixth of it); the speed starts slow and
  // builds the longer the finger stays there, like dragging a text-selection
  // handle; leaving the zone starts it over.
  const loop = d => {
    if (st.fdrag !== d) return;
    const g = el.dfscroll, r = g.getBoundingClientRect(), edge = Math.min(28, r.height / 6);
    // Only once the finger has moved off where it grabbed (a tab resting by the edge doesn't scroll).
    if (!d.moved) { d.raf = requestAnimationFrame(() => loop(d)); return; }
    let dir = d.cy < r.top + edge ? -1 : d.cy > r.bottom - edge ? 1 : 0;
    // Pinned at the max length: no scrolling further that way, as the lines'
    // drag (otherwise the edge is held and the grid keeps scrolling away from
    // it). Back the other way still scrolls.
    if (st.limHit === which && dir === (which === "end" ? 1 : -1)) dir = 0;
    if (!dir) d.inEdge = 0;
    else {
      const now = performance.now();
      if (!d.inEdge || d.edgeDir !== dir) { d.inEdge = now; d.edgeDir = dir; }
      const held = now - d.inEdge;                      // ms in the zone
      const deep = Math.min(1, (dir < 0 ? r.top + edge - d.cy : d.cy - (r.bottom - edge)) / edge);
      // 0 for the first 150 ms (a tab passing through), then from about 1 px a frame up to 10 over ~1.2 s, more the deeper in.
      const v = held < 150 ? 0 : Math.min(10, 1 + (held - 150) / 120) * (.5 + deep / 2);
      if (v) { g.scrollTop += dir * v; place(d); live(d); }
    }
    d.raf = requestAnimationFrame(() => loop(d));
  };
  tab.addEventListener("pointerdown", e => {
    if (e.button || st.unset) return;
    e.preventDefault();
    e.stopPropagation();
    try { tab.setPointerCapture(e.pointerId); } catch {}
    if (st.fpop) { st.fpop = false; st.ftap = null; ActPop.hide(); }
    // Down, the finger counts from the edge tile's row (see above).
    const lis = el.dframes.children, k0 = Math.max(0, Math.min(lis.length - 1,
      which === "start" ? Math.floor(st.start / FR_STEP + 1e-6) : Math.ceil(st.end / FR_STEP - 1e-6) - 1));
    const fr = lis[k0].querySelector(".frs-img").getBoundingClientRect();
    const note = st.fnotes && st.fnotes[which];
    if (note) delete st.fnotes[which];
    // The tile's edge where the finger grabbed: the drag counts from there.
    Step.hide();
    const d = st.fdrag = {which, cx: e.clientX, cy: e.clientY, x0: e.clientX, y0: e.clientY, moved: false, k: k0, was: [st.start, st.end], t0: performance.now(),
                          oy: fr.top + fr.height / 2 - e.clientY, flow: null, note,
                          ox: (which === "end" ? fr.right - .5 : fr.left + .5) - e.clientX};
    st.lastTouch = which;
    tab.classList.add("active");
    el.dfsel.classList.add("drag");
    applyPicked();
    updateTiles();
    dJumpBtn();                                 // the jump pills hide for the drag
    d.raf = requestAnimationFrame(() => loop(d));
  });
  tab.addEventListener("pointermove", e => {
    const d = st.fdrag;
    if (!d || d.which !== which) return;
    if (!d.moved && Math.hypot(e.clientX - d.x0, e.clientY - d.y0) > 10) { d.moved = true; fTabRedraw(); }
    d.cx = e.clientX; d.cy = e.clientY;
    if (d.moved) { place(d); live(d); }
  });
  const end = e => {
    const d = st.fdrag;
    if (!d || d.which !== which) return;
    cancelAnimationFrame(d.raf);
    st.fdrag = null;
    tab.classList.remove("active");
    el.dfsel.classList.remove("drag");
    remember();
    if (d.moved && d.k != null && magnetOn()) releaseSnap(which, kind => fNote(which, kind));   // the magnet off: no snap on release either
    st.limHit = null;                   // the next drag flashes again on reaching the max
    limHold(null);                      // red at the max fades back
    // Let go where it was: still split for the same reason, the note comes back.
    if (d.note && !(st.fnotes && st.fnotes[which]) && Math.abs(d.note.t - (which === "end" ? st.end : st.start)) < 1e-6)
      (st.fnotes || (st.fnotes = {}))[which] = d.note;
    // Refine's window re-fits on release, as a lines drag's does (dChanged);
    // on wide, the bar would otherwise stay pinned.
    if (st.both) reframe();
    else { rezoom(); update(); }
    fTabRedraw();
    if (which === "end" && e && e.type === "pointerup" && endToRefine()) return;   // not an interrupted touch
    if (!d.moved && stepTap(d)) Step.show(which, tab);     // a quick tap: the step arrows
  };
  tab.addEventListener("pointerup", end);
  tab.addEventListener("pointercancel", end);
  tab.addEventListener("lostpointercapture", end);   // a lift never seen: the drag still ends (and its red at the max)
  // ←/→ (↑/↓) a frame.
  tab.addEventListener("keydown", e => {
    const k = {ArrowLeft: -1, ArrowUp: -1, ArrowRight: 1, ArrowDown: 1}[e.key];
    if (!k || st.unset) return;
    e.preventDefault();
    const was = [st.start, st.end];
    if (which === "start") st.start = Math.max(0, Math.min(st.end - FR_STEP, st.start + k * FR_STEP));
    else st.end = Math.min(st.dur, Math.max(st.start + FR_STEP, st.end + k * FR_STEP));
    [st.start, st.end] = tapLimit(which, st.start, st.end, null, was);
    st.lastTouch = which;
    dChanged();
  });
}

// Preview on the frames: the tile at the playhead gets a white border
// inside its picture (CSS li.playing), nothing over it; no sweep or
// playhead. Pause holds it; at End it's the End tile. The grid keeps it in
// view unless the grid was scrolled by hand in the last 3 s. t null:
// stopped.
function fFollow(t) {
  if (!st || !st.fbuilt || !el.dframes) return;
  st.fplayT = t;
  const g = el.dframes, n = g.children.length;
  // At End exactly: the tile End closes, not the next one.
  const k = t == null || !fv() ? null : Math.max(0, Math.min(n - 1, Math.floor(Math.max(0, Math.min(t, st.end - 1e-3)) / FR_STEP)));
  if (k === st.fplayK) return;
  const old = st.fplayK != null && g.children[st.fplayK];
  if (old) old.classList.remove("playing");
  st.fplayK = k;
  if (k == null) return;
  const li = g.children[k];
  li.classList.add("playing");
  // In view, unless the grid was scrolled by hand just now.
  const sc = el.dfscroll, now = performance.now();
  if (!(st.fUserAt && now - st.fUserAt < 3000)) {
    const top = li.offsetTop + el.dframes.offsetTop, bot = top + li.offsetHeight;
    if (top < sc.scrollTop + topRoom() || bot > sc.scrollTop + sc.clientHeight) {
      st.fAutoUntil = now + 700;
      st.fmid = null;
      sc.scrollTo({top: Math.max(0, top - sc.clientHeight / 3), behavior: Motion.reduced() ? "auto" : "smooth"});
    }
  }
}

// Lines or frames in Find's card.
function fSet(view, at) {
  if (!el.dfscroll) return;
  if (view === "frames" && (st.thumbsOff || st.d.part_id == null)) return;
  if (view === "lines" && !dlgTrack()) return;
  // The time in view before the switch: the other view opens on it, not on
  // the clip or the top.
  const was = st.fview, wasShown = dlgMode() && (was === "frames" ? !el.dfscroll.hidden : !el.dscroll.hidden);
  let tv = null;
  if (at == null && wasShown && was !== view) {
    if (was === "frames" && st.fbuilt) { const G = fGeo(), g = el.dfscroll; if (G) tv = fTAt(G, g.scrollTop + (topRoom() + g.clientHeight) / 2); }
    else if (was !== "frames" && dlgData()) { const sc = el.dscroll; tv = tAt(sc.scrollTop + (topRoom() + sc.clientHeight) / 2 - el.dwrap.offsetTop, dGeo()); }
  }
  st.fview = view;
  st.fmid = null;
  if (view !== "frames") st.fghost = null;
  st.ftap = null;
  st.dtapped = null;
  if (st.fpop || st.dpop) { st.fpop = st.dpop = false; ActPop.hide(); }
  const fr = view === "frames";
  el.dscroll.hidden = fr;
  el.dfscroll.hidden = !fr;
  el.dpanel.classList.toggle("fview", fr);
  if (fr && el.dinfoPop && !el.dinfoPop.hidden) { el.dinfoPop.hidden = true; el.dinfoBtn.setAttribute("aria-expanded", "false"); }   // its ⓘ goes with the lines
  framesSync();                                   // the switcher shows the other view
  fitDlist();
  if (fr) {
    fBuild();
    fPaint();
    const t = at != null ? at : tv != null ? tv : !st.unset ? st.start : st.listT != null ? st.listT : st.marker ? st.marker.t : 0;
    fScrollTo(t, at != null ? .12 : tv != null || st.unset ? .5 : 1 / 3);
    fScrub();
    fPump();
  } else if (dlgData()) {
    // The lines were laid out while hidden (no sizes): measured and drawn
    // again now, box and tabs included (or they sit in the corner).
    st.dgeo = null; st.dspan = null; st.vis = null; st.visTw = null;
    dRender();
    if (tv != null) dJumpTo(tv);
    else if (!st.unset) dCenterSel();
    else if (st.listT != null) dJumpTo(st.listT);
    dScrub(true);
  }
  dJumpBtn();
}
function fAct(t, a) {
  st.fghost = null;                    // a pick: the silence's outline has done its job
  const was = [st.start, st.end], len = defLen();
  if (a === "start") { st.start = t; if (st.end <= t + .1) st.end = Math.min(st.dur, t + len); }
  else { st.end = Math.min(st.dur, t + FR_STEP); if (st.start >= st.end - .1) st.start = Math.max(0, st.end - len); }
  [st.start, st.end] = tapLimit(a, st.start, st.end, null, was);
  st.ftap = null;
  st.lastTouch = a;
  dChanged();
  if (a === "end") endToRefine();
}
// ▶ Play clip: Find full screen hides the pane, so a pill at the top of
// Find's card leaves full screen and plays the clip in the same tap. Shown
// whenever full screen has a clip (opened into it or entered with the
// button). On the corner buttons' row, or under the search field while a
// query is on and the field spans that row (.playlow). Colours inverted from
// the page.
function playSync() {
  const b = el && el.dplayBtn;
  if (!b || !b.isConnected) return;
  const show = FindFull.isOn() && !!st && !!st.d && !st.unset && !st.d.unclippable;
  if (b.hidden === show) b.hidden = !show;
  playLow(show && el.dpanel.classList.contains("dsopen"));
}
// The pill's row under the search field comes or goes. The list and the grid
// make room for it above their first row, and what's in view stays where it
// is; at the very top the first row moves clear of the pill instead.
function playLow(low) {
  const c = el.dpanel.classList;
  if (c.contains("playlow") === low) return;
  const sc = fv() ? el.dfscroll : el.dscroll, at = sc.scrollTop, room = topRoom();
  c.toggle("playlow", low);
  st.fAutoUntil = performance.now() + 300;     // not a hand scroll (fFollow)
  sc.scrollTop = at ? Math.max(0, at + topRoom() - room) : 0;
  if (c.contains("imgside")) { st.dlistH = 0; fitDlist(); }   // the strip and the list under it move
  if (fv()) fPaint();
}
function playClip() {
  if (!st || st.unset) return;
  FindFull.exit(false, true);          // crossfades; the preview starts in this tap all the same
  apPlay(0);
}

// Placing End in the opening flow: a release of End's tab (a tap or a drag)
// or End here, on the screen opened into full screen, leaves it for Refine,
// End armed, nothing playing. The screen comes back on Find; once it has
// settled, the switch slides to Refine (setMode's own move), so people see
// where Find went. Full screen entered with the button stays put. True when
// it left.
function endToRefine() {
  if (!FindFull.isOpened() || !st || !st.d || st.unset) return false;
  const mine = st;
  st.lastTouch = "end";
  Step.hide();
  const landed = FindFull.exit(false, true);
  const go = () => {
    // Not if anything happened meanwhile: another screen, a drag, full screen again, wide.
    if (st !== mine || !st.d || !el.detail || !el.detail.isConnected || !dlgMode() || FindFull.isOn() || st.both
        || st.drag || st.ddrag || st.fdrag) return;
    // A release snap still waiting for its cuts (Find's frames) was made for
    // this End: it carries over to Refine rather than being dropped.
    if (st.relPend && st.relPend.mode === "dialogue") st.relPend.mode = "timeline";
    setMode("timeline");
  };
  // Once the screen has landed: after its crossfade, or the `base` time where there is none.
  if (Motion.reduced()) go();
  else if (typeof document.startViewTransition === "function") landed.then(go);
  else setTimeout(go, Motion.ms("base"));
  return true;
}

// ----- Find full screen (phones) -----
// The corner button puts Find's card (lines or frames) over the whole
// screen: the rough bar on top, the Export bar pinned below; the header,
// pane and length row hide. Its own Back step: Back, or the button again,
// goes back. A Back landing on its own entry (a sheet opened from it
// closing) isn't for it. Leaving the screen or Find ends it.
// Opened into (nothing to start from): no Back step of its own, so Back
// leaves the screen, and the top row (‹ Back, Reset) stays.
const FindFull = (() => {
  let on = false, opened = false, pushed = false, skipPop = false, seq = 0, myId = 0, mine = null;
  function sync() {
    document.documentElement.classList.toggle("findfull", on);
    // The opening screen (opened into, nothing picked yet): no Full screen
    // button and the big search field. After the first pick it stays big and
    // acts as full screen entered with the button, minus its own Back step.
    document.documentElement.classList.toggle("findopen", on && opened && !!st && !!st.unset);
    if (st && st.d && el.dsearchRow) dSearchRow();   // the opening screen's big search field
    playSync();
    const b = el && el.dfullBtn;
    if (b && b.isConnected && b.getAttribute("aria-pressed") !== String(on)) {
      b.innerHTML = FULL_SVG(on);
      b.setAttribute("aria-pressed", String(on));
      b.setAttribute("aria-label", on ? "Exit full screen" : "Full screen");
    }
  }
  // A deliberate way in or out (▶ Play clip, placing End, the Full screen
  // button) crossfades the two layouts (a cut from a screenful of lines to
  // the small editor, already playing, reads as a jump): the browser's own
  // view transition, the `base` time (app.css). The state changes at once,
  // so whatever the tap starts (the preview's sound) starts in the tap; only
  // the redraw waits a frame for the old screen's picture. No transition (an
  // older browser, reduced motion): the redraw is immediate. Resolves when
  // the new layout has landed.
  function swap(fade, draw) {
    if (fade && !Motion.reduced() && typeof document.startViewTransition === "function") {
      try {
        const vt = document.startViewTransition(draw);
        return vt.finished.catch(() => {});
      } catch { /* drawn below */ }
    }
    draw();
    return Promise.resolve();
  }
  function enter(onOpen = false, fade = false) {
    if (on || !st || !st.d || !dlgMode() || st.both || WIDE.matches) return;
    const me = mine = st;
    on = true;
    opened = onOpen;
    st.glyphQuiet = performance.now() + 1000;    // no play glyph flashing as the pane leaves (vpPlaySync)
    if (st.ap && st.ap.playing) { st.ap.quiet = true; st.ap.audio.pause(); }   // the pane is hidden
    pushed = false;
    if (!onOpen) try { myId = ++seq; Nav.pushSame({ffull: myId}); pushed = true; } catch { pushed = false; }
    swap(fade, () => {
      sync();
      if (!on || st !== me) return;
      pageTo({top: 0});
      relayout();
    });
  }
  function exit(fromPop = false, fade = false) {
    if (!on) return Promise.resolve();
    on = false;
    opened = false;
    // The bubble's item moves (the pane comes back): it closes.
    if (st && (st.dpop || st.fpop)) { st.dpop = st.fpop = false; st.dtapped = st.ftap = null; ActPop.hide(); }
    if (st) st.glyphQuiet = performance.now() + 1000;   // ...nor as it comes back
    if (pushed && !fromPop) { pushed = false; skipPop = true; history.back(); }
    pushed = false;
    const was = mine;
    mine = null;
    playSync();                         // the pill goes before the crossfade's picture is taken (it would read as a play glyph over the pane)
    return swap(fade, () => {
      sync();
      if (!on && st === was) relayout();
    });
  }
  // The list's height is worked out from where it sits.
  function relayout() {
    if (!st || !st.d) return;
    const fit = () => { st.dlistH = 0; fitDlist(); fitFill(); };
    fit();
    if (fv()) { fPaint(); fScrub(); } else if (dlgData()) { if (!st.unset) dCenterSel(); else dScrub(true); }
    // The header and pane leave (or come back) over a transition, so the
    // list's top measured now is where it was, not where it ends up (which
    // leaves empty room under the list). Fit again as they settle.
    const me = st, again = () => { if (st === me && st.d) { fit(); if (fv()) fPaint(); } };
    for (const t of [120, 300, 520]) setTimeout(again, t);
  }
  window.addEventListener("popstate", () => {
    if (skipPop) { skipPop = false; return; }
    if (on && (history.state || {}).ffull === myId) return;
    if (on && !pushed) return;           // opened into: a sheet's Back; leaving is the hashchange below
    if (on) exit(true);
  });
  // Leaving the screen: its step stays behind with it.
  window.addEventListener("hashchange", () => { if (on) { pushed = false; exit(true); } });
  return {enter, exit, toggle: () => (on ? exit(false, true) : enter(false, true)), isOn: () => on, isOpened: () => on && opened, sync};
})();

function bindFindFrames() {
  if (!el.dframes) return;
  fWireTab(el.ftabS);
  fWireTab(el.ftabE);
  if (el.dfullBtn) el.dfullBtn.addEventListener("click", () => FindFull.toggle());
  if (el.dplayBtn) el.dplayBtn.addEventListener("click", playClip);
  el.dstep.addEventListener("click", e => { const b = e.target.closest("button"); if (b) fStep(+b.dataset.step); });
  // A rotation or resize changes the columns: repaint before times are read off the grid.
  onScreen(window, "resize", () => { if (fv()) { fPaint(); fScrub(); } });
  FindFull.sync();
  el.dfscroll.addEventListener("scroll", () => {
    if (!fv()) return;
    if (!(st.fAutoUntil && performance.now() < st.fAutoUntil)) { st.fUserAt = performance.now(); st.fmid = null; }   // by hand, not the preview following
    fScrub();
    if (!st.fraf) st.fraf = requestAnimationFrame(() => { st.fraf = 0; fPump(); });
  }, {passive: true});
  el.dframes.addEventListener("click", e => {
    const li = e.target.closest("li[data-k]");
    if (!li) return;
    const t = +li.dataset.t;
    if (st.unset) {
      // The first tap: this frame's stretch.
      const end = Math.min(st.dur, t + FR_STEP), start = Math.max(0, Math.min(t, end - FR_STEP));
      firstPick(start, end);
      return;
    }
    st.ftap = st.ftap === +li.dataset.k ? null : +li.dataset.k;
    fPaint();
  });
}

export {
  bandDraw, playSync, bandHalves, bandPieces, bindFindFrames, endToRefine, fClipY, fFollow, FindFull, fPaint, fScrollSmooth, fScrollTo, fScrub,
  fSet, fv, gridFl, gridGeo, gridKAt, gridRow, topRoom
};
