// Media Clips: Helpers shared by several screens: motion, dialogue cuts, spoilers, limits, icons.

import {MotionTokens} from "./devpanel.js";   // load order
import {esc} from "./core.js";
import {Me} from "./account.js";
import {api, Settings} from "./util.js";

// ---------- motion ----------
// One curve for everything (as the Clip screen's tiles). give/take hand an
// element's position from one screen to the next; fly() moves a plain box
// through a list of rects (viewport coordinates), so a button can become a
// bar and a bar a button. Reduced motion: nothing is given, so nothing flies.
const Motion = (() => {
  const reduced = () => typeof Element.prototype.animate !== "function"
    || matchMedia("(prefers-reduced-motion: reduce)").matches;
  let pending = null;
  const give = (kind, data) => { pending = reduced() ? null : {kind, data, t: performance.now()}; };
  function take(kind) {
    const p = pending;
    if (!p || p.kind !== kind) return null;
    pending = null;
    return performance.now() - p.t < 5000 ? p.data : null;
  }
  const rect = n => { const r = n.getBoundingClientRect(); return {x: r.left, y: r.top, w: r.width, h: r.height}; };
  const css = name => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  // frames: [{o, x, y, w, h, bg, r, at}] (o = offset 0..1). at(), if given,
  // returns fields re-read on every frame, so a target that moves while the
  // box is in the air (an image loading above it) is still landed on.
  // Each leg eases in and out. Resolves when it lands.
  const rgb = c => { const v = (String(c).match(/[\d.]+/g) || [0, 0, 0]).map(Number); return [v[0], v[1], v[2], v[3] ?? 1]; };
  // keep: leave the box on screen when it lands (resolves with it), for a
  // hand-over that waits on something else (the Done screen's first bar).
  function fly(frames, duration, {keep = false} = {}) {
    const g = document.createElement("div");
    g.className = "ghost";
    document.body.appendChild(g);
    const val = f => (f.at ? {...f, ...f.at()} : f);
    return new Promise(done => {
      const t0 = performance.now();
      const step = now => {
        const p = Math.min(1, (now - t0) / (duration || 1));
        let i = frames.findIndex((f, j) => j > 0 && p <= f.o);
        if (i < 1) i = frames.length - 1;
        const a = val(frames[i - 1]), b = val(frames[i]);
        let k = (p - a.o) / Math.max(1e-6, b.o - a.o);
        k = k < .5 ? 2 * k * k : 1 - (-2 * k + 2) ** 2 / 2;
        const L = (u, v) => u + (v - u) * k, ca = rgb(a.bg), cb = rgb(b.bg);
        Object.assign(g.style, {
          left: `${L(a.x, b.x)}px`, top: `${L(a.y, b.y)}px`, width: `${L(a.w, b.w)}px`, height: `${L(a.h, b.h)}px`,
          borderRadius: `${L(a.r ?? 4, b.r ?? 4)}px`,
          backgroundColor: `rgba(${L(ca[0], cb[0])}, ${L(ca[1], cb[1])}, ${L(ca[2], cb[2])}, ${L(ca[3], cb[3])})`,
        });
        if (p < 1) requestAnimationFrame(step);
        else if (keep) done(g);
        else { g.remove(); done(); }
      };
      requestAnimationFrame(step);
    });
  }
  // A CSS cubic-bezier as a JS function, so JS-driven moves can share the
  // CSS curve exactly (EASE, used by the tiles and the strip).
  const bezier = (x1, y1, x2, y2) => t => {
    const cx = 3 * x1, bx = 3 * (x2 - x1) - cx, ax = 1 - cx - bx;
    const cy = 3 * y1, by = 3 * (y2 - y1) - cy, ay = 1 - cy - by;
    const X = u => ((ax * u + bx) * u + cx) * u, dX = u => (3 * ax * u + 2 * bx) * u + cx;
    let u = t;
    for (let i = 0; i < 8; i++) { const d = dX(u); if (Math.abs(d) < 1e-6) break; u = Math.min(1, Math.max(0, u - (X(u) - t) / d)); }
    return ((ay * u + by) * u + cy) * u;
  };
  // Timings and curves come from the motion tokens (MotionTokens, below the
  // styles' --m-* and --e-* values): read when each animation starts, so the
  // tuning panel's changes apply at once.
  let easeFor = null, easeFn = null;
  const ease = q => {
    const c = MotionTokens.curve("out");
    if (c !== easeFor) { easeFor = c; easeFn = bezier(...MotionTokens.bezierOf(c)); }
    return easeFn(q);
  };

  // Any CSS colour as rgb(), for fly()'s colour blending.
  const toRgb = v => { const p = document.createElement("i"); p.style.color = v; document.body.appendChild(p);
                       const c = getComputedStyle(p).color; p.remove(); return c; };
  const fadeIn = (nodes, delay = 0) => nodes.forEach(n => n && !n.hidden &&
    n.animate([{opacity: 0}, {opacity: 1}], {duration: MotionTokens.ms("base"), delay,
                                             easing: MotionTokens.curve("out"), fill: "backwards"}));
  return {get EASE() { return MotionTokens.curve("out"); }, ease, get SWAP_MS() { return MotionTokens.ms("move"); },
          ms: MotionTokens.ms, hold: MotionTokens.hold, wait: MotionTokens.wait, reduced, give, take, rect, css, toRgb, fly, fadeIn};
})();

// Dialogue mode's cut round a line (Start here / End here, and a clip set
// from a search line): 0.5 s of padding, capped at half the silence to the
// neighbouring dialogue (P: where the dialogue before ends; N: where the
// next starts), in tenths, and at the boundary when lines touch. pad: a
// GIF's is 0 (no sound to cut short; find.padS).
const DLG_PAD = .5;
const dlgPad = () => DLG_PAD;
function cutStartAt(s, P, pad = dlgPad()) {
  const gap = Math.max(0, s - P), want = Math.max(P, s - Math.min(pad, gap / 2));
  return Math.max(0, gap < .2 ? Math.round(want * 10) / 10 : Math.floor(want * 10 + 1e-6) / 10);
}
function cutEndAt(e, N, dur, pad = dlgPad()) {
  const gap = Math.max(0, N - e), want = Math.min(N, e + Math.min(pad, gap / 2));
  return Math.min(Math.floor(dur * 10) / 10, gap < .2 ? Math.round(want * 10) / 10 : Math.ceil(want * 10 - 1e-6) / 10);
}
// Where a clip set from a search line starts: the cut above when the result
// says where the dialogue before ends (pe), else the plain padding.
const lineStart = (s, pe, pad = dlgPad()) => (pe != null ? cutStartAt(s, pe, pad) : Math.max(0, s - pad));
// The preview thumbnail the Clip screen's pane opens on for that clip (the
// pane asks for whole even seconds), so a search result shows that same
// picture and carries it over (otherwise it opens a second off and flashes
// to the next frame when the lines come in and the start moves).
const paneThumbT = (s, pe) => Math.round(lineStart(s, pe) / 2) * 2;

// The Settings gear icon (History's header, and Settings' way back).
const GEAR_SVG = `<svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true">
            <path fill="currentColor" d="M19.4 13a7.6 7.6 0 0 0 0-2l2.1-1.6-2-3.4-2.5 1a7.4 7.4 0 0 0-1.7-1L15 3.3h-4L10.6 6a7.4 7.4 0 0 0-1.7 1l-2.5-1-2 3.4L6.6 11a7.6 7.6 0 0 0 0 2l-2.1 1.6 2 3.4 2.5-1a7.4 7.4 0 0 0 1.7 1l.4 2.7h4l.4-2.7a7.4 7.4 0 0 0 1.7-1l2.5 1 2-3.4zM13 15.5a3.5 3.5 0 1 1 0-7 3.5 3.5 0 0 1 0 7z" transform="translate(-1 0)"/></svg>`;

// Animated "…" for anything that takes a moment.
const DOTS = `<span class="dots" aria-hidden="true"><i></i><i></i><i></i></span>`;

// Hide spoilers (Settings, on by default): one switch hiding dialogue,
// thumbnails and titles together, plus Advanced for how far counts as seen
// (spoilers.py rules). The server decides and sends hidden titles already
// masked and hidden thumbnails already blurred; the page only says what to
// hide and blurs the mask text. The S01E005 code stays readable.
const spoilerOn = () => Settings.get("spoilers") !== "off";
const hideParam = () => (spoilerOn() ? "dialogue,thumbs,titles" : "");
const countsParam = () => (["finished", "stop", "furthest"].includes(Settings.get("countsAsWatched")) ? Settings.get("countsAsWatched") : "stop");
// The owner's test limits (Dev panel → Test limits; only while the panel is
// on): the length cap and long-clip confirm another account would have, in
// seconds. The owner otherwise has neither. limitsOf: an account's limits
// with them applied; testLimits: what an export request carries for the
// server.
function ownerTest() {
  const t = Me.admin ? MotionTokens.testLimits() : null;
  return t && (t.max || t.conf) ? t : null;
}
function limitsOf(L) {
  const t = ownerTest();
  return t ? {...(L || {}), max_clip_seconds: t.max, confirm_above_seconds: t.conf} : (L || {});
}
function testLimits() {
  const t = ownerTest(), o = {};
  if (t && t.max) o.test_max_seconds = t.max;
  if (t && t.conf) o.test_confirm_seconds = t.conf;
  return o;
}
// Length of a new selection with no line or frame to size it: 10 s,
// never over the account's max clip length.
const CLIP_LEN = 10;
function clipLen(maxLen) {
  const v = CLIP_LEN;
  const cap = Number(maxLen) || Number(limitsOf(Me.user?.limits).max_clip_seconds) || 0;
  return cap ? Math.min(v, cap) : v;
}
function epLabel(label, blur) {
  const i = label.indexOf(" · ");
  if (!blur || i < 0) return esc(label);
  return `${esc(label.slice(0, i + 3))}<span class="spoil-t" title="Hidden: not watched yet">${esc(label.slice(i + 3))}</span>`;
}

// The spoiler eye (slashed), shared by search's eye and the Spoilers rows.
const EYE_SLASH = `<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path d="M3 3l18 18M10.6 6.1A9.9 9.9 0 0 1 12 6c5 0 8.5 4 9.5 6a12 12 0 0 1-3 3.6M6.4 7.6A12 12 0 0 0 2.5 12c1 2 4.5 6 9.5 6 1.5 0 2.9-.4 4.1-1M9.9 9.9a3 3 0 0 0 4.2 4.2" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>`;

// ---------- Index next ----------
// The owner's ⋯ row on a title: read this movie or show before the rest of
// the background reading, whatever /admin's scope (Off too), so a title or a
// few can be tried before a whole-library run. An episode queues its show.
// The /admin Worker card lists them under Up next.
// After a tap the label says Queued, not a place in line: the list moves
// on its own (a show whose files are all done leaves it at once), and
// /admin's Up next shows where it is.
const indexNext = rk => !Me.admin ? [] : [{label: "Index next", idx: String(rk), run: async () => {
  await api("/api/admin/index/next", {method: "POST", body: JSON.stringify({rating_key: String(rk)})});
  idxSeen.set(String(rk), {at: Date.now(), offered: true, queued: true});
  return "Queued";
}}];
// The no-dialogue bubbles (Find's ⓘ, Quick clip) offer Index next only when
// it would read something: the movie (or the episode's show) has files not
// done. Asked once per title for 30 s; until the answer comes the
// button is hidden. idxNextBtn(rk, attr) gives the button's HTML now, and
// every button with that attribute is updated when the answer comes.
const idxSeen = new Map(), IDX_TTL = 30000;
// What's known now about rk (asking the server when it isn't, or is old):
// {offered, queued}, offered null until the answer comes.
function idxNextState(rk) {
  const k = String(rk), c = idxSeen.get(k);
  if (!c || Date.now() - c.at > IDX_TTL) {
    if (!c || !c.asking) {
      idxSeen.set(k, {...(c || {}), asking: true, at: c ? c.at : 0});
      api(`/api/admin/index/next/check?rating_key=${encodeURIComponent(k)}`)
        .then(r => { idxSeen.set(k, {at: Date.now(), offered: !!r.offered, queued: !!r.queued}); idxNextSync(k); })
        .catch(() => idxSeen.delete(k));
    }
  }
  return {offered: c ? c.offered ?? null : null, queued: !!(c && c.queued)};
}
// Attributes for any Index next control (the bubbles' button, the ⋯
// sheets' row): hidden until it would read something (not offered on a
// show with nothing to read), then Queued and disabled once on the list.
function idxNextAttr(rk) {
  const c = idxNextState(rk);
  return ` data-idxrk="${esc(String(rk))}"${c.offered ? "" : " hidden"}${c.queued ? " disabled" : ""}`;
}
function idxNextBtn(rk, attr = "data-idxnext") {
  if (!Me.admin || rk == null) return "";
  const c = idxNextState(rk);
  if (c.offered === false) return "";
  return `<button class="linkbtn" type="button" ${attr}${idxNextAttr(rk)}>${c.queued ? "Queued" : "Index next"}</button>`;
}
function idxNextSync(k) {
  const c = idxSeen.get(k);
  document.querySelectorAll(`[data-idxrk="${CSS.escape(k)}"]`).forEach(b => {
    if (b.dataset.busy) return;            // tapped: its own answer is coming
    b.hidden = !c.offered;
    if (c.queued) { b.textContent = "Queued"; b.disabled = true; }
  });
}

// ---------- Length limits: one set of rules for the Clip screen and Quick
// clip, so a range can't grow past the account's max in either and be
// refused only at Export. lim = {max, conf}: the max clip length and the
// long-clip confirm length in seconds, 0 for none.

// An edge stopped at a length limit lands on a tenth inside it, so a clip
// whose other edge is off a tenth (a cut, a line edge) never comes out a
// hair over.
const endWithin = (s, len) => Math.floor((s + len) * 10 + 1e-6) / 10;
const startWithin = (e, len) => Math.ceil((e - len) * 10 - 1e-6) / 10;
// A dragged edge: a hard stop at the max. {v, hit}: the allowed value, and
// whether the max holds it (reaching it counts, not only passing it).
function holdEdge(which, v, start, end, max) {
  if (max && which === "end" && v >= start + max - 1e-6) return {v: endWithin(start, max), hit: true};
  if (max && which === "start" && v <= end - max + 1e-6) return {v: startWithin(end, max), hit: true};
  return {v, hit: false};
}
// Start here / End here: the tapped edge lands where tapped; if that would
// pass the next limit, the other end is pulled along to exactly that
// length. Under the long-clip length the next limit is that length (amber);
// at or past it (atFirst: the last tap stopped there), the max (red).
// fit(t, isEnd): optional, moves a pulled end inside the limit onto a
// clean cut. {start, end, tone}: tone "" when no limit stepped in.
function tapFit(which, start, end, lim, prevLen, atFirst = false, fit = null) {
  const {max, conf} = lim, len = end - start;
  const first = conf && (!max || conf < max) ? conf : max;
  if (!first || len <= first + 1e-6 && len <= (max || Infinity)) return {start, end, tone: ""};
  let cap, tone;
  if (!(atFirst || prevLen >= first - .05)) { cap = first; tone = first === max ? "red" : "amber"; }
  else if (max && len > max + 1e-6) { cap = max; tone = "red"; }
  else return {start, end, tone: ""};
  if (len <= cap + 1e-6) return {start, end, tone: ""};
  if (which === "start") { end = start + cap; if (fit) end = fit(end, true); }
  else { start = end - cap; if (fit) start = fit(start, false); }
  return {start, end, tone};
}
// The length readout's colour: neutral up to the long-clip length, then
// towards amber and red approaching the max; red at or over it. No max
// (the owner): amber past the long-clip length, never red. {tone, mix, over}.
function lenTone(len, lim) {
  const {max, conf} = lim;
  if (max && len >= max - 0.05) return {tone: "red", mix: 100, over: len > max + 0.05};
  if (conf && len > conf) {
    if (max > conf) { const mix = Math.round(100 * (len - conf) / (max - conf)); return {tone: mix > 50 ? "redish" : "amber", mix, over: false}; }
    return {tone: "amber", mix: 100, over: false};
  }
  return {tone: "", mix: 0, over: false};
}
// "3:00 (Max)" at the max; "1:15 (Max 1:00)" over it (why Export is off).
// fmt: the screen's own length format; text already escaped by the caller's fmt.
function lenHtml(len, lim, fmt) {
  const t = lenTone(len, lim);
  if (t.tone !== "red") return esc(fmt(len));
  return `${esc(fmt(len))} <small>(Max${t.over ? ` ${esc(fmt(lim.max))}` : ""})</small>`;
}

export {
  clipLen, cutEndAt, endWithin, holdEdge, lenHtml, lenTone, startWithin, tapFit, cutStartAt, DLG_PAD, DOTS, epLabel, EYE_SLASH, GEAR_SVG, hideParam, idxNextAttr, idxNextBtn, idxNextState, indexNext,
  limitsOf, lineStart, Motion, paneThumbT, countsParam, testLimits
};
