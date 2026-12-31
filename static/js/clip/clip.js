// Media Clips: The Clip screen: its state, opening it, and its layout.

import {resetSpacer, slideSeg, SW_LINES} from "../ui.js";   // load order
import {$app, esc, known, pageH, setAdjusting, SheetStep, sheetSwipe} from "../core.js";
import {HomeScroll} from "../history.js";
import {XP_ICON, xpButtons} from "../expand.js";
import {Me, resPref} from "../account.js";
import {api, fmtWhen, itemPath, rowId, Settings, shortTime} from "../util.js";
import {clipLen, cutEndAt, DLG_PAD, DOTS, limitsOf, lineStart} from "../shared.js";
import {
  autoFitBurn, buildAudioPicker, buildTrackPicker, renderSrc, renderSubs, setupDialogue
} from "./tracks.js";
import {
  apCheck, apPlay, bindFilm, bindOptCard, bindPaneSwipe, renderAdvSum, saveFrame, seekLanded, seekWatch, Trim, vpCoverLanded,
  vpSeek, xpPaneTick
} from "./preview.js";
import {
  barSwap, buildAttrib, buildFormat, buildResPicker, capOverNow, maxRes, OptSheet, roomWatch, save, syncSave
} from "./export.js";
import {animateZoom, remember, rezoom, stopEnd, update, watchBar} from "./range.js";
import {bindMagnet, bindStepBar, bindStrip, bindTimeline} from "./refine.js";
import {bindFrames, dlgTrack, dpanelHtml, DSheet, endWithin, imgReadInit, segHtml, unavailHtml} from "./find.js";
import {bindFindFrames, FindFull} from "./frames.js";
import {bindDialogue, bothFits, dviewNav, WIDE} from "./lines.js";
import {doneOrigin, lastDone} from "../done.js";

// Zoomed bar padding each side of the selection: the clip's own length,
// at least 4 s and at most 2 min, so the selection is about a third of the
// bar (clips over EDGE_FIT s get less, range.js). A 1 s clip shows 9 s
// (seconds are easy to drag to); a 20 min clip shows 24 min.
const PAD_MIN = 4, PAD_MAX = 120;
let DEFAULT_LEN = 10;            // length of a new selection with nothing to size it (10 s, under the max), set on open
const memo = new Map();          // item key -> last {start, end, subs, …}: Back keeps it
const drafts = new Set();        // item keys whose clip was changed from a fresh open (for History's pill)
const saved = new Map();         // item key -> the last saved clip's settings, for Clip another part
let st = null;                   // the open Clip screen
let el = {};                     // its DOM nodes
let lastPaint = null;            // the last video frame painted: {t, at} (the preview cover lifts on it)

// ----- open -----

// again: arriving from the Done screen (Clip another part, or Back), so the
// last saved range comes back whatever else changed.
function show(item, again = false) {
  $app.innerHTML = `
      <div class="topnav">${item.fromAdmin ? `<a class="back" href="/admin" data-back-admin>‹ Admin</a>`
      : `<a class="back" href="#/">‹ ${item.fromSearch || (item.at && !item.quick) ? "Search" : "History"}</a>`}
        <span class="navtitle" id="navTitle"></span>
        <span class="draftbox" id="draftBox" hidden><span class="pill" id="draftPill">Draft</span>
          <button class="linkbtn" id="freshBtn" type="button">Reset</button></span></div>
      <div id="clip"></div>`;
  HomeScroll.on("clipbox");   // its own scroll box: the page never scrolls (core.js boxed, pageTo)
  const token = {};
  st = {token};
  frame(item);
  const lang = encodeURIComponent(Settings.get("dlgLang") || "eng");
  const url = item.library_key ? `/api/library/item/${item.library_key}?lang=${lang}`
    : item.session_key ? `/api/now-playing/${encodeURIComponent(item.session_key)}?lang=${lang}`
    : `/api/play/${item.row_id}?rating_key=${item.rating_key}&lang=${lang}`;
  const load = () => api(url)
    .then(d => {
      if (!st || st.token !== token) return;
      // Quick clip's Full editor on a session that has moved on to another
      // item (autoplay): the pick was on the previous one. Open that
      // one from the library, with the same times.
      if (item.expect_rk && d.rating_key != null && String(d.rating_key) !== String(item.expect_rk)) {
        const a = item.at;
        location.replace(`#/clip/lib/${item.expect_rk}?quick=1${a ? `&${a.exact ? "range" : "at"}=${a.start}-${a.end}` : ""}`);
        return;
      }
      // Clip another part / Adjust clip from a clip of a session that has
      // since moved on (autoplay): that clip's item, from the library, with
      // its settings (otherwise the new episode opens with the previous
      // one's times).
      const ld = again && item.session_key ? lastDone : null;
      const jrk = ld && ld.back === itemPath(item) && ld.job.rating_key;
      if (jrk && d.rating_key != null && String(d.rating_key) !== String(jrk)) {
        location.replace(`#/clip/lib/${jrk}?again=1`);
        return;
      }
      open(d, item, token, again);
    })
    .catch(e => {
      if (st && st.token === token) {
        if (!FindFull.isOn()) document.documentElement.classList.remove("findfull");
        const c = document.getElementById("clip");
        c.innerHTML = `<div class="msg err">${esc(e.message)}</div><button class="btn" type="button" id="clipRetry">Retry</button>`;
        c.querySelector("#clipRetry").addEventListener("click", () => { frame(item); load(); });
      }
    });
  load();
  return () => {
    dropScreenListeners();           // its document / window listeners, and the jump sheet
    // Its sheets live on <body>: gone with it when the leave isn't a route
    // change (Sign in after a 401 swaps the screen without one).
    OptSheet.drop(); DSheet.drop();
    if (st && st.ap && st.ap.audio) st.ap.audio.pause();
    Trim.drop();                     // the preview player's data (it's held until its address is let go)
    if (!FindFull.isOn()) document.documentElement.classList.remove("findfull");
    if (st && st.slideEnd) st.slideEnd();      // a mode switch mid-way: main stays clipped otherwise
    st = null; el = {}; resetSpacer();
    HomeScroll.off();
  };
}

// A listener on document or window that belongs to this Clip screen: taken
// off when the screen is left. Listeners that remove themselves only when
// their event next fires would keep each visit's screen (its nodes, lines
// and frames) in memory until a key press, tap or resize (measured:
// ~2,100 nodes and 110 listeners per visit).
// Kept outside st: Reset builds a new st on the same screen.
let screenOffs = [];
function onScreen(target, type, fn, opts) {
  target.addEventListener(type, fn, opts);
  screenOffs.push(() => target.removeEventListener(type, fn, opts));
}
function dropScreenListeners() {
  for (const off of screenOffs) off();
  screenOffs = [];
}

// The Clip screen's header: the same markup before and after the details
// are in, so a carried poster or line lands where it stays.
// The screen's frame while its details load (instead of a Loading pill,
// then the whole screen appearing at once). The parts the
// screen will open with, where they'll be, Loading inside Find's card (or
// in the preview pane when the screen opens on a clip): opening with
// nothing to start from on a phone (Find full screen), the title on the
// top row, the rough bar and the card; otherwise the header (when History
// knows the row), the stop-spot row's room, the pane when there's a clip,
// Find | Refine, the rough bar and the card. Not interactive; open()
// replaces it. A wrong guess (a stop spot History didn't know) only moves
// the card once.
function frame(item) {
  const c = document.getElementById("clip");
  if (!c) return;
  const row = historyRow(item);
  const pct = row ? Number(row.percent) : NaN;
  const stop = !!item.session_key || !!row && pct > 0 && pct < 90;   // makeMarker's rules, roughly
  const m0 = memo.get(itemKey(item));
  const sel = !!item.at || !!item.session_key || (drafts.has(itemKey(item)) && !!m0 && !m0.unset);
  // As the card's own lines-loading state draws it (paintReading), so the
  // word doesn't move when the card takes over.
  const wait = `<div class="dload"><p class="sk-wait">Loading${DOTS}</p><div class="readbar busy" aria-hidden="true"><i></i></div></div>`;
  const strip = `<div class="tlwrap sk" aria-hidden="true"><div class="strip"><div class="line"></div></div>
          <div class="strip-ends"><span>&nbsp;</span></div></div>`;
  const card = inner => `<div class="panes"><div class="dpanel sk" aria-hidden="true"><div class="dinner"><div class="sk-body">${inner}</div></div></div></div>`;
  // The header as it will be, or its room when History doesn't know the row.
  const BLANK = "data:image/gif;base64,R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw==";
  const when = item.session_key ? "Now playing" : row ? `Watched ${fmtWhen(row.watched)}` : "";
  const head = row ? headHtml(row.poster, row.title, row.label, when) : headHtml(BLANK, "\u00a0", "\u00a0", "");
  if (WIDE.matches) {
    c.innerHTML = `${head}<div class="sk-pane" aria-hidden="true">${wait}</div>`;
    return;
  }
  const stopRow = `<div class="pick-row sk" id="pickRowSk" aria-hidden="true"><span class="mkkey"><span class="mkline"><i class="approx"></i>Stopped</span></span></div>`;
  if (!sel) {
    // A stop spot opens full screen too, its row kept under the top row.
    document.documentElement.classList.add("findfull");      // as Find full screen will draw it; open() takes it off unless it's on
    const nt = document.getElementById("navTitle");
    if (nt) nt.textContent = row ? (row.label && row.media_type !== "movie" ? `${row.title} · ${row.label}` : row.title) : "\u00a0";
    c.innerHTML = (stop ? stopRow : "") + strip + card(wait);
  } else {
    c.innerHTML = `${head}
        ${sel ? `<div class="sk-pane" aria-hidden="true">${wait}</div>` : ""}
        <div class="strip-row withseg lenrow sk" aria-hidden="true" inert><span class="strip-left"></span><span class="segwrap">
          <div class="modeseg"><span class="seg-ind" aria-hidden="true"></span><button type="button" aria-checked="true">Find</button><button type="button" aria-checked="false">Refine</button></div></span></div>
        ${strip}${card(sel ? "" : wait)}`;
    const seg = c.querySelector(".modeseg");
    if (seg) slideSeg(seg, '[aria-checked="true"]', 0);
  }
  const p = c.querySelector(".dpanel.sk");
  if (p) p.style.height = `${Math.max(200, Math.round(pageH() - p.getBoundingClientRect().top - 24))}px`;   // as fitDlist leaves it (its floor, DLIST_MIN)
}
// The right side: the stop spot and End here when there is one, else the
// play state ("Now playing", "Watched …").
const headHtml = (poster, title, label, when, stop = "") => `
      <div class="head clip-head">
        <img class="poster cs" src="${esc(poster)}" alt="">
        <div class="meta">
          <div class="t">${esc(title)}</div>
          <div class="l">${esc(label)}</div>
        </div>
        ${stop ? `<div class="w hstop">${stop}</div>` : when ? `<div class="w">${esc(when)}</div>` : ""}
        <div class="l src" id="srcLine" hidden></div>
      </div>`;

// Season / Show jump: tapping the poster or
// title of an episode opens a small sheet with Season N and Show, to fix a
// wrong pick without going back to search. The clip in progress stays a
// draft, so Back restores it.
function bindJump(d0) {
  const d = d0.jump && {...d0, show_key: d0.jump.show_key, season: d0.jump.season};
  if (!d || !d.show_key) return;
  const head = document.querySelector("#clip .head");
  head.classList.add("jumpable");
  head.setAttribute("role", "button");
  head.setAttribute("tabindex", "0");
  head.setAttribute("aria-label", `${d.title}: go to the season or show`);
  // Clip options up: it closes and this opens in its place (not under
  // it). A sheet that leaves the screen replaces the one up; pickers opened
  // from a sheet stack on it. Its own Back step (the options sheet's, when
  // it takes that one's place).
  let box = null, step = null;
  const shut = (how = "close") => {
    if (!box) return;
    box.remove(); box = null;
    window.removeEventListener("hashchange", gone);
    removeEventListener("keydown", key);
    if (how === "close") step.close(); else if (how === "drop") step.drop();
    step = null;
  };
  const gone = () => shut("drop");
  const key = e => { if (e.key === "Escape") shut(); };
  let waiting = false;
  const open = () => {
    if (box || waiting) return;
    // The ⓘ's form closing on this same tap steps Back first: open once
    // that's landed, or the step back would take this sheet's.
    if (dviewNav.skip) {
      waiting = true;
      addEventListener("popstate", () => setTimeout(() => { waiting = false; open(); }), {once: true});
      return;
    }
    const take = OptSheet.handOff();
    const s = d.season, name = s == null ? "Season" : s === 0 ? "Specials" : `Season ${s}`;
    box = document.createElement("div");
    box.innerHTML = `<div class="sr-scrim" data-close="1"></div><div class="sr-sheet" role="dialog" aria-modal="true" aria-label="${esc(d.title)}">
        <div class="grab"></div><h2>${esc(d.title)}</h2><p class="sub">${esc(d.label)}</p>
        ${s == null ? "" : `<a class="si" href="#/show/${esc(d.show_key)}/${s}">${esc(name)}</a>`}
        <a class="si" href="#/show/${esc(d.show_key)}">Show</a></div>`;
    document.body.appendChild(box);
    const me = box;
    step = SheetStep.open(() => { if (box === me) shut("back"); }, take);
    box.addEventListener("click", e => {
      if (e.target.closest("[data-close]")) return shut();
      const a = e.target.closest("a.si");
      if (!a || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey) return;   // a new tab: the browser's own
      e.preventDefault();
      drafts.add(st.key); remember(); st.jumped = true;
      const href = a.getAttribute("href"), sp = step;
      shut("leave");
      sp.leave(href);
    });
    sheetSwipe(box.querySelector(".sr-sheet"), {head: ".grab, h2, .sub", close: () => { if (box === me) shut(); }});
    window.addEventListener("hashchange", gone);
    addEventListener("keydown", key);
    box.querySelector(".si").focus();
  };
  head.addEventListener("click", open);
  head.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); } });
  screenOffs.push(() => shut("drop"));     // the screen leaving without a route change
}

// A GIF's caption as the Caption card holds it: one caption over the whole
// clip comes back as that (it follows the edges again, while the clip still
// overlaps where it was made: `s`, `e`); anything else as custom timing.
// The job keeps the lines it was made with, not where they came from, so
// `back` carries the rows for loadCaption to compare with the range's
// dialogue once fetched: the same lines mean the caption was the dialogue,
// and it goes back to following it (otherwise a GIF's dialogue line,
// reopened with Adjust clip, rides along to a scene minutes away).
function gifCaptionBack(j) {
  const c = j.caption || [];
  const rows = c.map(l => ({start: l.start, end: l.end, text: l.text}));
  const back = {rows, s: j.start, e: j.end};
  if (!c.length) return {whole: "", back};
  if (c.length === 1 && Math.abs(c[0].start - j.start) < .15 && Math.abs(c[0].end - j.end) < .15) return {whole: c[0].text, s: j.start, e: j.end, back};
  return Object.assign(rows, {back});
}

// A finished clip's settings, shaped like an entry in `saved`.
function fromJob(ld, item, d) {
  // A clip of a session that moved on reopens from the library (show()).
  const moved = item.library_key && ld && ld.back && ld.back.startsWith("now/")
    && String(ld.job.rating_key) === String(item.library_key);
  if (!ld || (ld.back !== itemPath(item) && !moved)) return null;
  const j = ld.job, prev = saved.get(itemKey(item)) || {};
  // A GIF has no subtitles, resolution, audio or attribution of its own:
  // those come back as they were for this item (or the defaults), so
  // switching Adjust clip back to MP4 doesn't inherit 480p and no subtitles.
  if (j.format === "gif") {
    return {start: j.start, end: j.end, subs: prev.subs, subId: prev.subId, res: prev.res, audio: prev.audio,
            attrib: prev.attrib, mode: prev.mode, fmt: "gif",
            caption: gifCaptionBack(j)};
  }
  return {start: j.start, end: j.end, subs: j.sub_id != null,
          subId: j.sub_id != null ? j.sub_id : (d.subtitles.track ? d.subtitles.track.id : null),
          res: Math.min(j.height, maxRes(d)), audio: j.audio_index ?? d.audio.index,
          attrib: !!j.attrib, mode: prev.mode,
          fmt: "mp4", caption: null};
}

// The History row this item was opened from, when History has been read.
const historyRow = item => (item.row_id || item.fromHistory ? known.get(rowId({row_id: item.row_id, rating_key: item.library_key})) : null) || null;

function itemKey(item) {
  return item.library_key ? `lib:${item.library_key}`
    : item.session_key ? `now:${item.session_key}` : `row:${item.row_id}:${item.rating_key}`;
}

// Where watching stopped, shown in red on both bars:
//   Now playing   exact: the pause point
//   History row   Tautulli keeps only a whole-number percent, so the stop is
//                 within ±0.5% of it (a band); if Plex's resume point falls in
//                 that band it's the same stop, so it becomes an exact line.
//   Library item  Plex's resume point (exact), when partly watched.
//   No marker at 0% or from 90% on (finished; Plex counts 90% as watched).
function makeMarker(d, row, dur) {
  if (d.range) return {exact: true, t: d.range.end, label: `Paused at ${shortTime(d.range.end)}`};
  if (d.library_key) {
    return d.resume > 0 && d.resume < 0.9 * dur
      ? {exact: true, t: d.resume, label: `Stopped at ${shortTime(d.resume)}`} : null;
  }
  const p = row ? Number(row.percent) : NaN;
  if (!(p > 0 && p < 90)) return null;
  const lo = Math.max(0, (p - 0.5) / 100 * dur), hi = Math.min(dur, (p + 0.5) / 100 * dur);
  if (d.resume != null && d.resume >= lo - 5 && d.resume <= hi + 5) {
    return {exact: true, t: d.resume, label: `Stopped at ${shortTime(d.resume)}`};
  }
  const mid = Math.round((lo + hi) / 2);
  return {exact: false, lo, hi, t: mid, label: `Stopped around ${shortTime(mid)} (${p}% watched)`};
}

function open(d, item, token, again = false) {
  OptSheet.shut();                       // Reset or a new item under an open options sheet
  DSheet.shut();                         // and under the dialogue search (wide: it sits in the redrawn panel)
  DEFAULT_LEN = clipLen(limitsOf(d.limits).max_clip_seconds);
  const dur = d.duration;
  const key = itemKey(item);
  const row = historyRow(item);
  const marker = makeMarker(d, row, dur);
  const src = JSON.stringify(d.range);        // a new pause point beats a remembered range
  const m = memo.get(key);
  // Burn-in on a fresh open follows the setting; null = as the viewing had it.
  let start, end, subs = {on: true, off: false}[Settings.get("burnIn")] ?? null, dlgOpen = false, unset = false;
  let subId = d.subtitles.track ? d.subtitles.track.id : null;
  // Resolution: the gear's Default resolution (≤720p shipped), capped to the source and the account.
  const resMax = maxRes(d), res0 = Math.min(resPref(), resMax);
  let res = res0, audio = d.audio.index;
  // Editing mode: Find ("dialogue" inside the code) to find the moment, then
  // Refine ("timeline") to fine-tune. A draft keeps the mode it was left in.
  // Find, also without dialogue: its frames. Refine from the start only when
  // there is neither dialogue nor a file to take frames from.
  const mode0 = d.subtitles.dialogue != null || d.part_id != null ? "dialogue" : "timeline";
  let mode = mode0, dlgPick = null;
  // Attribution: on/off per clip, from the gear; the label itself is fixed.
  const at0 = Settings.get("attrib") === "on";
  let attrib = at0;
  // GIF export: MP4 on every fresh open; caption null = the clip's dialogue (as fetched).
  let fmt = "mp4", caption = null;
  // Nothing written for the voices heard and no signs track:
  // burn-in starts Off, and comes back on with voices that have text.
  let burnOffAuto = false;
  if (d.subtitles.start_off && !d.subtitles.pinned && (subs ?? d.subtitles.default_on)) { subs = false; burnOffAuto = true; }
  const fresh0 = {subs, subId: String(subId), res: res0, audio, attrib, fmt, caption};   // what a fresh open gives, for a reset
  // What a fresh open gives: Now playing, End on the pause point (being
  // paused right now is the clearest "clip this"). Anything else, nothing
  // selected yet, even with a stop spot (End isn't set on it: a stop is
  // often just where someone quit, or a rewatch marked watched after). The
  // stop still shows, the Dialogue list opens on it, and its End here sets
  // a selection ending there in one tap.
  if (marker && d.range) { end = Math.round(marker.t); start = end - DEFAULT_LEN; }
  else {
    // No selection:
    // Dialogue mode when there's dialogue to read, so the list is there to pick from.
    start = 0; end = DEFAULT_LEN; unset = true;
    if (d.subtitles.dialogue != null || d.part_id != null) mode = "dialogue";
  }
  const modeF = mode;                         // what a fresh open gives
  // A draft is only a clip changed by hand (range, burn-in, subtitle track, vault),
  // not just something recorded on the way, like opening Dialogue.
  const kept = m && m.src === src ? m : null;
  if (kept) dlgOpen = !!kept.dlgOpen;
  let draft = drafts.has(key) && !!kept && (kept.unset !== unset || (!unset && (kept.start !== Math.max(0, start) || kept.end !== end))
    || kept.subs !== subs || String(kept.subId) !== String(subId)
    || (kept.res ?? res0) !== res || (kept.audio ?? audio) !== audio || (kept.mode ?? modeF) !== mode || kept.dlgPick != null
    || (kept.attrib ?? at0) !== attrib
    || (kept.fmt ?? "mp4") !== fmt || (kept.caption ?? null) !== caption);
  let auto = null;
  if (draft) ({start, end, subs, subId, unset, res = res0, audio = d.audio.index, mode = modeF, dlgPick = null,
               attrib = at0, fmt = "mp4", caption = null, auto = null} = kept);
  // Clip another part: the clip just saved, even if playback has
  // moved on since. Not a draft: it was saved.
  const last = again ? (fromJob(lastDone, item, d) || saved.get(key)) : null;
  if (last) {
    ({start, end, subs, subId = d.subtitles.track ? d.subtitles.track.id : null, res = res0, audio = d.audio.index,
      mode = mode0, attrib = at0,
      fmt = "mp4", caption = null} = last);
    unset = false;
    draft = false;
    drafts.delete(key);
  }
  // From a search result's Clip button: that line set as the clip (with
  // Dialogue mode's padding), in Dialogue mode.
  if (item.at && !last && item.at.exact) {
    start = item.at.start; end = item.at.end;
    unset = false; draft = false; mode = "timeline";
  } else if (item.at && !last) {
    const pad = fmt === "gif" ? 0 : DLG_PAD;     // this clip's format (padS reads the clip before it)
    start = lineStart(item.at.start, item.at.pe, pad);
    end = item.at.ns != null ? cutEndAt(item.at.end, item.at.ns < 0 ? dur : item.at.ns, dur, pad) : item.at.end + pad;
    unset = false; draft = false; mode = "dialogue";
  }
  // A search result's version: opened in those voices, and so those lines.
  // A draft's Lines from another track pick was for its voices: dropped.
  if (item.at && !last && item.audio != null && (d.audio.tracks || []).some(t => t.index === item.audio)) { audio = item.audio; dlgPick = null; }
  let atSnap = item.at && !last && !item.at.exact ? {s: item.at.start, e: item.at.end} : null;
  start = Math.max(0, Math.min(start, dur - 1));
  end = Math.min(end, dur);
  if (end <= start) end = Math.min(dur, start + DEFAULT_LEN);
  // Held to the account's max length: Quick clip's Full editor pads a pick
  // its own way, and a draft or saved clip can predate a lowered max, so a
  // handed-over range could open up to 0.4 s over it, with Export greyed
  // and nothing saying why. End comes in.
  const maxLen = limitsOf(d.limits).max_clip_seconds;
  if (maxLen && end - start > maxLen + 1e-6) end = Math.min(dur, endWithin(start, maxLen));
  if (atSnap) atSnap = {...atSnap, s0: start, e0: end};
  // A caption kept by an older version is one block of text: one row over the clip.
  if (typeof caption === "string") caption = {whole: caption.trim()};
  // Restored from a finished GIF: compared with the dialogue once it loads (loadCaption).
  const capBack = caption && caption.back ? caption.back : null;
  if (capBack) { if (Array.isArray(caption)) caption = caption.slice(); else { caption = {...caption}; delete caption.back; } }
  // Row 1 (the strip) is always the whole timeline; row 2 is always zoomed
  // around the selection. Show all is only ever a manual choice.
  dropScreenListeners();             // Reset / Adjust open the screen again in place: the last build's go
  st = {token, d, item, key, src, dur, start, end, subs, dlgOpen, subId, res, audio, attrib, fmt, caption,
        capLines: null, capKey: null, capBack, draft, marker, unset, fresh0, zoom: true,
        // The edge the 10 s length filled in (the other one was placed):
        // a GIF switch re-fits it to GIF length (gifFit). Null: both placed.
        auto: draft ? auto : marker && !unset && !last && !item.at ? {edge: "start", t: start} : null,
        w0: 0, w1: dur, drag: null, thumbsOff: !d.part_id, exact: null, scrub: null, stripDragging: false,
        saving: false, confirm: null,
        // The burn-in track is a guess (no viewing named one, nor the clip
        // just saved): it follows the voices until picked by hand. A draft
        // keeps its own word for it (an older one without burnAuto: a pick).
        burnAuto: !d.subtitles.pinned && !last && (!draft || kept.burnAuto === true),
        burnOffAuto: !last && (draft ? kept.burnOffAuto === true : burnOffAuto),
        mode, linesBy: {}, dq: "", dcur: 0, dtapped: null, dlgPick, dshown: new Set(),
        ddrag: null, dgeo: null, ditems: null, vis: null, visTw: null, atSnap,
        fview: "lines", fbuilt: false, ftap: null};
  // The armed edge: Refine's arrow bar moves it and its grip stays blue.
  // End on opening (most nudges are to End); then whichever of Start or End
  // was last touched (a grip, a tab, Start here / End here on a clip, the
  // keys). A first pick doesn't change it (settle() puts it back), and a
  // tap elsewhere doesn't clear it.
  {
    const s0 = st;
    let lt = null;
    s0.armed = "end";
    Object.defineProperty(s0, "lastTouch", {enumerable: true, get: () => lt,
      set: v => { lt = v; if (v === "start" || v === "end") s0.armed = v; }});
  }
  // No dialogue track: Find shows the frames, if there are any to show.
  if (!dlgTrack()) { if (st.d.part_id != null) st.fview = "frames"; else if (st.mode === "dialogue") st.mode = "timeline"; }
  // Nothing picked (no pause point, draft selection or ?at= / ?range=):
  // Find full screen on phones until the first pick. With nothing to start
  // from, in the view last used (Frames to begin with). A stop spot too (in
  // the normal layout Refine would have nothing selected): on the lines, at
  // the stop, its row (End here) kept under the top row.
  st.findFirst = st.unset && st.mode === "dialogue" && !st.d.unclippable;
  if (st.findFirst && !st.marker && st.d.part_id != null && dlgTrack()) st.fview = Settings.get("findView") === "lines" ? "lines" : "frames";
  st.both = bothFits();
  if (FindFull.isOn()) FindFull.exit(true);   // Reset from inside it
  render();
  document.getElementById("clip").classList.toggle("both", st.both);
  rezoom();
  update();
  if (st.findFirst) FindFull.enter(true);
  // A library episode goes back to its show, on this season. Not when
  // reached through a Done screen History's Recent clips opened (Adjust clip,
  // Clip another part): back to History, where it started (‹ <show> would
  // be a screen never opened on the way).
  const back = document.querySelector(".topnav .back");
  const viaRecent = (item.prev || "").startsWith("#/done/") && !doneOrigin().startsWith("#/clip/");
  if (d.show_key && !item.fromAdmin && !viaRecent) {
    // Opened from that show's screen: back to it as it was (season, from=search).
    const prev = item.prev || "";
    back.href = prev.startsWith(`#/show/${d.show_key}`) ? prev : `#/show/${d.show_key}/${d.season}`;
    back.textContent = `‹ ${d.title}`;
  }
  // From search (a line, an episode or a movie): back to the results.
  if (item.fromAdmin) { /* ‹ Admin, as drawn: back to /admin's reports */ }
  else if (item.fromSearch || (item.at && !item.quick)) { back.href = "#/"; back.textContent = "‹ Search"; }
  else if (item.at || viaRecent || item.fromHistory) { back.href = "#/"; back.textContent = "‹ History"; }
  const box = document.getElementById("draftBox"), fresh = document.getElementById("freshBtn");
  box.hidden = !draft;
  document.getElementById("draftPill").hidden = !draft;   // Draft: left unsaved from before (not this visit's changes)
  // Reset returns to the stop/pause spot, or with no such spot to a fresh
  // editor with nothing selected (always shown).
  fresh.hidden = false;
  fresh.onclick = () => { memo.delete(key); drafts.delete(key); saved.delete(key); setAdjusting(null); open(d, item, token); };
  syncSave();      // the temporary-clip cap's line and greyed Export, from this open's limits
  roomWatch();
}

// ----- static layout (built once; update() moves things) -----

function render() {
  // A limit's red from the screen before (a hold at the max when Reset was tapped) doesn't carry over.
  { const c = document.getElementById("clip"); if (c) for (const a of ["data-lim", "data-lim-hold", "data-lim-fade"]) c.removeAttribute(a); }
  const {d, item} = st;
  const row = historyRow(item);
  // The red marker's key lives in the header, read before the timeline:
  // Now playing: replaces "Paused at"; history: a line under "Watched".
  const m = st.marker;
  const mkLine = m ? `<span class="mkline"><i class="${m.exact ? "exact" : "approx"}"></i>${esc(m.label)}</span>` : "";
  const when = item.session_key
    ? (d.ended ? "Playback ended" : "Now playing")
    : (row ? `Watched ${fmtWhen(row.watched)}` : "");
  const kind = d.media_type === "movie" ? "movie" : "episode";
  // File quirks are a footnote; the picture-shorter-than-listed one goes in
  // an ⓘ beside "Full movie" / "Full episode" instead (it's about that length).
  const isLen = n => /^The picture ends at /.test(n);
  const lenNote = (d.notes || []).find(isLen);
  const notes = (d.notes || []).filter(n => !isLen(n)).map(n => `<p class="note foot">${esc(n)}</p>`).join("");

  let body = "";
  if (d.unclippable) {
    // Said before any handles are set; nothing below is usable.
    // Only the owner sees the format's name ("Dolby Vision profile 5" means nothing to others).
    body = `<div class="msg err">${esc(Me.admin ? d.unclippable : "This video's format can't be clipped yet")}</div>`;
  } else {
    body = `
        <div class="pick-row" id="pickRow"${m ? "" : " hidden"}><span class="mkkey" id="mkKey">${mkLine}</span><button class="linkbtn" id="stopEndF" type="button" hidden>End here</button></div>
        <div class="tiles pane" id="tiles">
          <figure class="tile" id="tileS"><div class="tile-img"><img alt="Start frame" hidden><span class="tile-ph">Start</span><p class="tile-prompt over" hidden></p><div class="tile-pic"><div class="tile-attr" hidden></div></div><div class="tile-line" hidden><span></span></div><span class="tile-busy" hidden></span></div><figcaption><span class="cap-t"></span><span class="cap-dot" aria-hidden="true">·</span><button class="cap-k" type="button" data-w="s"></button></figcaption></figure>
          <figure class="tile" id="tileE"><div class="tile-img"><img alt="End frame" hidden><span class="tile-ph">End</span><div class="tile-pic"><div class="tile-attr" hidden></div></div><div class="tile-line" hidden><span></span></div><span class="tile-busy" hidden></span></div><figcaption><span class="cap-t"></span><span class="cap-dot" aria-hidden="true">·</span><button class="cap-k" type="button" data-w="e"></button></figcaption></figure>
          <div class="vp" id="vpLayer" hidden>
            <video class="vp-vid" id="vpVid" muted playsinline preload="auto" disablepictureinpicture disableremoteplayback></video>
            <canvas class="vp-cover" id="vpCover" aria-hidden="true" hidden></canvas>
            <div class="vp-cap" id="vpCap" aria-hidden="true" hidden><p></p></div>
            <p class="vp-wait" id="vpWait" role="status" hidden></p>
            <div class="vp-bar" id="vpBar" hidden></div></div>
          <span class="vpicon" id="vpIcon" aria-hidden="true"></span>
          <button class="vpplay" id="vpPlay" type="button" aria-label="Play preview" hidden><svg class="tri" viewBox="0 0 24 24" width="30" height="30" aria-hidden="true"><path d="M8 5.5v13l10.5-6.5z" fill="currentColor"/></svg><svg class="ring" viewBox="0 0 24 24" width="30" height="30" aria-hidden="true"><circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" stroke-opacity=".25" stroke-width="2.5"/><path d="M12 3a9 9 0 0 1 9 9" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"/></svg><span class="vpp" aria-hidden="true"></span></button>
          <button class="xpbtn" id="vpExp" type="button" aria-label="Expand" hidden>${XP_ICON.exp}</button>${xpButtons()}
          <div class="xpprog" id="vpProg" aria-hidden="true"><div class="xptrack"><i></i></div><div class="xptimes"><span></span><span></span></div></div>
        </div>
        <div class="pline" id="pLine" hidden><button class="pl-go" type="button"><span class="ic">${SW_LINES(18)}</span><span class="tag"></span><span class="tx"></span></button><button class="pl-warn" type="button" aria-haspopup="true" hidden><svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true"><path d="M12 3.4 21.6 20.4H2.4z" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"/><path d="M12 9.2v5" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/><circle cx="12" cy="17.2" r="1.3" fill="currentColor"/></svg></button><span class="pl-act" hidden></span></div>
        <div class="exact" id="exactBox"></div>
        <div class="strip-row withseg lenrow"><span class="strip-left"><span class="strip-label" id="lenLabel">Full ${kind}</span>
          <span class="checks" id="checks" role="group" aria-label="Check the cut" hidden>
            <button type="button" id="chkS" class="chk-rp" aria-label="Play from Start"><svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><path d="M4.6 12a7.4 7.4 0 1 0 2.2-5.25" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round"/><path d="M4.4 3.6v4.6H9" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"/></svg></button><button type="button" id="chkE" class="chk-end" aria-label="Check ending: play up to End">Check<br>ending</button></span></span>
          <span class="lenmid" id="clipLenRow" hidden><b id="clipLen"></b></span><span class="segwrap" id="segwrap">${segHtml()}
          <span class="unavail" id="unavail" hidden>${unavailHtml()}</span></span></div>
        <div class="tlwrap" id="tlwrap">
        <div class="strip" id="strip" tabindex="0" role="slider"
             aria-label="Selection in the full ${kind}" title="Tap or drag to move the selection">
          <div class="line"></div><div class="win" id="win"></div><div class="sel" id="ssel"></div>
          <div class="mk" id="mkStrip" hidden></div>
          <div class="scrubmk" id="scrubMk" hidden></div>
        </div>
        <div class="strip-ends" id="stripEnds"><span aria-hidden="true">0:00</span><span class="strip-label">Full ${kind}${lenNote ? `<button class="infobtn sm"
            id="lenInfo" type="button" aria-label="About this length" aria-expanded="false" aria-controls="lenPop"><svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true">
            <circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" stroke-width="2"/>
            <path d="M12 11v6M12 7.5v.5" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/></svg></button>` : ""}</span><span aria-hidden="true">${shortTime(st.dur)}</span>
          ${lenNote ? `<p class="note exact-pop len-pop bubble" id="lenPop" role="note" hidden>${esc(lenNote)}</p>` : ""}</div>
        <p class="unset-hint" id="unsetMsg" hidden></p>
        <div class="panes" id="panes">
        <div class="detail" id="detail">
        <div class="det-head" id="detHead"><span id="detRange"></span>
          <button class="linkbtn" id="zoomBtn" type="button"></button></div>
        <div class="tl" id="tl">
          <div class="track film" id="track" aria-hidden="true"><i class="sp t"></i><i class="sp b"></i>
            <div class="pics" id="filmPics"></div><div class="pics xfade" id="filmGhost"></div><div class="plainin" id="filmIn" hidden></div>
            <div class="shim" id="filmShim"></div>
            <div id="filmCuts"></div>
            <div class="fout l" id="filmOutL"></div><div class="fout r" id="filmOutR"></div></div>
          <div class="railbox" aria-hidden="true"><div class="rail t" id="railT"></div><div class="rail b" id="railB"></div></div>
          <div class="ruler" id="ruler" aria-hidden="true"></div>
          <span class="magtag" id="magTag" aria-hidden="true">Magnified</span>
          <div class="snapticks" id="snapTicks" aria-hidden="true"></div>
          <div class="span" id="span" tabindex="0" role="slider" aria-label="Playhead"></div>
          <div class="mk" id="mkTl" hidden></div>
          <div class="playhead" id="playhead" hidden></div>
          <div class="handle start" id="hStart" data-which="start" tabindex="0" role="slider"
               aria-label="Start"><span class="stick"></span><span class="tab">Start</span><span class="tbub" aria-hidden="true"></span></div>
          <div class="handle end" id="hEnd" data-which="end" tabindex="0" role="slider"
               aria-label="End"><span class="stick"></span><span class="tab">End</span><span class="tbub" aria-hidden="true"></span></div>
        </div>
        <div class="det-foot"><div class="det-dlg" id="detDlg" hidden></div>
          <button class="magnet" id="magnetBtn" type="button" aria-label="Snapping" aria-pressed="true"><svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true"><path d="M6.2 3v9a5.8 5.8 0 0 0 11.6 0V3" fill="none" stroke="currentColor" stroke-width="4.2"/><path class="pole" d="M3.5 7.4h5.4M15.1 7.4h5.4" stroke-width="1.6"/></svg></button>
          <div class="stepbar" id="stepBar" role="group" aria-label="Step the blue edge"><button type="button" data-k="snap" data-d="-1"><svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><path d="M6.5 6v12M17 6l-6 6 6 6" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg></button><button type="button" class="nudge" data-k="nudge" data-d="-1"><svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path d="M15 6l-6 6 6 6" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg></button><button type="button" class="nudge" data-k="nudge" data-d="1"><svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true"><path d="M9 6l6 6-6 6" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg></button><button type="button" data-k="snap" data-d="1"><svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><path d="M17.5 6v12M7 6l6 6-6 6" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg></button></div>
          <span class="magnote" id="magNote" role="status" aria-live="polite"></span></div>
        </div>
        ${dpanelHtml()}
        </div>
        </div>
        <div class="bar-fill" id="barFill" aria-hidden="true"></div>
        <div id="afterSel">
        <p class="note giflim" id="gifLim" hidden><span id="gifLimText"></span>
          <button class="linkbtn" id="gifTrim" type="button">Trim to 10 s</button></p>
        <div class="optwrap"><div class="optrow">
        <button class="optsum" id="optSum" type="button" aria-expanded="false" aria-haspopup="dialog"
                aria-label="Clip options"><span id="advSum"></span><b class="estsum" id="estSum"></b>
          <svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true"><path d="M4 7h9M17 7h3M4 17h3M11 17h9"
            stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/><circle cx="15" cy="7" r="2.3" fill="none"
            stroke="currentColor" stroke-width="2.2"/><circle cx="9" cy="17" r="2.3" fill="none" stroke="currentColor"
            stroke-width="2.2"/></svg></button></div>
        <div class="optcard adv" id="adv" role="dialog" aria-label="Clip options" hidden>
          <div class="adv-body" id="advBody">
          <section class="capcard" id="capCard" aria-label="Caption" hidden>
            <div class="cap-head"><b>Caption</b><span id="capSt"></span></div>
            <div class="cap-timing" id="capTiming">
              <div class="cap-sub">Text and timing</div>
              <ol class="cap-rows" id="capRows"></ol>
              <button class="linkbtn cap-add" id="capAdd" type="button">Add caption</button>
            </div>
          </section>
          <label class="trackpick" id="audioRow" hidden><span>Audio track</span>
            <span class="sel-wrap"><select id="audioSel" data-pick></select></span></label>
          <label class="trackpick" id="trackRow" hidden><span>Subtitles</span>
            <span class="sel-wrap"><select id="trackSel" data-pick></select></span></label>
          <label class="opt" id="resRow">
            <span class="opt-text"><b>Resolution</b><span id="resDesc"></span></span>
            <span class="sel-wrap pick"><select id="resSel" data-pick></select></span>
          </label>
          <label class="opt" id="atRow">
            <span class="opt-text"><b>Attribution</b><span id="atDesc"></span></span>
            <input type="checkbox" id="atSwitch" class="switch" role="switch">
          </label>
          <div class="opt setdef" id="defRow" hidden></div>
          <div class="opt sframe" id="sfRow">
            <span class="opt-text"><b>Save frame</b><span id="sfDesc"></span></span>
            <button class="btn sm" id="sfBtn" type="button">Save</button>
          </div>
          </div>
        </div>
        </div>
        <section class="opts" aria-label="Export">
          <div class="confirm" id="confirmBox" hidden role="alertdialog" aria-labelledby="confirmText">
            <p id="confirmText"></p>
            <div class="btnrow">
              <button class="btn" id="confirmNo" type="button">Cancel</button>
              <button class="btn primary" id="confirmYes" type="button">Export anyway</button>
            </div>
          </div>
          <div class="watchrow" id="watchRow">
            <span class="edgechip fmtchip" id="fmtChip" role="group" aria-label="Format"><button type="button" data-fmt="mp4" aria-pressed="true">Video</button><button type="button" data-fmt="gif" aria-pressed="false">GIF</button><span class="seg-ind" aria-hidden="true"></span></span>
            <button class="btn primary" id="saveBtn" type="button">Export / Share</button>
          </div>
          <p class="note err" id="roomNote"></p>
          <p class="note err" id="saveErr"></p>
        </section>
        </div>
        <div class="bar-end" id="barEnd" aria-hidden="true"></div>`;
  }

  if (!FindFull.isOn()) document.documentElement.classList.remove("findfull");   // the loading frame's (frame())
  document.getElementById("clip").classList.toggle("hdrthumb", !!d.hdr);
  // Find full screen hides the header, so the title rides the top row there.
  const nt = document.getElementById("navTitle");
  if (nt) nt.textContent = d.label && d.media_type !== "movie" ? `${d.title} · ${d.label}` : d.title;
  const stopHead = m && !d.unclippable ? `${mkLine}<button class="linkbtn" id="stopEnd" type="button" hidden>End here</button>` : "";
  document.getElementById("clip").innerHTML = `${headHtml(d.poster, d.title, d.label, when, stopHead)}
      ${d.unclippable ? notes : ""}${body}${d.unclippable ? "" : notes}`;

  for (const id of ["audioRow", "audioSel", "srcLine", "mkKey", "pickRow", "stopEnd", "stopEndF", "lenLabel", "zoomBtn",
                    "trackRow", "trackSel", "adv", "advSum", "optSum", "saveBtn", "roomNote", "saveErr",
                    "confirmBox", "confirmText", "confirmYes", "confirmNo",
                    "mkStrip", "mkTl", "unsetMsg", "stripEnds", "filmPics", "filmGhost", "filmShim", "filmIn", "filmCuts", "filmOutL", "filmOutR", "railT", "railB", "resSel", "resDesc", "atSwitch", "atDesc", "tlwrap", "strip", "win", "ssel", "tl",
                    "afterSel", "barFill", "detail", "detHead", "detRange", "clipLen", "clipLenRow", "estSum", "watchRow", "playhead", "tl", "hStart", "hEnd", "panes", "unavail", "modeseg", "detDlg", "magnetBtn", "magNote", "stepBar", "magTag",
                    "tileS", "tileE", "checks", "chkS", "chkE", "tiles", "vpExp", "vpProg", "vpLayer", "vpVid", "vpWait", "vpBar", "vpIcon", "vpPlay", "sfBtn", "sfDesc", "track", "ruler", "snapTicks", "span", "hStart", "hEnd", "scrubMk",
                    "exactBox", "pLine", "fmtChip", "capCard", "capSt", "capTiming", "capRows", "capAdd", "advBody", "sfRow", "vpCap", "vpCover", "resRow",
                    "atRow", "defRow", "gifLim", "gifLimText", "gifTrim"]) {
    el[id] = document.getElementById(id);
  }
  renderSrc();
  bindJump(d);
  if (d.unclippable) return;
  watchBar();
  buildAudioPicker();
  buildTrackPicker();
  bindDialogue();
  bindFrames();
  bindFindFrames();
  imgReadInit();
  setupDialogue();
  renderSubs();
  autoFitBurn();                 // a search hit opened in other voices than the server picked for
  buildResPicker();
  buildAttrib();
  buildFormat();
  bindOptCard();
  renderAdvSum();
  el.saveBtn.addEventListener("click", () => save(false));
  el.chkS.addEventListener("click", () => apCheck("start"));
  el.chkE.addEventListener("click", () => apCheck("end"));
  bindFilm();
  el.confirmYes.addEventListener("click", () => save(true));
  el.confirmNo.addEventListener("click", () => { barSwap(() => { st.confirm = null; syncSave(); }); el.saveBtn.focus(); });

  // One thumbnail loader per frame box: A follows Start, B follows End.
  st.thumbS = {tile: el.tileS, want: null, busy: false, loaded: null};
  st.thumbE = {tile: el.tileE, want: null, busy: false, loaded: null};

  el.zoomBtn.addEventListener("click", animateZoom);
  for (const b of [el.stopEnd, el.stopEndF]) if (b) b.addEventListener("click", stopEnd);
  bindTimeline();
  bindStrip();
  bindMagnet();
  bindStepBar();
  // A tap anywhere on the pane plays or pauses (waiting for a render, it
  // cancels): the play glyph on it is an indicator, not the only target
  // (the rest of the pane as a hide/show toggle would cost a second tap).
  // An exact frame is Save frame in Clip options.
  const tapPane = () => { if (!st.unset && !st.d.unclippable) apPlay(); };
  // Expanding plays (Expand shows whenever there's a selection).
  // Through Expand's onOpen: a listener on the button itself would never
  // run (Expand stops the click on the way down).
  if (el.vpExp) el.tiles.xpOpts = {tick: xpPaneTick, space: tapPane,
    onOpen: () => { if (!st.unset && !st.d.unclippable && !(st.ap && (st.ap.playing || st.ap.waiting))) apPlay(); },
    aspect: () => (el.vpVid.videoWidth ? el.vpVid.videoWidth / el.vpVid.videoHeight : 16 / 9), onChange: () => requestAnimationFrame(() => { capOverNow(); xpPaneTick(); })};
  bindPaneSwipe();
  // The seek the cover was put up for has landed: it lifts once the frame
  // asked for has painted (the stale frame, if any, painted before this).
  el.vpVid.addEventListener("seeked", vpCoverLanded);
  // A seek that never lands is noticed and put right (seekWatch).
  el.vpVid.addEventListener("seeking", () => seekWatch());
  el.vpVid.addEventListener("seeked", seekLanded);
  // The last frame painted (for vpCoverLanded: the seek's frame can paint before "seeked" fires).
  if (typeof el.vpVid.requestVideoFrameCallback === "function") {
    const vid = el.vpVid, paint = (now, md) => {
      if (el.vpVid !== vid) return;
      lastPaint = {t: md.mediaTime, at: performance.now()};
      vid.requestVideoFrameCallback(paint);
    };
    vid.requestVideoFrameCallback(paint);
  }
  // An edge frame wanted while a seek was landing: take up the latest.
  el.vpVid.addEventListener("seeked", () => {
    // A seek can land after the Clip screen was left (st cleared), and
    // reading st.vpLoaded would throw (seen on Android and iPhone).
    if (!st) return;
    const v = st.vpLoaded;
    if (!v || !st.vpEdge || st.edgeWant == null || !el.vpVid.paused) return;
    if (Math.abs(el.vpVid.currentTime - (st.edgeWant - v.start)) > .02) vpSeek(el.vpVid, st.edgeWant - v.start, "edge (next)");
  });
  el.sfBtn.addEventListener("click", saveFrame);
  for (const t of [el.tileS, el.tileE]) {
    t.querySelector(".tile-img").addEventListener("click", tapPane);
  }
  const li = document.getElementById("lenInfo"), lp = document.getElementById("lenPop");
  if (li && lp) {
    const lpop = open => { lp.hidden = !open; li.setAttribute("aria-expanded", String(open)); };
    li.addEventListener("click", () => lpop(lp.hidden));
    onScreen(document, "pointerdown", e => {
      if (!lp.hidden && !lp.contains(e.target) && !li.contains(e.target)) lpop(false);
    });
  }
}

export const Clip = {show};

export {
  DEFAULT_LEN, drafts, el, lastPaint, memo, onScreen, PAD_MAX, PAD_MIN, saved, st
};
