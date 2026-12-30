// Media Clips: Clip screen: attribution, resolution, GIF, captions and Export.

import {apStop, apSync, apT, paneFrame, renderAdvSum} from "./preview.js";   // load order
import {$app, adjusting, esc, setAdjusting, sheetSwipe} from "../core.js";
import {api, fmtLeft, itemParams, itemPath, langName, Settings, shortTime} from "../util.js";
import {DOTS, lenHtml, lenTone, limitsOf, Motion, testLimits} from "../shared.js";
import {followKeyboard, PageLock, slideSeg} from "../ui.js";
import {drafts, el, memo, saved, st} from "./clip.js";
import {autoFitBurn, burnTracks, estimate, IMAGE_SUBS, renderSubs, subsOn} from "./tracks.js";
import {defLen, endReframe, fillNow, lims, remember, rezoom, setRange, update} from "./range.js";
import {updateTiles} from "./refine.js";
import {
  dAvailChanged, dlgData, dlgOffers, dlgTrack, fmtLen, linesOf,
  endWithin, ocrRead, padSwap, r10, r3, startWithin, wantLang
} from "./find.js";
import {dNotes, linesChanged, tileLines} from "./lines.js";
import {Nav} from "../main.js";

// ----- Attribution (the label burned into the clip; attribution.py draws it) -----
// On/off per clip (the gear gives new clips' default). The rest is fixed,
// as attribution.fixed() draws it: top left; title, year (movies only),
// episode code, timestamp; shown AT_SHOW s then a 0.5 s fade, a clip under
// AT_WHOLE s keeps it throughout.
const AT_SHOW = 4, AT_WHOLE = 6;
const attribParts = () => (st.d.media_type === "episode" ? ["title", "code", "time"] : ["title", "year", "time"]);
// What Export sends: null when off. The server draws the fixed label
// whatever corner, parts and fade say; these are its values.
function attribOpts() {
  if (!st || !st.attrib || isGif()) return null;    // a GIF has a caption instead
  return {corner: "tl", parts: attribParts(), fade: AT_SHOW};
}
// The parts the server draws, as attribution.segments: [[text, trimmable]]
// for the first line (title and year) and for the rest.
function attribSegs() {
  const d = st.d, parts = attribParts(), head = [], tail = [], year = String(d.year || "");
  const [code, ...rest] = d.media_type === "episode" ? d.label.split(" · ") : [];
  if (parts.includes("title")) {
    head.push([parts.includes("year") && /^\d{4}$/.test(year) && !/\(\d{4}\)\s*$/.test(d.title) ? `${d.title} (${year})` : d.title, true]);
  } else if (parts.includes("year") && /^\d{4}$/.test(year)) head.push([year, false]);
  // "S2 E6": no padding (that's for sorting filenames), a space so the numbers read apart.
  if (parts.includes("code") && code) tail.push([code.replace(/^S0*(\d+)E0*(\d+)$/, "S$1 E$2"), false]);
  if (parts.includes("eptitle") && rest.join(" · ")) tail.push([rest.join(" · "), true]);
  if (parts.includes("time")) tail.push([shortTime(Math.floor(st.start)), false]);
  return {head, tail};
}
// The same line the server draws, before any shortening.
function attribText() {
  const {head, tail} = attribSegs();
  return [...head, ...tail].map(x => x[0]).filter(Boolean).join(" · ");
}

// The label over the tiles, laid out by attribution.py's rules (size and
// margin from the export's height, at most 70% of its width, one line or
// title / the rest, the episode title then the title shortened with "…"),
// so it covers what the export will cover. Not in the exact frames: those
// only depend on their own time. Gone from End as in the export: only a
// clip under AT_WHOLE s keeps it to the end.
const AT_CANVAS = document.createElement("canvas").getContext("2d");
function attribLayout() {
  const a = attribOpts();
  if (!a) return null;
  const {width: vw = 1920, height: vh = 1080} = st.d.size || {};
  const H = Math.min(st.res || vh, vh) || 1080, W = H * (vw / vh || 16 / 9);
  const fs = Math.max(14, Math.round(H * .032)), m = Math.max(6, Math.round(H * .03));
  AT_CANVAS.font = `bold ${fs}px "DejaVu Sans", Verdana, sans-serif`;
  const width = t => AT_CANVAS.measureText(t).width, maxPx = Math.floor(W * .7) - 2 * Math.round(fs * .55);
  const join = segs => segs.map(x => x[0]).filter(Boolean).join(" · ");
  const fit = segs => {
    segs = segs.map(x => [...x]);
    for (let i = segs.length - 1; i >= 0; i--) {
      if (!segs[i][1]) continue;
      const full = segs[i][0];
      let n = full.length;
      while (width(join(segs)) > maxPx && n > 6) { n--; segs[i][0] = full.slice(0, n).replace(/[ ,.:;\-–]+$/, "") + "…"; }
    }
    return join(segs);
  };
  const {head, tail} = attribSegs(), one = join([...head, ...tail]);
  const lines = width(one) <= maxPx || !head.length || !tail.length ? [fit([...head, ...tail])] : [fit(head), fit(tail)];
  return {a, lines, fs: fs / H, m: m / H, ar: vw / vh || 16 / 9};
}
function tileAttrib() {
  if (!el.tileS) return;
  const L = st.unset ? null : attribLayout();
  for (const [tile, t] of [[el.tileS, st.start], [el.tileE, st.end]]) {
    const box = tile.querySelector(".tile-attr"), pic = tile.querySelector(".tile-pic");
    const on = L && (t === st.start || st.end - st.start < AT_WHOLE);
    box.hidden = !on;
    if (!on) continue;
    pic.style.setProperty("--ar", L.ar);
    pic.style.setProperty("--fsr", L.fs);
    pic.style.setProperty("--mr", L.m);
    const html = L.lines.map(x => `<div>${esc(x)}</div>`).join("");
    if (box.innerHTML !== html) box.innerHTML = html;
  }
}
function buildAttrib() {
  el.atSwitch.checked = st.attrib;
  el.atSwitch.addEventListener("change", () => {
    st.attrib = el.atSwitch.checked;
    drafts.add(st.key);
    remember();
    renderAttrib();
    renderSubs();          // caption, summary, exact frames
  });
  renderAttrib();
}
function renderAttrib() {
  if (!el.atDesc) return;
  el.atDesc.textContent = !st.attrib ? "Off" : attribText();
  tileAttrib();
}

// Fetched once per track, as soon as the Clip screen shows it (text tracks
// only). The server may still be reading the track (it starts when the
// screen opens): it answers 202 with progress, and this polls once a
// second, so the closed header shows "43% · about 20 s left", then the count.
const LINES_WAIT = 20000;           // no answer by then: give up, offer Retry
function loadLines(id) {
  id = String(id);
  const tr = (st.d.subtitles.tracks || []).find(t => String(t.id) === id);
  if (st.linesBy[id] || !tr || (IMAGE_SUBS.has(tr.codec) && !ocrRead(tr))) return;
  const mine = st, set = v => { st.linesBy[id] = v; linesChanged(id); };
  st.linesBy[id] = {state: "loading"};
  const p = new URLSearchParams({sub_id: tr.id, lang: Settings.get("dlgLang") || "eng", ...itemParams(st.item)});
  // Each ask gives up after LINES_WAIT with no answer (a stalled request
  // otherwise left the card waiting for good): the error row and Retry.
  let late = false;
  const ask = () => {
    const ac = typeof AbortController === "function" ? new AbortController() : null;
    const timer = setTimeout(() => { late = true; if (ac) ac.abort(); else if (st === mine) set({state: "error", error: "Lines didn't load"}); }, LINES_WAIT);
    return api(`/api/sub-lines?${p}`, ac ? {signal: ac.signal} : {})
    .finally(() => clearTimeout(timer))
    .then(r => {
      if (st !== mine || st.linesBy[id] && st.linesBy[id].state === "error") return;
      if (r.state === "waiting" || r.state === "reading") {
        set({state: "reading", progress: r.progress, eta: r.eta, external: r.external, waiting: r.state === "waiting"});
        setTimeout(() => { if (st === mine) ask(); }, 1000);
        return;
      }
      set({state: r.image ? "image" : "ok", all: r.lines});
      applyAnalysis(r.analysis);
    })
    .catch(e => { if (st === mine) set({state: "error", error: late ? "Lines didn't load" : e.message}); });
  };
  ask();
}

// The file has been read: the server's rules pick Dialogue mode's track
// (a lyrics-only track tagged English loses to the translation tagged
// Japanese). Lines already loaded stay; switching loads the new track's
// lines, which are ready at once.
function applyAnalysis(a) {
  const d = st.d.subtitles;
  if (!a || JSON.stringify(d.analysis) === JSON.stringify(a)) return;
  const before = dlgTrack();
  d.analysis = a;
  d.dialogue = a.dialogue;
  if (a.lang) d.dialogue_lang = a.lang;
  if (dlgTrack() !== before) dAvailChanged();
  else { dNotes(); renderAdvSum(); }
  autoFitBurn();                 // the file was read after the open: the guessed burn-in track can now follow the voices
}

// "about 20 s left", "about 2 min left"
function fmtEta(s) {
  if (s < 10) return "a few seconds left";
  if (s < 90) return `about ${Math.round(s / 5) * 5} s left`;
  return `about ${Math.round(s / 60)} min left`;
}

// What the dialogue track is doing when there are no lines to show yet, said
// in the box under the pane (as a row of Refine's footer it would make the
// card a row taller until the lines came, while the box sat empty):
// Loading lines, Reading subtitles · 43%, an error, or no track in
// the wanted language (No English dialogue), with no offer of another
// (an offer invites people who don't read that language into choosing
// between voices, lines and burn-in; Settings → Dialogue language and
// Find's ⓘ → Lines from another track are there for those who do). Null
// once the lines are in.
function renderLines() {
  if (el.detDlg) el.detDlg.hidden = true;     // the footer's status row: unused, always hidden
  // Not while Start, End, the span or the strip is being dragged: worked out again on release.
  if (st.drag || st.stripDragging) return;
  const dt = dlgTrack(), L = linesOf(dt), D = dlgData();
  const offers = dt ? [] : dlgOffers();
  let say = null;
  if (st.unset || (!dt && !offers.length)) say = null;
  else if (!dt) say = {text: `No ${langName(wantLang())} dialogue`, btns: ""};
  else if (!D) say = {text: L && L.state === "error" ? (L.error === "Lines didn't load" ? L.error : "Couldn't read subtitles")
      : !L || L.state === "loading" ? "Loading lines"
      : L && L.state === "reading" && !L.external && !L.waiting ? `Reading subtitles · ${Math.round(L.progress * 100)}%`
      : "Reading subtitles", btns: ""};
  st.dlgSay = say;
  tileLines();
}

// ----- Resolution -----
// Caps are 16:9 boxes, never upscaled: offer each one smaller than the
// source, plus the first that holds the whole source (its own size).
const RES = [[480, 854], [720, 1280], [1080, 1920], [2160, 3840]];
function maxRes(d) {
  const {width = 1920, height = 1080} = d.size || {};
  const src = (RES.find(([h, w]) => w >= width && h >= height) || RES[RES.length - 1])[0];
  // An account's resolution cap (limits.py) also caps the picker; the server refuses above it anyway.
  const cap = d.limits && d.limits.max_height;
  return cap ? Math.min(src, (RES.filter(([h]) => h <= cap).pop() || RES[0])[0]) : src;
}

function buildResPicker() {
  const top = maxRes(st.d);
  const opts = RES.filter(([h]) => h <= top);
  el.resSel.innerHTML = opts.map(([h]) =>
    `<option value="${h}">≤${h}p${h === 2160 ? " (4K)" : ""}</option>`).join("");
  // One size only (an SD source, or an account capped at 480p): shown as a
  // value, not a picker with nothing to pick.
  el.resRow.classList.toggle("one", opts.length < 2);
  el.resSel.disabled = opts.length < 2;
  el.resSel.value = String(st.res);
  el.resSel.addEventListener("change", () => {
    st.res = Number(el.resSel.value);
    drafts.add(st.key);
    remember();
    renderRes();
  });
  renderRes();
}

// Under the label: the size the clip will come out at, explained only when
// it isn't the standard size for the option (a non-16:9 source).
function renderRes() {
  const {width: sw = 0, height: sh = 0} = st.d.size || {};
  const [h, w] = RES.find(([x]) => x === st.res);
  const k = Math.min(1, w / sw, h / sh);
  const even = n => Math.max(2, Math.floor(n * k / 2) * 2);
  const ow = even(sw), oh = even(sh);
  renderAdvSum();
  const cap = st.d.limits && st.d.limits.max_height, one = el.resRow.classList.contains("one");
  const why = one ? (cap && cap < 2160 && sh > cap ? " · cap for this account" : " · the source's size")
    : ow === w && oh === h ? "" : " · matches source aspect ratio";
  el.resDesc.textContent = sw && sh ? `Output ${ow}×${oh}${why}${st.d.hdr ? " · HDR → SDR" : ""}` : "";
}

// ----- GIF export -----
// Video | GIF on the bar beside Clip options. In GIF, Burn in subtitles,
// Subtitle track, Audio track, Resolution and Attribution go (a GIF is
// small, silent and captioned instead). A selection over 10 s made before
// switching gets a note in the bar's top row, with Trim to 10 s. The button
// reads Export / Share in both.
const GIF_MAX = 10, GIF_LEN = 2;     // GIF length: fixed 2 s
// Shortest clip, Video or GIF: a tenth, on the bar as in Refine and
// Start here / End here.
const MIN_LEN = .1;
const isGif = () => !!st && st.fmt === "gif";
// The server's tolerance (gif.check_length: 1e-6), so the page and server agree.
const gifOver = () => isGif() && !st.unset && st.end - st.start > GIF_MAX + 1e-6;

const fmtInd = (slide = false) => slideSeg(el.fmtChip, '[aria-pressed="true"]', slide ? Motion.ms("move") : 0);
function buildFormat() {
  el.fmtChip.addEventListener("click", e => {
    const b = e.target.closest("button[data-fmt]");
    if (!b) return;
    const fmt = b.dataset.fmt === "gif" ? "gif" : "mp4";
    if (fmt === st.fmt) return;
    // Any player goes, finished ones too: a Video preview that had played
    // to End would replay in GIF, with its sound and burned-in subtitles.
    if (st.ap) apStop();
    // An open sheet stays (Export's row is in view under it): its title and rows follow.
    st.fmt = fmt;
    drafts.add(st.key);
    remember();
    // Line picks' padding first (GIF: none), then GIF's length fit.
    padSwap(fmt === "gif");
    if (fmt === "gif") gifFit();
    renderFormat(true);
    updateTiles();          // the stills drop the attribution and image subtitles a GIF won't have
  });
  bindCaps();
  el.gifTrim.addEventListener("click", () => setRange(st.start, Math.min(st.dur, endWithin(st.start, GIF_MAX))));
  renderFormat();
}

// Switching to GIF re-fits the selection (a clip is picked in Video
// first, so a GIF would otherwise always start at the 10 s default):
// the edge the 10 s length filled in (st.auto), if it hasn't been
// moved since, becomes GIF length from the edge that was placed; a
// selection with both edges placed keeps them, cut to the GIF's 10 s at
// End when longer. Nothing shorter is touched. Switching back to Video
// leaves the length as it is (padSwap gives line picks their padding back).
function gifFit() {
  if (st.unset) return;
  endReframe();                         // a glide in flight would overwrite the new window
  const len = st.end - st.start, want = defLen(), max = lims().max || GIF_MAX;
  const a = st.auto, edge = a && Math.abs((a.edge === "end" ? st.end : st.start) - a.t) < .05 ? a.edge : null;
  let s = st.start, e = st.end;
  if (edge === "end" && len > want + .05) e = Math.min(st.dur, endWithin(s, want));
  else if (edge === "start" && len > want + .05) s = Math.max(0, startWithin(e, want));
  else if (len > max + 1e-6) e = Math.min(st.dur, endWithin(s, max));
  if (s === st.start && e === st.end) return;
  st.start = s; st.end = e;
  if (edge) st.auto = {edge, t: edge === "end" ? e : s};
  st.confirm = null;
  remember();
  rezoom();
  update();
}

// The film's black bars read ahead when GIF is on (otherwise the first GIF
// preview of a film waits ~4 s before anything moves while the server
// samples the whole film for bars). Asked once per item per visit;
// the server saves the answer, so later asks cost nothing.
const barsAsked = new Set();
function gifBarsAhead() {
  const it = st && st.item;
  if (!it || !isGif()) return;
  const k = JSON.stringify(itemParams(it));
  if (barsAsked.has(k)) return;
  barsAsked.add(k);
  // Not started (two read-aheads already running) or failed: asked again next time GIF is shown.
  api(`/api/gif/bars?${new URLSearchParams(itemParams(it))}`, {method: "POST"})
    .then(j => { if (!j || !j.started) barsAsked.delete(k); }, () => barsAsked.delete(k));
}

function renderFormat(slide = false) {
  const gif = isGif();
  if (gif) gifBarsAhead();
  if (el.tiles) el.tiles.classList.toggle("gifpane", gif);   // the GIF's own shape shows against the card's grey
  el.fmtChip.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", String((b.dataset.fmt === "gif") === gif)));
  fmtInd(slide);
  for (const r of [el.resRow, el.atRow, el.sfRow]) if (r) r.hidden = gif;   // a GIF is a moving picture: no Save frame
  if (gif) { el.trackRow.hidden = true; el.audioRow.hidden = true; }
  else {
    el.trackRow.hidden = !burnTracks().length;
    el.audioRow.hidden = (st.d.audio.tracks || []).length < 2;
    renderAttrib();
  }
  if (gif) loadCaption();
  OptSheet.retitle();
  renderCaps();
  tileLines();
  renderAdvSum();
  syncSave();
}

// ----- GIF captions: the Caption section at the top of Clip options.
// Most GIFs want one caption, so the simple case is one row.
// st.caption is one of:
//   null            follow the clip's dialogue (st.capLines, fetched for the
//                   range), timed to its lines
//   {whole: "text", s, e} one caption over the whole GIF, following the
//                   edges as they move ("" = no caption), from Adjust clip
//                   on a GIF with one caption across it (made at s–e; once
//                   the clip no longer overlaps that, it's back to the
//                   dialogue: it can't belong to another scene) or an older
//                   draft (no s, e: follows for ever); shown
//                   as one row, and editing it makes the timing custom.
//   [{start, end, text}]  custom timing, set under Timing: in source
//                   seconds, so each stays on its moment when the edges
//                   move; a row outside the clip greys out and isn't sent.
// Timing (the rows) shows the captions with In and Out
// (seconds into the GIF) and Start / End buttons that snap to the GIF's
// ends; any change there makes the timing custom. Use dialogue goes back
// to the dialogue.
let capTimer = null;
const CAP_MAX = 20;            // rows per GIF (the server stops at 60), so Add caption doesn't go on for ever
const capMode = () => (st.caption == null ? "dialogue" : Array.isArray(st.caption) ? "custom" : "whole");
const capWhole = () => (st.caption && !Array.isArray(st.caption) ? String(st.caption.whole ?? "") : "");
const capRowsNow = () => {
  const m = capMode();
  if (m === "custom") return st.caption;
  if (m === "whole") return capWhole().trim() ? [{start: st.start, end: st.end, text: capWhole(), whole: true}] : [];
  return st.capLines ?? [];
};
const CAP_EDGE = .05;          // a caption edge this close to Start / End counts as at it (✓ Start / ✓ End)
const capOut = l => !(l.end > st.start + CAP_EDGE && l.start < st.end - CAP_EDGE);
const secs1 = t => (Math.round(Math.max(0, t) * 10) / 10).toFixed(1);
// The same lines as the dialogue for the range s-e: text for text, each
// within 0.15 s of the line clipped to the range (as captionBody sends it).
const capSameAsDialogue = (rows, lines, s, e) => {
  const ls = lines.filter(l => (l.text || "").trim() && l.end > s + .05 && l.start < e - .05);
  return rows.length === ls.length && rows.every((r, i) => (r.text || "").trim() === ls[i].text.trim()
    && Math.abs(r.start - Math.max(ls[i].start, s)) < .15 && Math.abs(r.end - Math.min(ls[i].end, e)) < .15);
};
function loadCaption() {
  if (!isGif() || st.unset) return;
  // A whole-GIF caption from Adjust clip follows the edges only while the
  // clip still overlaps where it was made.
  if (capMode() === "whole" && st.caption.s != null && (st.end <= st.caption.s || st.start >= st.caption.e)) {
    st.caption = null; st.capBack = null; capSave();
  }
  const key = `${r10(st.start)}-${r10(st.end)}`;
  if (st.capKey === key) return;
  st.capKey = key;
  clearTimeout(capTimer);
  const mine = st;
  capTimer = setTimeout(async () => {
    try {
      const p = new URLSearchParams({start: r10(mine.start), end: r10(mine.end), ...itemParams(mine.item)});
      const r = await api(`/api/gif/caption?${p}`);
      if (st !== mine || st.capKey !== key) return;
      st.capLines = (r.lines || []).map(l => ({start: l.start, end: l.end, text: l.text}));
      // Restored from a finished GIF and still at its range: the dialogue's
      // own lines mean it was the dialogue; follow it again (so a move gets
      // the new scene's lines). Compared once.
      const back = st.capBack;
      st.capBack = null;
      if (back && Math.abs(st.start - back.s) < .15 && Math.abs(st.end - back.e) < .15 && st.caption != null
          && capSameAsDialogue(back.rows, st.capLines, back.s, back.e)) { st.caption = null; capSave(); }
    } catch (e) {
      if (st !== mine) return;
      st.capLines = [];
    }
    renderCaps();
  }, 250);
}
const capSave = () => { drafts.add(st.key); remember(); };
// Anything under Timing: the rows as they stand become custom.
function capCustom() {
  if (capMode() !== "custom") st.caption = capRowsNow().map(l => ({start: r10(l.start), end: r10(l.end), text: l.text}));
  capSave();
  return st.caption;
}
function capChanged() {
  renderAdvSum();
  capOverNow();
  tileLines();
}
// Runs on every frame of a drag (times follow the range), so nothing is
// rebuilt unless the number of rows changed; the rest updates in place.
function renderCaps() {
  if (!el.capCard) return;
  const on = isGif() && !st.unset;
  el.capCard.hidden = !on;
  if (!on) return;
  const mode = capMode(), rows = capRowsNow();
  // Why there's no dialogue ("No dialogue in this clip" would be wrong while
  // the image subtitles are still being read, and for titles with no
  // dialogue at all).
  const reading = !!st.imgRead && !st.imgRead.sidecar && (st.imgRead.state === "queued" || st.imgRead.state === "reading");
  const why = reading ? "Dialogue not ready" : !dlgTrack() ? "No dialogue for this title" : "No dialogue in this clip";
  const stKey = `${mode}|${st.capLines == null && !reading ? "l" : st.capLines && st.capLines.length ? "d" : why}|${mode === "custom" ? rows.length : ""}`;
  if (el.capSt.dataset.k !== stKey) {
    el.capSt.dataset.k = stKey;
    const reset = `<button class="linkbtn" type="button" data-capreset>Use dialogue</button>`;
    el.capSt.innerHTML = mode === "whole" ? `Custom · ${reset}` : mode === "custom" ? reset
      : st.capLines && st.capLines.length ? "From dialogue" : st.capLines == null && !reading ? `Loading${DOTS}` : why;
  }
  // Timing's rows: built only while the options are open (the sheet or the popover).
  const open = OptSheet.isOpen() || !el.adv.hidden;
  if (open) {
    if (el.capRows.children.length !== rows.length) {
      el.capRows.innerHTML = rows.map((l, i) => `<li class="caprow" data-i="${i}">
            <textarea class="cap-text" rows="1" spellcheck="true" maxlength="300" aria-label="Caption ${i + 1}"></textarea>
            <button class="cap-del" type="button" aria-label="Remove caption ${i + 1}">×</button>
            <div class="cap-times">
              <label>In<input type="text" inputmode="decimal" data-k="start" autocomplete="off" enterkeyhint="done"></label>
              <button class="cap-snap" type="button" data-snap="start">Start</button>
              <label>Out<input type="text" inputmode="decimal" data-k="end" autocomplete="off" enterkeyhint="done"></label>
              <button class="cap-snap" type="button" data-snap="end">End</button>
              <span class="cap-unit">s</span></div>
            <p class="cap-outnote" hidden>Outside clip</p></li>`).join("");
    }
    [...el.capRows.children].forEach((li, i) => {
      const l = rows[i];
      if (!l) return;
      const out = capOut(l), a = Math.max(l.start, st.start) - st.start, b = Math.min(l.end, st.end) - st.start;
      if (li.classList.contains("out") !== out) { li.classList.toggle("out", out); li.querySelector(".cap-outnote").hidden = !out; }
      const ta = li.querySelector(".cap-text");
      if (ta !== document.activeElement && ta.value !== l.text) { ta.value = l.text; capFit(ta); }
      for (const inp of li.querySelectorAll(".cap-times input")) {
        if (inp === document.activeElement) continue;
        const v = secs1(inp.dataset.k === "start" ? (out ? l.start - st.start : a) : (out ? l.end - st.start : b));
        if (inp.value !== v) inp.value = v;
        inp.classList.remove("bad");
      }
      // Already there: nothing to snap (shown as ✓ Start, no box).
      const [sb, eb] = li.querySelectorAll(".cap-snap");
      sb.disabled = Math.abs(l.start - st.start) < CAP_EDGE;
      eb.disabled = Math.abs(l.end - st.end) < CAP_EDGE;
      sb.setAttribute("aria-label", sb.disabled ? "At the clip's start" : "To the clip's start");
      eb.setAttribute("aria-label", eb.disabled ? "At the clip's end" : "To the clip's end");
    });
    const full = rows.length >= CAP_MAX;
    el.capAdd.disabled = full;
    el.capAdd.textContent = full ? "Caption limit reached" : "Add caption";
  }
  capChanged();
}
function capFit(ta) { ta.style.height = "auto"; ta.style.height = `${ta.scrollHeight + 2}px`; capReveal(ta); }
// Clip options as a sheet, phone and wide, Video and GIF.
// #advBody moves into a sheet from just under the preview pane down to
// just above the Video | GIF / Export row, as wide as the pane's column
// (the whole column on a phone, the Timeline pane on a wide screen), so
// the pane stays in view and plays while options change (a subtitle track
// burned in, a caption typed) and Export is one tap away. No dim; taps
// outside don't close it. Done, Android Back, Escape or a swipe down
// close it: from the header always, from the body once it's scrolled to
// its top (so it doesn't fight with scrolling a long sheet).
const SHEET_UNDER_CARD = 300;      // px under Refine's card that keep Clip options off it
const OptSheet = (() => {
  let box = null, pushed = false, skipPop = false, mine = null, seq = 0, myId = 0, ro = null, unfollow = null, unlock = null;
  const isOpen = () => !!box;
  const title = () => (isGif() ? "Caption" : "Clip options");
  function open() {
    if (box || !st || !st.d || !el.advBody) return;
    mine = st;
    box = document.createElement("div");
    box.className = "tsheet";
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-labelledby", "tsheetTitle");
    box.innerHTML = `<div class="tsheet-grab" aria-hidden="true"></div><div class="tsheet-top"><b id="tsheetTitle">${title()}</b><button class="tsheet-done" type="button">Done</button></div>
        <div class="tsheet-body"></div>`;
    el.advBody.style.maxHeight = "";
    box.querySelector(".tsheet-body").appendChild(el.advBody);
    box.querySelector(".tsheet-done").addEventListener("click", () => close(false, {fade: true}));
    // A button tapped with the keyboard up (Done, Add caption, ×, Start / End,
    // Save) doesn't take focus from the field first: the keyboard closing
    // would move the sheet between finger down and up, and the tap would be lost.
    const keep = e => { if (e.target.closest("button") && box.contains(document.activeElement)) e.preventDefault(); };
    box.addEventListener("pointerdown", keep);
    box.addEventListener("mousedown", keep);
    // Swipe down (sheetSwipe): from the header always, from the body once
    // it's scrolled to its top; never on a control (a field, a picker, a
    // button: that drag is the control's).
    const me = box;
    sheetSwipe(box, {head: ".tsheet-top, .tsheet-grab", scroller: () => me.querySelector(".tsheet-body"),
                     nodrag: "input, textarea, select, button, a, [role=slider], .tp-btn", close: () => { if (box === me) close(); }});
    document.body.appendChild(box);
    document.documentElement.classList.add("optsheet-open");
    el.optSum.setAttribute("aria-expanded", "true");
    fit();
    // Its height follows what's in it (a caption row added, the status loading).
    if (window.ResizeObserver) { ro = new ResizeObserver(() => fit()); ro.observe(el.advBody); }
    renderCaps();                                                   // the rows are built while open
    el.advBody.querySelectorAll(".cap-text").forEach(capFit);       // sized again at the sheet's width (in the document now)
    if (window.visualViewport) { visualViewport.addEventListener("resize", fit); visualViewport.addEventListener("scroll", fit); }
    addEventListener("resize", fit);
    addEventListener("scroll", onPageScroll, {passive: true, capture: true});   // capture: the Clip screen's box too
    unfollow = followKeyboard(box, fit);
    unlock = PageLock.hold();             // iPhone: the page stays still under it (ui.js)
    try { myId = ++seq; Nav.pushSame({tsheet: myId}); pushed = true; } catch { pushed = false; }
    // Rising into place on top of everything, the Clip options button
    // included (not behind the button that opened it), but never over the
    // Video | GIF / Export row: the part that starts below its resting edge
    // is clipped away.
    if (!Motion.reduced())
      box.animate([{transform: "translateY(24px)", clipPath: "inset(0 0 24px 0 round 16px)", opacity: 0},
                   {transform: "none", clipPath: "inset(0 0 0 0 round 16px)", opacity: 1}],
                  {duration: Motion.ms("base"), easing: Motion.EASE});
    // Focus into the sheet (its Done): it's at the end of the page, so Tab
    // would otherwise walk the page under it first.
    box.querySelector(".tsheet-done").focus({preventScroll: true});
  }
  function retitle() { if (box) { box.querySelector(".tsheet-top b").textContent = title(); fit(); } }
  // Sits on the Export row (or the keyboard), as tall as what's in it
  // (a sheet always filling the space down from the pane would cover the
  // whole column, mostly empty, for a few rows), up to just under the pane,
  // then its body scrolls; when that leaves less than 220 px, over the
  // pane. Across the pane's column.
  // The screen's scroll only (the page, or the Clip screen's box): not the
  // sheet's own body or a caption field (fit() would write the body's
  // scrollTop back mid-scroll, which can stop a fling).
  const onPageScroll = e => { if (e.target === document || e.target === $app) fit(); };
  function fit() {
    if (!box || !el.tiles) return;
    const vv = window.visualViewport, vt = vv ? vv.offsetTop : 0, vh = vv ? vv.height : innerHeight;
    // Find's full screen hides the pane (display: none, so it measures 0 x 0
    // at the top left): the sheet would take a 16 px column at the screen's
    // left edge. So then it takes the Export bar's column, up to just under
    // the top bar.
    const pr = el.tiles.getBoundingClientRect(), up = pr.width > 0;
    const bar = !up && el.afterSel ? el.afterSel.getBoundingClientRect() : null;
    const pane = up ? {left: pr.left - 16, right: pr.right + 16, bottom: pr.bottom}
                    : {left: bar ? bar.left : 0, right: bar && bar.width ? bar.right : innerWidth, bottom: vt + 40};
    // On the Export row, or on the long-clip confirm when that's showing in
    // its place (otherwise the sheet would go to the screen's foot and cover
    // Cancel / Export anyway).
    // Typing in it (a caption) with the keyboard up: the Export row is
    // hidden (range.js barKeyboard) and, on iOS, out of the visible area, so
    // the sheet sits on the keyboard instead (on the hidden row, the page
    // would show between it and the keyboard, seen on a small iPhone).
    const a = document.activeElement, kbH = vv ? innerHeight - vh * (vv.scale || 1) : 0;
    const typing = !!a && box.contains(a) && (a.tagName === "INPUT" || a.tagName === "TEXTAREA") && kbH > 100;
    const rowEl = typing ? null : [el.confirmBox, el.watchRow].find(n => n && n.isConnected && !n.hidden);
    const row = rowEl ? rowEl.getBoundingClientRect().top - 6 : Infinity;
    const bottom = Math.min(vt + vh, row);
    let top = Math.max(vt + 48, pane.bottom + 8);
    if (bottom - top < 220) top = Math.max(vt, bottom - 220);
    // Under Refine's card too when there's room for a usable sheet below it
    // (a tall window; on the wide layout four caption rows would otherwise
    // grow over the film strip, which the captions are timed against).
    // Then the body scrolls sooner. A phone has no such room: up to the pane.
    const card = el.detail && el.detail.isConnected ? el.detail.getBoundingClientRect() : null;
    if (card && card.width > 0 && card.bottom > top && bottom - (card.bottom + 8) >= SHEET_UNDER_CARD)
      top = card.bottom + 8;
    const left = Math.max(0, pane.left), right = Math.min(innerWidth, pane.right);
    // Measured with height auto, which unscrolls the body: its place is put
    // back (or the keyboard or a growing row would jump it to the top).
    const body = box.querySelector(".tsheet-body"), sy = body ? body.scrollTop : 0;
    Object.assign(box.style, {left: `${left}px`, width: `${right - left}px`, height: "auto", top: `${top}px`});
    const want = Math.ceil(box.getBoundingClientRect().height);   // its contents' height
    const h = Math.max(120, Math.min(want, bottom - top));
    Object.assign(box.style, {top: `${bottom - h}px`, height: `${h}px`});
    if (body && body.scrollTop !== sy) body.scrollTop = sy;
    box.classList.toggle("above-row", row < vt + vh);
    box.classList.toggle("kb", typing);
  }
  // fade: closed by a tap (Done, the summary, Export, Escape, Back), it
  // drops and fades the way it came in. A swipe slides it off itself;
  // leaving the screen, Reset or a hand-off are instant.
  function close(fromPop = false, {fade = false} = {}) {
    if (!box) return;
    if (ro) { ro.disconnect(); ro = null; }
    if (unfollow) { unfollow(); unfollow = null; }
    if (unlock) { unlock(); unlock = null; }
    if (box.contains(document.activeElement)) document.activeElement.blur();
    const b = el.advBody, adv = el.adv, old = box;
    // Its rows go back under the summary once it's gone (unless a new sheet took them meanwhile).
    const home = () => { if (b && old.contains(b) && adv && adv.isConnected) adv.appendChild(b); old.remove(); };
    if (fade && !Motion.reduced()) {
      old.style.pointerEvents = "none";
      // Never over the Video | GIF / Export row while it drops: what goes
      // below its resting edge is clipped away; above that it stays on top.
      old.animate([{transform: "none", clipPath: "inset(0 0 0 0 round 16px)", opacity: 1},
                   {transform: "translateY(24px)", clipPath: "inset(0 0 24px 0 round 16px)", opacity: 0}],
                  {duration: Motion.ms("base"), easing: Motion.EASE, fill: "forwards"}).finished.then(home, home);
    } else home();
    box = null;
    document.documentElement.classList.remove("optsheet-open");
    if (el.optSum && el.optSum.isConnected) {
      el.optSum.setAttribute("aria-expanded", "false");
      const f = document.activeElement;
      if (!f || f === document.body || f === $app) el.optSum.focus({preventScroll: true});
    }
    if (window.visualViewport) { visualViewport.removeEventListener("resize", fit); visualViewport.removeEventListener("scroll", fit); }
    removeEventListener("resize", fit);
    removeEventListener("scroll", onPageScroll, {capture: true});
    if (pushed && !fromPop) { pushed = false; skipPop = true; history.back(); }
    pushed = false;
    if (st === mine && st && st.d) renderCaps();
  }
  // A sheet that leaves the screen opens in its place (the Season / Show
  // jump): closed without stepping back, and true when its Back step is
  // on top, for the new sheet to take over rather than add a second.
  function handOff() {
    if (!box) return false;
    const own = pushed && (history.state || {}).tsheet === myId;
    pushed = false;
    close(true);
    return own;
  }
  // Leaving the screen (the hash changes): its step is left behind with it.
  function drop() { if (box) { pushed = false; close(true); } }
  // Reset or a new item under the sheet: step back off its own entry too,
  // so the next Back isn't spent on it.
  function shut() { if (box) close((history.state || {}).tsheet !== myId); }
  window.addEventListener("popstate", () => {
    if (skipPop) { skipPop = false; return; }
    // A picker on top (Subtitles, Resolution...) stepping back to the
    // sheet's own entry isn't Back for the sheet.
    if ((history.state || {}).tsheet === myId && box) return;
    if (box) close(true, {fade: true});
  });
  window.addEventListener("hashchange", drop);
  return {open, close, drop, shut, handOff, isOpen, fit, retitle};
})();
// A caption field being typed in stays in view inside the sheet's (or the
// popover's) scroller: the browser scrolls a textarea's own box to the
// caret, not the scroller around it.
function capReveal(ta) {
  const sc = ta.closest(".tsheet-body") || ta.closest(".optcard .adv-body");   // the sheet's body scrolls, not #advBody inside it
  if (!sc || sc.scrollHeight <= sc.clientHeight) return;
  const r = ta.getBoundingClientRect(), b = sc.getBoundingClientRect();
  if (r.bottom > b.bottom) sc.scrollTop += r.bottom - b.bottom;
  else if (r.top < b.top) sc.scrollTop -= b.top - r.top;
}
function bindCaps() {
  const row = e => { const li = e.target.closest(".caprow"); return li ? +li.dataset.i : -1; };
  // The popover's buttons don't take focus from a caption being typed: leaving
  // the field moves the page (the keyboard closing) between finger down and
  // up, and the tap would be lost. (The sheet has the same guard.)
  const keep = e => { if (e.target.closest("button") && el.advBody.contains(document.activeElement)) e.preventDefault(); };
  el.advBody.addEventListener("pointerdown", keep);
  el.advBody.addEventListener("mousedown", keep);
  el.capRows.addEventListener("input", e => {
    const i = row(e);
    if (i < 0) return;
    if (e.target.classList.contains("cap-text")) {
      capCustom()[i].text = e.target.value;
      capFit(e.target);
      renderCaps();
      return;
    }
    const inp = e.target.closest(".cap-times input");
    if (!inp) return;
    const v = Number(inp.value.replace(",", ".")), len = st.end - st.start;
    const l = capRowsNow()[i];
    const ok = inp.value.trim() !== "" && isFinite(v) && v >= 0 && v <= len + .05;
    const t = ok ? r10(st.start + v) : null;
    const fits = ok && l && (inp.dataset.k === "start" ? t < l.end - .05 : t > l.start + .05);
    inp.classList.toggle("bad", !fits);
    if (!fits) return;
    capCustom()[i][inp.dataset.k] = t;
    renderCaps();
  });
  el.capRows.addEventListener("focusout", e => {
    if (e.target.closest && e.target.closest(".cap-times input")) setTimeout(() => { if (st && st.d) renderCaps(); }, 0);
  });
  el.capRows.addEventListener("keydown", e => {
    if (e.key === "Enter" && e.target.matches && e.target.matches(".cap-times input")) { e.preventDefault(); e.target.blur(); }
  });
  el.capRows.addEventListener("click", e => {
    const i = row(e);
    if (i < 0) return;
    if (e.target.closest(".cap-del")) {
      capCustom().splice(i, 1);
      renderCaps();
      if (!el.capRows.contains(document.activeElement)) el.capAdd.focus();
      return;
    }
    const snap = e.target.closest(".cap-snap");
    if (snap && !snap.disabled) {
      capCustom()[i][snap.dataset.snap] = r10(snap.dataset.snap === "start" ? st.start : st.end);
      // Its field shows the snapped time even while focused (a number left there would be parsed again).
      const f = e.target.closest(".caprow").querySelector(`.cap-times input[data-k="${snap.dataset.snap}"]`);
      if (f) { f.value = secs1(snap.dataset.snap === "start" ? 0 : st.end - st.start); f.classList.remove("bad"); }
      renderCaps();
    }
  });
  // An added caption covers the whole GIF; Start / End are there to change that.
  el.capAdd.addEventListener("click", () => {
    if (capRowsNow().length >= CAP_MAX) return;
    capCustom().push({start: r10(st.start), end: r10(st.end), text: ""});
    renderCaps();
    const last = el.capRows.lastElementChild;
    if (last) last.querySelector(".cap-text").focus();
  });
  el.capSt.addEventListener("click", e => {
    if (!e.target.closest("[data-capreset]")) return;
    st.caption = null;
    capSave();
    st.capKey = null;
    // Whatever field had focus shows the dialogue too (a focused field is skipped, and typing in it would undo the reset).
    if (el.advBody.contains(document.activeElement)) document.activeElement.blur();
    loadCaption();
    renderCaps();
  });
}
// What Export sends for a GIF: null = the server's default (the dialogue
// for the range), [] = none. Rows outside the clip or with no text drop out;
// a whole-GIF caption spans the range as it is now.
// The caption sent with Export. Following the dialogue (nothing typed):
// null, the server's default, read for the exact range sent. The page's
// own copy is for the previous range until its caption request comes back,
// so an Export in that gap would send [] (no caption) or the previous
// range's lines. The preview and the summary keep using
// captionBody (what the page shows).
function captionToSend() {
  return st.caption == null ? null : captionBody();
}
function captionBody() {
  if (st.caption == null && st.capLines == null) return null;
  // An edge within CAP_EDGE of Start or End (shown as ✓ Start / ✓ End) is
  // sent as reaching it exactly: a dialogue line ending a few hundredths
  // before End would leave the GIF's last frame without the caption, a blink
  // once per loop in the preview and the exported GIF.
  return capRowsNow().filter(l => (l.text || "").trim() && !capOut(l)).map(l => {
    const s = Math.max(l.start, st.start), e = Math.min(l.end, st.end);
    return {start: s - st.start < CAP_EDGE ? r3(st.start) : r10(s),
            end: st.end - e < CAP_EDGE ? r3(st.end) : r10(e), text: l.text.trim()};
  });
}
// The caption over the preview (GIF only), at the picture's own size.
function capOver(t) {
  const box = el.vpCap;
  if (!box) return;
  const vid = el.vpVid, show = isGif() && t != null && !el.vpLayer.hidden && vid.videoWidth > 0;
  // Read 20 ms ahead (the video's clock trails the picture a little), for
  // both ends: with only the start read ahead, where one line ends as the
  // next starts both would show, stacked.
  // A caption reaching End stays on through the held last frame, which is
  // read at or just past End. (Reaching it to the ms: a caption's end is
  // rounded to one, which can fall just short of End.)
  const at = t + .02, end = st.end - .001;
  const text = show ? (captionBody() || []).filter(l => at >= l.start && (at < l.end || l.end >= end))
    .map(l => l.text).join("\n") : "";
  box.hidden = !text;
  if (!text) return;
  // object-fit: contain: where the picture sits inside the element.
  const W = vid.clientWidth, H = vid.clientHeight, k = Math.min(W / vid.videoWidth, H / vid.videoHeight);
  // As gif.caption_ass: an ASS Fontsize of 12% of the height, which libass
  // takes as the font's ascent + descent (Anton: 3550 units to its 2048 em),
  // so the CSS size is smaller; outline Fontsize / 11 each side.
  // Wide crops (bars off): 12% of the height a 16:9 picture
  // of the same pixels would have, as gif.caption_base, so the text keeps its size.
  const w = vid.videoWidth * k, h = vid.videoHeight * k, ass = Math.max(h, Math.sqrt(w * h * 9 / 16)) * .12;   // (its 14 px floor only bites under 117 px tall)
  Object.assign(box.style, {left: `${(W - w) / 2}px`, top: `${(H - h) / 2}px`, width: `${w}px`, height: `${h}px`,
                            padding: `0 ${w * .04}px ${h * .05}px`, fontSize: `${(ass * 2048 / 3550).toFixed(2)}px`,
                            lineHeight: `${ass.toFixed(2)}px`});
  box.style.setProperty("--cap-ol", `${(ass / 11 * 2).toFixed(2)}px`);
  const p = box.firstElementChild;
  if (p.textContent !== text) p.textContent = text;
}
const capOverNow = () => {
  if (!isGif() || !el.vpLayer || el.vpLayer.hidden) { if (el.vpCap) el.vpCap.hidden = true; return; }
  const t = st.ap && st.ap.playing ? apT() : paneFrame().t;
  capOver(t);
};

// ----- Export. Every export is temporary; keeping it in the vault
// is a choice on the Done screen. -----

// Save is possible with a valid range and nothing in flight. The confirm box
// belongs to the exact range it asked about; any change drops it.
// An export from here replaces the clip being adjusted (Adjust clip).
// (Or, from a session that has moved on, its item opened from the library.)
function replacing() {
  return !!(adjusting && (adjusting.back === itemPath(st.item)
    || (adjusting.rk && adjusting.back.startsWith("now/") && String(adjusting.rk) === String(st.item.library_key))));
}
// The temporary-clip cap: checked at every open, drafts too
// (st.d.limits: full, max_temp_clips, next_free), so a full account sees it
// before editing, not at Export. Adjust clip replaces a clip, so it never
// counts; nor does an expired clip (the server frees its slot at expiry).
const roomFull = () => !!(st && st.d && st.d.limits && st.d.limits.full) && !replacing();
function roomText() {
  const L = st.d.limits, nf = L.next_free;
  return `Temporary clip limit reached (${L.max_temp_clips}).${nf ? ` The oldest expires in ${fmtLeft(nf)}.` : ""}`;
}
// While full: the line's time each minute, and a re-check from the server
// once the oldest clip expires, so Export comes back on its own.
function roomWatch() {
  const mine = st;
  clearTimeout(roomWatch.t);
  if (!roomFull()) return;
  const nf = st.d.limits.next_free, left = nf ? nf * 1000 - Date.now() : 60e3;
  roomWatch.t = setTimeout(async () => {
    if (st !== mine) return;
    if (!nf || Date.now() >= nf * 1000) {
      try { Object.assign(st.d.limits, await api("/api/clips/room")); } catch { /* next tick tries again */ }
      if (st !== mine) return;
    }
    syncSave();
    roomWatch();
  }, Math.max(1000, Math.min(60e3, left + 1000)));
}

function saveBlock() {
  if (st.unset) return "No selection";
  if (st.saving) return "saving";
  if (roomFull()) return "Temporary clip limit reached";
  const max = limitsOf(st.d.limits).max_clip_seconds;
  if (max && st.end - st.start > max + 1e-6) return "Over the length limit";
  if (gifOver()) return "Over the GIF limit";
  return null;
}

// The Export row ⇄ the long-clip confirm (an instant swap makes the
// summary above jump). The rows above glide to their new place; the part
// leaving fades out where it was while the new one fades in over it (both
// end on the same buttons line).
function barSwap(apply) {
  const box = el.afterSel, opts = el.watchRow && el.watchRow.parentElement;
  const shown = () => [el.confirmBox, el.watchRow].find(n => !n.hidden);
  if (!box || !opts || Motion.reduced() || !box.isConnected || !box.offsetWidth) { apply(); return; }
  const above = [...box.children].filter(n => n !== opts && !n.hidden && n.offsetWidth);
  const tops = above.map(n => n.getBoundingClientRect().top);
  const was = shown(), wr = was && was.getBoundingClientRect(), ghost = was && was.cloneNode(true);
  apply();
  fillNow();                         // the bar settles now, not two frames on (it would jump then)
  const now = shown();
  if (now === was) return;
  const o = {duration: Motion.ms("base"), easing: Motion.EASE};
  above.forEach((n, i) => {
    const dy = tops[i] - n.getBoundingClientRect().top;
    if (Math.abs(dy) > .5) n.animate([{transform: `translateY(${dy}px)`}, {transform: "none"}], o);
  });
  if (ghost && wr.height) {
    const or = opts.getBoundingClientRect();
    ghost.removeAttribute("id");
    ghost.querySelectorAll("[id]").forEach(n => n.removeAttribute("id"));
    ghost.setAttribute("aria-hidden", "true");
    ghost.inert = true;
    Object.assign(ghost.style, {position: "absolute", left: `${wr.left - or.left}px`, top: `${wr.top - or.top}px`, width: `${wr.width}px`,
                                height: `${wr.height}px`, margin: "0", boxSizing: "border-box", pointerEvents: "none"});
    opts.appendChild(ghost);
    ghost.animate([{opacity: 1}, {opacity: 0}], {...o, fill: "forwards"}).finished.then(() => ghost.remove(), () => ghost.remove());
  }
  if (now) now.animate([{opacity: 0}, {opacity: 1}], {...o, fill: "backwards"});
}

// The confirm's export time goes on a line of its own when the whole
// sentence doesn't fit on one (it would wrap mid-phrase,
// "about a minute / to export"). Measured, not left to the wrap.
function confirmFit() {
  const p = el.confirmText;
  if (!p || el.confirmBox.hidden || !p.clientWidth) return;
  p.classList.remove("two");
  const w = [...p.children].reduce((a, n) => a + n.getBoundingClientRect().width, 0);
  p.classList.toggle("two", p.children.length > 1 && w > p.clientWidth - 1);
}

function syncSave() {
  const b = el.saveBtn;
  if (!b) return;
  if (st.confirm && st.confirm.range !== `${st.start}-${st.end}`) st.confirm = null;
  const block = saveBlock();
  el.confirmBox.hidden = !st.confirm || st.saving;
  b.hidden = !!st.confirm && !st.saving;
  if (el.watchRow) el.watchRow.hidden = b.hidden;
  apSync();
  if (st.confirm) {
    const t = st.confirm.text + "\u0001" + (st.confirm.time || "");
    if (el.confirmText.dataset.t !== t) {
      el.confirmText.dataset.t = t;
      el.confirmText.innerHTML = `<span>${esc(st.confirm.text)}</span>` + (st.confirm.time
        ? `<span class="cf-dot"> · </span><span class="cf-time">${esc(st.confirm.time)}</span>` : "");
    }
  }
  confirmFit();
  // The cap's line under the bar: an element of its own, there as long as
  // Export is greyed for it (saveErr is also the preview's, which clears it
  // on every play).
  const room = roomFull() ? roomText() : "";
  if (el.roomNote.textContent !== room) el.roomNote.textContent = room;
  // An open Clip options sheet sits on whichever of the two is showing.
  if (st.cfShown !== !el.confirmBox.hidden) { st.cfShown = !el.confirmBox.hidden; if (OptSheet.isOpen()) OptSheet.fit(); }
  b.disabled = !!block;
  if (st.saving) b.innerHTML = `Preparing${DOTS}`;
  else b.textContent = "Export / Share";
  if (el.gifLim) {
    el.gifLim.hidden = !gifOver();
    if (gifOver()) el.gifLimText.textContent = `GIF limit ${GIF_MAX} s (clip ${(st.end - st.start).toFixed(1)} s)`;
    if (isGif()) { loadCaption(); renderCaps(); }
  }
  if (el.fmtChip) fmtInd();      // placed once it's on screen (hidden with no selection), and after a resize
  // The clip's length on the strip row, beside the item's own length.
  if (el.estSum) el.estSum.textContent = st.unset ? "" : `${estimate(st.end - st.start).size}`;
  if (el.clipLen) {
    el.clipLenRow.hidden = st.unset;
    const len = st.lenShow != null ? st.lenShow : st.end - st.start, L = lims();   // lenShow: counting during an edge's glide
    // Whole seconds, also while an edge moves (a flip to tenths is noise).
    el.clipLen.textContent = st.unset ? "" : fmtLen(len);
    if (el.lenLabel) el.lenLabel.hidden = true;   // "Full movie" is under the strip already (no selection: nothing here)
    // Colour from this account's limits: neutral up to the long-clip
    // threshold, then towards amber and red approaching the cap; red with
    // "(Max)" at it. No cap (the owner): amber past the threshold, never red.
    // The rule: shared.js → lenTone / lenHtml (Quick clip's too).
    const {tone, mix} = st.unset ? {tone: "", mix: 0} : lenTone(len, L);
    el.clipLen.dataset.tone = tone;
    el.clipLen.style.setProperty("--mix", `${mix}%`);
    // At the cap: "3:00 (Max)" in red; the cap itself isn't spelled out again.
    // Over it (a range from before a lower max): "1:15 (Max 1:00)", which is
    // why Export is off.
    if (tone === "red") el.clipLen.innerHTML = lenHtml(len, L, fmtLen);
    fitLen();
  }
}

// The Check buttons, the length and Find | Refine share one row. The
// length centres on the row (equal sides), so its room is the
// row less twice the wider end and the two gaps; on a narrow phone a long
// length ("1:23:45 (Max)") steps its size down until it fits there.
// Not while its row isn't laid out (Find full screen hides it: measured
// at 0 px wide, the length would step down to 14 px and stay there): it
// fits again once the row has a width.
let fitWait = null;
function fitLen() {
  const b = el.clipLen, box = el.clipLenRow, row = box && box.parentElement;
  if (!b || !box || box.hidden || !row) return;
  if (!row.clientWidth) {
    if (fitWait && fitWait.row !== row) { fitWait.disconnect(); fitWait = null; }   // a new Clip screen
    if (!fitWait && typeof ResizeObserver === "function") {
      const o = fitWait = new ResizeObserver(() => { if (row.clientWidth) { o.disconnect(); if (fitWait === o) fitWait = null; fitLen(); } });
      o.row = row;
      o.observe(row);
    }
    return;
  }
  const side = Math.max(...[...row.children].filter(n => n !== box && !n.hidden && n.offsetWidth).map(n => n.offsetWidth), 0);
  const room = row.clientWidth - 2 * side - 16;
  for (const px of [24, 21, 18, 16, 14]) {
    b.style.fontSize = `${px}px`;
    if (box.scrollWidth <= room) break;
  }
}

async function save(confirmed) {
  if (saveBlock()) return;
  OptSheet.close(false, {fade: true});   // Export: done with the options (and a long-clip confirm shows in the open)
  const mine = st;
  const on = subsOn();
  // Exactly what the screen shows: the track on screen, and
  // whether it's burned in. sub_id only when on: the backend reads a
  // sub_id as "subtitles on".
  const body = isGif()
    ? {format: "gif", caption: captionToSend(), start: r3(st.start), end: r3(st.end), vault: false, confirmed,
       ...itemParams(st.item), ...testLimits()}
    : {attrib: attribOpts(), start: r3(st.start), end: r3(st.end), subs: on, sub_id: on ? String(st.subId) : null,
       vault: false, height: st.res, audio_index: st.audio, confirmed, ...itemParams(st.item), ...testLimits()};
  // A Now playing clip names the item it showed: the session keeps its key
  // when autoplay moves on, so the server checks it's still that item
  // (otherwise the next episode is exported at this one's times).
  if (st.item.session_key && st.d && st.d.rating_key != null) body.rating_key = Number(st.d.rating_key);
  // An adjusted clip takes the place of the one it came from.
  if (replacing()) body.replaces = adjusting.id;
  st.saving = true;
  st.confirm = null;
  el.saveErr.textContent = "";
  syncSave();
  try {
    const job = await api("/api/clips", {method: "POST", body: JSON.stringify(body)});
    setAdjusting(null);
    if (st !== mine) return;
    saved.set(st.key, {start: st.start, end: st.end, subs: st.subs, subId: st.subId, res: st.res, audio: st.audio, mode: st.mode,
                       attrib: st.attrib, fmt: st.fmt, caption: st.caption});
    drafts.delete(st.key);
    memo.delete(st.key);
    Motion.give("export", true);       // the Done screen finishes with the bar becoming the button
    location.hash = `#/done/${job.id}/${itemPath(st.item)}`;
  } catch (e) {
    if (st !== mine) return;
    st.saving = false;
    if (e.status === 409 && e.body && e.body.confirm) {
      { const est = estimate(st.end - st.start);
        st.confirm = {text: `${e.body.confirm} · ${est.size}`, time: est.word, range: `${st.start}-${st.end}`}; }
      barSwap(syncSave);
      el.confirmYes.focus();
    } else {
      el.saveErr.textContent = e.message;
      syncSave();
    }
  }
}

export {
  applyAnalysis, attribOpts, barSwap, buildAttrib, buildFormat, buildResPicker, capOver, capOverNow,
  captionBody, confirmFit, fitLen, fmtEta, GIF_LEN, GIF_MAX, isGif, loadCaption, loadLines, maxRes, MIN_LEN,
  OptSheet, renderAttrib, renderCaps, renderLines, roomWatch, save, syncSave, tileAttrib
};
