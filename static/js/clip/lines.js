// Media Clips: Clip screen, Find: the lines view (wiring, list, box, tapping, dragging) and stills.

import {endToRefine, fClipY, FindFull, fPaint, fScrollSmooth, fScrollTo, fScrub, fSet, fv, playSync, topRoom} from "./frames.js";   // load order
import {$app, ActPop, Bubble, esc} from "../core.js";
import {OUT_OF_SYNC, TrackPick} from "../trackpick.js";
import {Me} from "../account.js";
import {api, itemParams, langName, Settings, shortTime} from "../util.js";
import {DOTS, indexNext, Motion} from "../shared.js";
import {findIn, markMatches, slideSeg, SW_FRAMES} from "../ui.js";
import {drafts, el, onScreen, st} from "./clip.js";
import {
  audioMain, audioTags, audioTrack, burnTracks, curTrack, drawSubsOnStills, dVoicesPill, fillAudioPicker,
  fillTrackPicker, lang3, langCode, renderSubs, sdhTrack, setupDialogue, subNotes, subsOn, subTags, syncMark,
  tagPills, trackLabel
} from "./tracks.js";
import {paneFrame, renderAdvSum} from "./preview.js";
import {
  applyAnalysis, fmtEta, isGif, loadLines, OptSheet, renderLines, syncSave
} from "./export.js";
import {
  applyPicked, defLen, dragStop, endReframe, fillNow, firstPick, fitDlist, fitFill, limFlash, limHold, lims, reframe, remember, rezoom, setTail,
  settle, stopEnd, stripBox, tapLimit, tlBar, update
} from "./range.js";
import {previewTile, Step, stepTap, updateTiles} from "./refine.js";
import {
  allMatches, altHtml, ARC, BAR, CUT_TOL, cutAfter, cutBefore, cutByEnd, cutByStart, dAvailChanged, dlgData,
  dlgMode, dlgStrip, dlgTrack, DSheet, edgeCuts, emptyTrack, findOk, fmt1, fmtDur, gapS, inClip, INSET,
  isClean, langNorm, langOk, linesOf, otherHits, otherVersions, padLater, r10, RAD, FR_STEP, splitTracks,
  subAction, textLang, textTracks, trackInfo
} from "./find.js";
import {Nav} from "../main.js";

// ----- wiring (once per Clip screen) -----

let subOutBound = false;          // the missing-subtitles sheet's outside-tap listener (once per page)

function bindDialogue() {
  dview = null;                            // per screen (otherwise a form left open on leaving survives into the next)
  dviewNav = {pushed: false, skip: false};
  for (const id of ["dvoices", "dsearchRow", "dsearchBtn", "dfloat", "dbody", "djumpUp", "djumpDown", "dpanel", "dinfoTop", "dinfoRep", "dinfoMain", "dinfoSub", "dinfoBtn", "dinfoPop", "dq", "dqx", "dcount", "dprev", "dnext", "dnone", "dscroll",
                    "dstate", "dwrap", "dlist", "dbox", "tabS", "tabE", "dframesBtn", "dswitch", "dswIc", "dswWord", "dstep", "swPop", "dfscroll", "dframes", "dfullBtn", "dplayBtn", "dfsel", "dfghost", "ftabS", "ftabE"]) {
    el[id] = document.getElementById(id);
  }
  el.modeseg.addEventListener("click", e => {
    const b = e.target.closest("button[data-mode]");
    if (b) setMode(b.dataset.mode);
  });
  el.strip.classList.toggle("dlgmode", dlgStrip());
  const dt = dlgTrack();
  if (dt) loadLines(dt.id);
  // Lines that didn't load (an error, or no answer in LINES_WAIT): Retry
  // asks again (without it the screen sits on one line with nothing saying
  // why).
  el.dstate.addEventListener("click", e => {
    if (!e.target.closest("[data-lines-retry]")) return;
    const t = dlgTrack();
    if (!t) return;
    delete st.linesBy[String(t.id)];
    loadLines(t.id);
    dRender();
  });
  dNotes();

  // The panel's search: typing happens in a sheet over the whole screen
  // (DSheet), so the keyboard never moves the page. After a pick, the field
  // at the card's top holds the query read-only, with the count and ▴ ▾ to
  // step through matches (only that); tapping the text reopens the sheet to
  // edit it; ✕ clears it.
  for (const n of [el.dqx, el.dprev, el.dnext]) n.addEventListener("pointerdown", e => e.preventDefault());
  el.dsearchBtn.addEventListener("click", () => DSheet.open());
  el.dqx.addEventListener("click", dSearchClose);
  el.dprev.addEventListener("click", () => dStep(-1));
  el.dnext.addEventListener("click", () => dStep(1));
  el.dq.addEventListener("pointerdown", e => e.preventDefault());
  el.dq.addEventListener("click", () => DSheet.open());
  el.dq.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); DSheet.open(); } });
  el.dlist.addEventListener("click", dOnList);
  // The export bar's filler follows the panel's height: the lines arrive
  // after the first layout (otherwise a blank band shows with nothing selected).
  if (window.ResizeObserver) {
    const panel = el.dpanel, ro = new ResizeObserver(() => { if (!panel.isConnected) ro.disconnect(); else { fitFill(); fitDlist(); } });
    ro.observe(panel);
    // And the lines row above the bar wraps and unwraps, and the bar's
    // height changes with its rows. The pane and the box under it too (on a
    // wide screen the box grows 0.4 px when the font arrives, after the
    // filler is sized, and the page would end past the screen).
    for (const n of [el.detDlg, el.afterSel, el.pLine, el.tiles]) if (n) ro.observe(n);
  }
  // ⓘ: the track notes in a small popover; closed by ⓘ again or a tap elsewhere.
  const infoPop = open => {
    if (!open) dSub(null);                 // a form left open doesn't come back next time
    el.dinfoPop.hidden = !open;
    el.dinfoBtn.setAttribute("aria-expanded", String(open));
  };
  el.dinfoBtn.addEventListener("click", () => infoPop(el.dinfoPop.hidden));
  el.dinfoPop.addEventListener("click", e => {
    const v = e.target.closest("[data-dview]");
    if (v && !v.disabled) return dSub(v.dataset.dview);
    if (e.target.closest("[data-dback]")) dSub(null);
  });
  // Android Back inside a form: back to the main view, not off the screen.
  // Bound to this screen's node, so the listener goes with it.
  const pop = el.dinfoPop, nav = dviewNav;
  const dviewPop = () => {
    if (!pop.isConnected || nav !== dviewNav) { removeEventListener("popstate", dviewPop); removeEventListener("hashchange", dviewDrop); return; }
    if (nav.skip) { nav.skip = false; return; }
    // Back onto the form's own entry: a sheet opened from the form (Track
    // is, For voices) closing itself, not a Back off the form (otherwise
    // picking Dialogue under Track is closes the form, and Save label saves
    // Not labelled).
    if (history.state && history.state.dview) return;
    if (dview) { nav.pushed = false; dSub(null, true); }
  };
  // Another route (an export landing on Done, a keyboard Back link): the
  // form goes without touching history, as DSheet's drop.
  const dviewDrop = () => {
    if (nav === dviewNav && dview) { nav.pushed = false; dSub(null, true); }
    if (!pop.isConnected || nav !== dviewNav) { removeEventListener("popstate", dviewPop); removeEventListener("hashchange", dviewDrop); }
  };
  addEventListener("popstate", dviewPop);
  addEventListener("hashchange", dviewDrop);
  onScreen(document, "pointerdown", e => {
    if (!el.dinfoPop || !el.dinfoPop.isConnected) return;
    if (!el.dinfoPop.hidden && !el.dinfoPop.contains(e.target) && !el.dinfoBtn.contains(e.target)) infoPop(false);
  });
  for (const b of [el.djumpUp, el.djumpDown]) b.addEventListener("click", () => dJumpTo_(b.dataset.to));
  // The box under the pane: its line opens Find there; the warning, the cut-off bubble.
  if (el.pLine) {
    el.pLine.querySelector(".pl-go").addEventListener("click", plOpen);
    const w = el.pLine.querySelector(".pl-warn");
    w.addEventListener("click", e => { e.stopPropagation(); cutPop(w); });
  }
  st.dsOpen = !!st.dq;
  dSearchRow();
  el.dscroll.addEventListener("scroll", dScrub, {passive: true});
  dWireTab(el.tabS);
  dWireTab(el.tabE);

  for (const box of [el.unavail, el.detDlg, el.swPop, el.pLine].filter(Boolean))
    box.addEventListener("click", e => {
      const i = e.target.closest("[data-subinfo]");
      if (i) return subPopToggle(i);
      const a = e.target.closest("[data-subreq], [data-notcomm], [data-frreq], [data-bothreq]");
      if (a) subAction(a);
      const nx = e.target.closest("[data-idxnext]");
      if (nx && !nx.disabled) {
        const err = nx.closest(".subpop").querySelector(".subpop-err");
        nx.disabled = true;
        indexNext(st.d.rating_key)[0].run().then(t => { nx.textContent = t; err.textContent = ""; },
                                                  x => { nx.disabled = false; err.textContent = x.message; });
      }
    });
  // A tap anywhere else closes the missing-subtitles sheet (one listener
  // for the page's life, not one per Clip screen).
  if (!subOutBound) {
    subOutBound = true;
    document.addEventListener("pointerdown", e => {
      // Not a tap on its ⓘ or on the greyed Find: those toggle it on click
      // (closing here and reopening on the click a moment later flashes it).
      const find = el.modeseg && el.modeseg.querySelector('[data-mode="dialogue"][aria-disabled]');
      document.querySelectorAll(".subpop:not([hidden])").forEach(p => {
        const b = p.previousElementSibling;
        if (!p.contains(e.target) && !(b && b.contains(e.target)) && !(find && find.contains(e.target))) {
          p.hidden = true;
          if (b && b.id === "dframesBtn") b.removeAttribute("aria-expanded");
          else if (b) b.setAttribute("aria-expanded", "false");
        }
      });
    });
  }
}

// Find <-> Refine (slideModes: a short shared-axis move). The mode is part
// of the draft.
const WIDE = matchMedia("(min-width: 680px)");
// Both panes whenever Find has something to show, dialogue or frames.
const bothFits = () => !!st && !!st.d && WIDE.matches && findOk() && !st.d.unclippable;
// Crossing the width (or the dialogue track coming or going): lay out again.
function layoutCheck() {
  if (!st || !st.d || !el.modeseg) return;
  const b = bothFits();
  if (b === !!st.both) return;
  if (st.slideEnd) st.slideEnd();
  endReframe();
  requestAnimationFrame(() => OptSheet.fit());   // the sheet follows the pane's column
  st.both = b;
  document.getElementById("clip").classList.toggle("both", b);
  el.strip.classList.toggle("dlgmode", dlgStrip());
  if (dlgStrip() && st.lastTouch === "strip") { st.lastTouch = null; applyPicked(); }
  st.dgeo = null; st.dspan = null; st.bandC = null; st.dcentered = false; st.vis = null;
  setupDialogue();
  rezoom();
  update();
  if (dlgMode()) { dCenterSel(); dScrub(); }
  // Back to a phone width with nothing picked: Find in full screen again,
  // as when opened that way (otherwise, after wide and back, the full-screen
  // button and a way to an empty Refine show).
  if (!b && st.unset && !st.marker && !st.d.unclippable) {
    if (st.mode !== "dialogue") setMode("dialogue", false);
    FindFull.enter(true);
  }
}
WIDE.addEventListener("change", () => layoutCheck());

// A switch's highlight as its own piece (Timeline | Dialogue's orange,
// Start | End's grey): under the chosen button, rounded like the box at
// rest too; given a duration, it glides there from where it was.
// Timeline | Dialogue uses the cards' timing and curve, so the tap reads
// as moving them.
const segInd = (slide = false) => slideSeg(el.modeseg, '[aria-checked="true"]', slide ? Motion.ms("move") : 0);

// The missing-subtitles popover: a tap on its ⓘ or on the greyed Find
// opens it, another closes it; a tap anywhere else closes it (below).
function subPopToggle(i = el.unavail.querySelector("[data-subinfo]")) {
  const pop = i && i.nextElementSibling;
  if (!pop) return;
  pop.hidden = !pop.hidden;
  i.setAttribute("aria-expanded", String(!pop.hidden));
}

function setMode(m, animate = true) {
  if (m === "dialogue" && !findOk()) return subPopToggle();   // the greyed Find
  if (m === st.mode) return;
  st.dtapped = st.ftap = null;                       // the action bubble stays with Find
  if (st.dpop || st.fpop) { st.dpop = st.fpop = false; ActPop.hide(); }
  if (st.slideEnd) st.slideEnd();
  endReframe();
  const old = st.mode === "dialogue" ? el.dpanel : el.detail;
  const oldScroll = el.dscroll.scrollTop;
  // Where things are before the switch, for the slide.
  const moving = animate && !st.unset && !st.both && !Motion.reduced();
  const before = moving && {
    panes: el.panes.getBoundingClientRect().top,
    oldTop: old.getBoundingClientRect().top,
    // The status row in the Refine card's footer (unused: renderLines keeps
    // it hidden). If it showed, hiding it before the slide would shrink the
    // leaving card, so it's put back for the slide.
    dlgRow: old === el.detail && !el.detDlg.hidden,
  };
  st.mode = m;
  drafts.add(st.key);
  remember();
  el.modeseg.querySelectorAll("button").forEach(b => b.setAttribute("aria-checked", String(b.dataset.mode === m)));
  segInd(animate && !st.both);
  el.strip.classList.toggle("dlgmode", dlgStrip());
  // The strip isn't an input in Dialogue mode, so it doesn't stay blue there.
  if (dlgStrip() && st.lastTouch === "strip") { st.lastTouch = null; applyPicked(); }
  st.dgeo = null;
  st.dspan = null;
  st.bandC = null;
  st.dcentered = false;
  // The Dialogue box is painted from where it was the last time Dialogue
  // was open; easing from there makes it visibly catch up mid-slide after
  // a Timeline edit. The two modes show one selection, so the incoming one
  // is drawn straight in place.
  st.vis = null;
  st.visTw = null;
  st.modeAt = performance.now();     // extras (line buttons, flags) appear, not grow, while it lands
  if (m === "dialogue" && dlgTrack()) loadLines(dlgTrack().id);
  else rezoom();
  setupDialogue();
  renderSubs();
  update();
  if (m === "dialogue") { dCenterSel(); dScrub(); }
  if (!before) return;
  // Dialogue is on the switch's left, so it comes in from the left.
  slideModes(old, m === "dialogue" ? el.dpanel : el.detail, m === "dialogue" ? -1 : 1, before, oldScroll);
}

// Find ⇄ Refine: a shared-axis move. The leaving card fades out moving 30 px
// toward the side it goes; the incoming one fades in from 30 px on the other
// side. Short, so the left / right of the switch still reads (the wide
// layout has Find on the left) without a full-width slide (412 px in 420 ms,
// peaking near 3.4 px/ms). Each card keeps its own tail. Everything below
// the rough bar's row eases by the height it adds or takes away.
function slideModes(old, nw, dir, before, oldScroll) {
  const mine = st, D = 30;
  const dy = before.panes - el.panes.getBoundingClientRect().top;
  const main = el.panes.closest("main");
  if (main) main.classList.add("mslide");
  el.panes.classList.add("switching");
  old.classList.add("leaving");
  Object.assign(old.style, {position: "absolute", left: "0", right: "0", top: "0"});
  // Exactly where it was: out of the flow its top margin no longer
  // collapses into the panes' (uncorrected, it sits 12 px low).
  old.style.top = `${before.oldTop - dy - old.getBoundingClientRect().top}px`;
  if (old === el.dpanel) el.dscroll.scrollTop = oldScroll;
  if (before.dlgRow) el.detDlg.hidden = false;   // the card leaves whole (its text is still what it showed)
  const anims = [
    old.animate([{opacity: 1, transform: "none"}, {opacity: 0, transform: `translateX(${-dir * D}px)`}],
                {duration: Motion.ms("quick"), easing: Motion.EASE, fill: "forwards"}),
  ];
  const b = nw.animate([{opacity: 0, transform: `translateX(${dir * D}px)`}, {opacity: 1, transform: "none"}],
                       {duration: Motion.ms("move"), easing: Motion.EASE, fill: "backwards"});
  anims.push(b);
  if (dy) anims.push(el.panes.animate([{transform: `translateY(${dy}px)`}, {transform: "none"}], {duration: Motion.ms("move"), easing: Motion.EASE}));
  const done = st.slideEnd = () => {
    if (st.slideEnd !== done) return;
    st.slideEnd = null;
    anims.forEach(a => a.cancel());
    old.classList.remove("leaving");
    Object.assign(old.style, {position: "", left: "", right: "", top: ""});
    if (before.dlgRow && dlgMode()) el.detDlg.hidden = true;   // as update() had it; renderLines keeps it so
    el.panes.classList.remove("switching");
    if (main) main.classList.remove("mslide");
  };
  b.finished.then(() => {
    if (st !== mine) { if (main) main.classList.remove("mslide"); return; }
    done();
  }, () => {});
}

// Find's search at the top of the card: 🔍 in the corner whenever the item
// has dialogue, frames view included. The field across the row instead:
// while a query is on (dsopen: its count, ▴ ▾ and ✕ show; the voices pill
// steps aside), and on the opening screen (opened into full screen with
// nothing picked) over the lines (that's when someone is hunting for a
// moment). The first pick, from search or the list, leaves full screen and
// with it the big field; backing out of the search sheet with no pick
// keeps it.
function dSearchRow() {
  if (!el.dsearchRow) return;
  // Not while the image-subtitle status bar holds the top (it says when the lines are ready).
  const on = !!dlgTrack() && !el.dpanel.classList.contains("imgst"), q = on && !!st.dsOpen;
  const big = on && !q && document.documentElement.classList.contains("findopen") && !el.dpanel.classList.contains("fview");
  el.dsearchRow.hidden = !(q || big);
  el.dsearchBtn.hidden = !on || q || big;
  el.dfloat.classList.toggle("open", q || big);
  el.dpanel.classList.toggle("dsopen", q);
  el.dcount.hidden = el.dprev.hidden = el.dnext.hidden = !q;
  el.dnone.hidden = true;
  playSync();
}
// Closing the search (✕ in the field): the query goes, the 🔍 comes back.
function dSearchClose() {
  dClearQ();
  st.dsOpen = false;
  dSearchRow();
}
// Jump to clip: centred when it fits; otherwise the edge last touched
// (Start tab: its start; anything else: its end, where a clip is judged).
function dGoClip(smooth = true) {
  if (fv()) {
    // The whole clip centred when it fits, else the edge last touched (as the lines do).
    const r = fClipY(), g = el.dfscroll;
    if (!r) return;
    const room = topRoom(), h = g.clientHeight - room;
    fScrollSmooth(r.b - r.a <= h - 24 ? (r.a + r.b) / 2 - g.clientHeight / 2 - room / 2
      : st.lastTouch === "start" ? r.a - room : r.b - g.clientHeight + 24, smooth);
    return;
  }
  if (!dlgData()) return;
  const rows = dGeo(), a = yAt(st.start, rows), b = yAt(st.end, rows, true);
  const sc = el.dscroll, off = el.dwrap.offsetTop, h = sc.clientHeight;
  // ▶ Play clip under the search field: centred, or its start placed, below it.
  const room = el.dpanel.classList.contains("playlow") ? topRoom() : 0;
  const top = b - a <= h - room - 48 ? off + (a + b) / 2 - (h + room) / 2
    : st.lastTouch === "start" ? off + a - 24 - room : off + b - h + 24;
  sc.scrollTo({top: Math.max(0, top), behavior: smooth && !Motion.reduced() ? "smooth" : "auto"});
}

// Jump bubbles at the list's edges. The whole clip out of view: "↑ Clip" /
// "↓ Clip" (lands as dGoClip does). Only part of it out of view: the edge
// that's off screen, "↑ Start" at the top and/or "↓ End" at the bottom.
function dJumpBtn() {
  if (!el.djumpUp) return;
  let up = null, down = null;
  const fr = fv() && !st.unset && !st.fdrag && !el.dfscroll.hidden ? fClipY() : null;
  if (fr) {
    // Frames too: the grid has no other way back to the clip.
    const g = el.dfscroll, top = g.scrollTop, bot = top + g.clientHeight;
    if (fr.b < top + 8) up = "clip";
    else if (fr.a > bot - 8) down = "clip";
    else {
      if (fr.a < top - 2) up = "start";
      if (fr.b > bot + 2) down = "end";
    }
  } else if (dlgMode() && !fv() && !st.unset && !st.ddrag && dlgData()) {
    const rows = dGeo(), a = yAt(st.start, rows), b = yAt(st.end, rows, true);
    const top = el.dscroll.scrollTop - el.dwrap.offsetTop, bot = top + el.dscroll.clientHeight;
    if (b < top + 8) up = "clip";
    else if (a > bot - 8) down = "clip";
    else {
      if (a < top - 2) up = "start";
      if (b > bot + 2) down = "end";
    }
  }
  const label = {clip: "Clip", start: "Start", end: "End"};
  for (const [btn, to, arrow] of [[el.djumpUp, up, "↑"], [el.djumpDown, down, "↓"]]) {
    // Written only on a change: this runs on every scroll step.
    if (btn.hidden !== !to) btn.hidden = !to;
    if (to && btn.dataset.to !== to) { btn.dataset.to = to; btn.textContent = `${arrow} ${label[to]}`; }
  }
}
// Tapping a bubble: the clip as dGoClip lands it; Start or End brought into
// view near its edge of the list, with a little of what's beyond it.
function dJumpTo_(to) {
  if (to === "clip") { dGoClip(true); return; }
  if (fv()) {
    const r = fClipY(), g = el.dfscroll;
    if (!r) return;
    fScrollSmooth(to === "start" ? r.a - topRoom() : r.b - g.clientHeight + 24);
    return;
  }
  const rows = dGeo(), sc = el.dscroll, off = el.dwrap.offsetTop, h = sc.clientHeight;
  const top = to === "start" ? off + yAt(st.start, rows) - topRoom() : off + yAt(st.end, rows, true) - h + 56;
  sc.scrollTo({top: Math.max(0, top), behavior: Motion.reduced() ? "auto" : "smooth"});
}

// The ⓘ sheet: Lines from another track (with more than one text track),
// the burn-in / dialogue split warning, the note on lines that aren't for
// the voices heard, the owner's track label, notes about the track, and
// Report wrong dialogue. A split or that note turns the ⓘ amber.
function dNotes() {
  if (!el.dinfoTop) return;
  const cur = curTrack(), dt = dlgTrack(), tt = textTracks();
  // The warnings go under Lines from another track, next to what they're
  // about.
  let h = "", warn = "";
  const split = splitTracks();
  if (split) {
    const d = st.d.subtitles;
    const watched = d.default_on && d.track && String(st.subId) === String(d.track.id);
    // Each named as its own picker names it, Media Clips' word as a pill, so
    // the two are told apart (two "English · ASS" read as the same track).
    const words = list => new Map(pickerOrder(list).map(([t, what, nm]) => [t, {what, nm}]));
    const burnW = words(burnTracks()), dlgW = words(tt);
    const name = (t, w) => { const x = w.get(t) || {};
      return `<b>${esc(trackLabel(t))}</b>${tagPills(t, x.what)}${x.nm ? ` <span class="dw-nm">(${esc(x.nm)})</span>` : ""}`; };
    // A sentence, the names set apart by colour (labelled lines read as
    // columns, not as something to read).
    warn += `<p class="dwarn"><span class="dw-t">${watched ? "Watched with" : "Burn-in uses"} ${name(cur, burnW)}. Dialogue from ${
      name(dt, dlgW)}; lines may differ.</span></p>`;
  }
  // Lines that aren't for the voices heard: said plainly, no button (the
  // audio decides the lines; Lines from another track is the way to others).
  const vm = voicesMap(), dub = linesNote(dt, cur, vm);
  if (dub) warn += `<p class="dwarn"><span class="dw-t">${dub.text}</span></p>`;
  // The dialogue track's picker, off the main path: a row to its own view,
  // whenever there's more than one text track.
  if (dt && tt.length > 1)
    h += `<button class="linkbtn dnav-row" type="button" data-dview="lines">Lines from another track</button>`;
  h += warn;
  if (dt && Me.admin && trackInfo(dt)) h += labelForm(dt);
  const info = [];
  if (dt && dt.forced) info.push("Forced track · may hold only signs or foreign-language lines.");
  if (dt && ["", "und"].includes(langNorm(textLang(dt)))) info.push("Track language unknown.");
  // Once read, lyrics and signs are already left out (ingest rules).
  if (dt && !trackInfo(dt) && (dt.codec === "ass" || dt.codec === "ssa")) info.push(Me.admin ? "ASS track · may include signs and song lyrics." : "May include signs and song lyrics.");
  if (info.length) h += `<p class="dinfo-text">${esc(info.join(" "))}</p>`;
  fillTrackPicker();                        // the read tracks' names reach the burn-in picker too
  fillAudioPicker();                        // and No matching dialogue the Audio track picker
  el.dinfoTop.innerHTML = h;
  el.dinfoBtn.hidden = !dt;
  el.dinfoBtn.classList.toggle("warn", !!split || !!dub);
  el.dinfoBtn.setAttribute("aria-label", split ? "Dialogue track differs from burn-in: about this track, report wrong dialogue"
    : "About this subtitle track, report wrong dialogue");
  const sent = dt && st.drepSent === String(dt.id);
  el.dinfoRep.innerHTML = !dt ? "" : sent ? `<button class="linkbtn dnav-row" type="button" disabled>Report sent</button>`
    : `<button class="linkbtn dnav-row" type="button" data-dview="report">Report wrong dialogue</button>`;
  if (!dt) { dSub(null); el.dinfoPop.hidden = true; el.dinfoBtn.setAttribute("aria-expanded", "false"); }
}

// Owner only: what the listed track is, for every file of this show (or
// the movie) laid out the same way. A row on the ⓘ's main view; the form
// is a view of its own (dSub).
// Track is Dialogue / Commentary / Signs/songs / No text; for Dialogue,
// For voices lists the audio pills, so what's picked is what the pill will
// say. Stored as: voices in another language than the text = a translation
// (the track only gives its language); the same language = a dub's script
// paired with that audio track.
const LABEL_KIND = {translation: "dialogue", dub: "dialogue", commentary: "commentary", signs: "signs", empty: "empty"};
function labelForm(dt) {
  const a = trackInfo(dt) || {}, cur = a.label || "";
  const row = cur && pickerOrder(textTracks()).find(([t]) => t === dt);
  return `<div class="tlabel"><button type="button" class="linkbtn dnav-row" data-dview="label">${cur ? `Labelled · ${
    esc((row && row[1]) || {translation: "Dialogue", dub: "Dialogue", commentary: "Commentary", signs: "Signs/songs", empty: "No text"}[cur] || "")}`
    : "Label track"}</button></div>`;
}
function labelBody(dt) {
  const a = trackInfo(dt) || {};
  const cur = a.label || "", kind = LABEL_KIND[cur] || "";
  const auds = (st.d.audio.tracks || []).filter(t => (t.kind || "voices") === "voices"), tags = audioTags();
  // A dub's script not paired (labelled so, or by the rules): starts on
  // Not matched, never on a guessed audio track.
  const v = voicesMap().get(String(dt.id));
  const loose = cur === "dub" ? a.label_audio == null : !cur && !!(v && v.loose);
  // The voices picked now: the label's own, else what the rules read
  // (a paired script's audio, the first track in the translation's
  // language), else the audio picked on this screen.
  const ruled = v && !v.loose && (v.audio != null ? v.audio : v.lang ? (auds.find(t => lang3(t.lang) === v.lang) || {}).index : null);
  const on = loose ? "" : a.label_audio != null ? a.label_audio : ruled != null ? ruled : st.audio;
  const opt = (v, l, on) => `<option value="${v}"${on ? " selected" : ""}>${esc(l)}</option>`;
  return `<div class="tlabel-form" id="tlForm">
        <label class="trackpick"><span>Track is</span><span class="sel-wrap"><select id="tlKind" data-pick>${
        opt("", "Not labelled", !kind) + opt("dialogue", "Dialogue", kind === "dialogue") + opt("commentary", "Commentary", kind === "commentary")
        + opt("signs", "Signs/songs", kind === "signs") + opt("empty", "No text", kind === "empty")}</select></span></label>
        <input class="tl-name" id="tlName" type="text" maxlength="40" placeholder="Name, e.g. Blu-ray subtitles" value="${esc(cur ? a.name || "" : "")}" autocomplete="off">
        <label class="trackpick" id="tlAudioRow"${kind === "dialogue" ? "" : " hidden"}><span>For voices</span><span class="sel-wrap"><select id="tlAudio" data-pick>${
        auds.map(t => TrackPick.option(t.index, String(on) === String(t.index), audioMain(t), tags.get(t.index) || "", [t.title])).join("")
        + (loose ? TrackPick.option("", true, "Not matched", "", []) : "")}</select></span></label>
        <p class="dinfo-text">For every file of this ${st.d.jump ? "show" : "movie"} with the same tracks. Kept through re-reads until removed.</p>
        <span class="tl-acts"><button type="button" class="btn sm primary" id="tlSave">Save label</button>${
        cur ? `<button type="button" class="linkbtn" id="tlRemove">Remove label</button>` : ""}<button type="button" class="linkbtn" data-dback>Cancel</button></span>
      </div>`;
}
function wireLabelForm(dt) {
  const kind = document.getElementById("tlKind");
  if (!kind || !dt) return;
  kind.addEventListener("change", () => { document.getElementById("tlAudioRow").hidden = kind.value !== "dialogue"; });
  const save = async (e, remove = false) => {
    const b = e.currentTarget, mine = st;
    b.disabled = true;
    // Dialogue: a translation when the voices are in another language than
    // the text, a dub's script (paired, or not matched) when the same.
    const audV = document.getElementById("tlAudio").value;
    const at = audV === "" ? null : (st.d.audio.tracks || []).find(t => String(t.index) === audV);
    // Audio of unknown language: its own script (else a dub couldn't be paired there).
    const same = !at || !lang3(at.lang) || lang3(at.lang) === lang3(textLang(dt));
    const script = remove || !kind.value ? null : kind.value === "dialogue" ? (same ? "dub" : "translation") : kind.value;
    try {
      const r = await api("/api/admin/index/track-label", {method: "PUT", body: JSON.stringify({
        ...itemParams(st.item), stream_id: String(dt.id),
        script, name: remove ? null : document.getElementById("tlName").value.trim() || null,
        audio: kind.value === "dialogue" && at ? at.index : null, lang: Settings.get("dlgLang") || "eng"})});
      if (st !== mine) return;
      if (dview === "label") dSub(null);   // back to the main view, its row reading "Labelled · …" (not another form opened meanwhile)
      if (r.analysis) { st.d.subtitles.analysis = null; applyAnalysis(r.analysis); }
      dNotes();
    } catch (x) {
      b.disabled = false;
      const n = document.getElementById("tlForm");
      if (n) { let p = n.querySelector(".err"); if (!p) { p = document.createElement("p"); p.className = "dinfo-text err"; n.appendChild(p); } p.textContent = x.message; }
    }
  };
  document.getElementById("tlSave").addEventListener("click", save);
  const rm = document.getElementById("tlRemove");
  if (rm) rm.addEventListener("click", e => save(e, true));
}
// Whose voices a read text track was written for: {audio: index} for a
// dub's script paired with its audio track, {lang} for a translation or a
// film's own text (any audio track of that language), {letter, lang} for a
// dub's script not yet paired, null when it can't be told. A near-duplicate
// (full + SDH) follows the track it copies. Letters: two or more unpaired
// dub scripts in a language, A, B… in file order; one alone has none.
function voicesMap() {
  const all = st.d.subtitles.tracks || [], info = new Map(all.map(t => [String(t.id), trackInfo(t)]));
  const base = a => (a && a.same_as && info.get(String(a.same_as))) || a;
  const tags = audioTags(), out = new Map(), loose = {};
  for (const t of all) {
    const a = trackInfo(t), b = base(a);
    if (!a || a.role !== "full" || !b) continue;
    if (b.script === "dub") {
      // A dub's script matched by listening may go with the same dub on more
      // tracks (5.1 and 2.0): "also".
      if (b.audio != null && tags.has(b.audio)) out.set(String(t.id), {audio: b.audio, also: (b.audio_also || []).filter(a => tags.has(a))});
      else {
        const l = lang3(textLang(t)), id = String(a.same_as || t.id);
        (loose[l] = loose[l] || []).includes(id) || loose[l].push(id);
        out.set(String(t.id), {loose: id, lang: l});
      }
    } else if (a.voices) out.set(String(t.id), {lang: lang3(a.voices)});
  }
  for (const v of out.values()) if (v.loose) {
    const ids = loose[v.lang];
    v.letter = ids.length > 1 ? String.fromCharCode(65 + ids.indexOf(v.loose)) : "";
  }
  return out;
}
// The pill's left side: "ENG Voices 1", "JPN Voices", "ENG Voices A".
function voicesWord(v) {
  if (!v) return "";
  if (v.audio != null) return audioTags().get(v.audio) || "";
  return `${langCode(v.lang)} Voices${v.letter ? ` ${v.letter}` : ""}`.trim();
}
// The text track goes with the audio picked now: a paired script with its
// own audio track, a translation or a film's own text with any voices
// track of its language. A dub's script not yet paired matches nothing
// (a guess could burn in the wrong dub's words).
function matchesAudio(t, vm = voicesMap(), aud = audioTrack()) {
  const v = vm.get(String(t.id));
  if ((trackInfo(t) || {}).out_of_sync) return false;      // the right words at the wrong times
  if (!aud || !v || v.loose || (aud.kind && aud.kind !== "voices")) return false;
  return v.audio != null ? v.audio === aud.index || (v.also || []).includes(aud.index) : !!v.lang && v.lang === lang3(aud.lang);
}
// The picker's tracks, with Media Clips' word for each: "voices → text",
// the left side exactly the pill of the audio the text was written for
// ("JPN Voices → ENG text", "ENG Voices 1 → ENG text"); "ENG text" when
// that can't be told; "ENG Signs/songs", "ENG Commentary" (numbered when
// two or more), "No text". Dialogue tracks first, then the rest, each in
// disc order. Tracks not read yet get no word. Rows: [track, word, name].
// Names (a dub's name, a label's) stay in the grey line, never the pill.
function pickerOrder(tt) {
  const vm = voicesMap();
  const comm = tt.filter(t => (trackInfo(t) || {}).role === "commentary").length;
  let n = 0;
  const what = t => {
    const a = trackInfo(t);
    if (!a) return "";
    const code = langCode(textLang(t)), w = x => (code ? `${code} ${x}` : x);
    if (a.role === "commentary") return w(comm > 1 ? `Commentary ${++n}` : "Commentary");
    if (a.role === "full") {
      const left = voicesWord(vm.get(String(t.id)));
      return left ? `${left} → ${w("text")}` : w("text");
    }
    if (a.role === "partial") return w("Signs/songs");
    if (a.role === "empty") return "No text";
    return "";
  };
  const nameOf = t => { const a = trackInfo(t); return (a && a.role === "full" && a.name) || ""; };
  const rows = tt.map(t => [t, what(t), nameOf(t)]);
  // Two different texts for the same voices would read the same (two
  // translations): numbered in file order, "→ ENG text 1", "→ ENG text 2";
  // an SDH copy takes its track's number.
  const base = t => { const a = trackInfo(t); return String((a && a.same_as) || t.id); };
  const groups = {};
  for (const [t, w] of rows) {
    const a = trackInfo(t);
    if (!w || !a || a.role !== "full") continue;
    const g = groups[w] = groups[w] || [];
    if (!g.includes(base(t))) g.push(base(t));
  }
  for (const r of rows) {
    const g = groups[r[1]];
    if (g && g.length > 1 && g.includes(base(r[0]))) r[1] = `${r[1]} ${g.indexOf(base(r[0])) + 1}`;
  }
  const rank = ([t]) => { const r = (trackInfo(t) || {}).role; return r === "full" ? 0 : r === "commentary" ? 1 : 2; };
  return rows.map((r, i) => [r, i]).sort((a, b) => rank(a[0]) - rank(b[0]) || a[1] - b[1]).map(x => x[0]);
}

// ⓘ → Report wrong dialogue: goes to /admin's Reports card, where
// the track can be skipped for this file or the file read again.
const REPORT_REASONS = [["wrong_film", "Lines are from something else"], ["out_of_sync", "Out of sync"],
  ["wrong_language", "Wrong language"], ["garbled", "Garbled or misspelled"], ["other", "Something else"]];
function reportForm() {
  // The commentary rules can be wrong either way: on a commentary
  // track, "This isn't commentary"; on any other, "This is commentary".
  const dt = dlgTrack(), comm = dt && (trackInfo(dt) || {}).role === "commentary";
  const reasons = comm ? [["not_commentary", "This isn't commentary"], ...REPORT_REASONS]
    : [...REPORT_REASONS.slice(0, -1), ["is_commentary", "This is commentary"], REPORT_REASONS[REPORT_REASONS.length - 1]];
  return `<form class="drep" id="drepForm"><fieldset><legend>What's wrong with these lines?</legend>
      ${reasons.map(([k, l], i) => `<label class="r"><input type="radio" name="drr" value="${k}"${i ? "" : " checked"}> ${esc(l)}</label>`).join("")}
      </fieldset><input type="text" id="drepNote" maxlength="300" placeholder="Anything else (optional)" autocomplete="off">
      <div class="acts"><button class="btn sm primary" type="submit">Send report</button>
        <button class="linkbtn" type="button" id="drepCancel">Cancel</button></div>
      <p class="note err" id="drepErr" role="alert"></p></form>`;
}
function wireReport() {
  const f = document.getElementById("drepForm");
  if (!f) return;
  document.getElementById("drepCancel").addEventListener("click", () => dSub(null));
  {
    f.addEventListener("submit", async e => {
      e.preventDefault();
      const dt = dlgTrack(), btn = f.querySelector("button[type=submit]"), mine = st;
      btn.disabled = true;
      try {
        await api("/api/index/report", {method: "POST", body: JSON.stringify({
          rating_key: String(st.d.rating_key), stream_id: dt ? String(dt.id) : null,
          language: dt ? (langNorm(textLang(dt)) || null) : null,
          reason: (f.querySelector("input[name=drr]:checked") || {}).value || "other",
          note: document.getElementById("drepNote").value.trim() || null,
          at_ms: Math.round((st.start || 0) * 1000)})});
        if (st !== mine) return;
        if (dt) st.drepSent = String(dt.id);   // the row reads "Report sent" for this track
        if (dview === "report") dSub(null);
        dNotes();
      } catch (err) {
        if (st !== mine) return;
        btn.disabled = false;
        const n = document.getElementById("drepErr");
        if (n) n.textContent = err.message;
      }
    });
  }
}

// The dialogue ⓘ's views: the main view (Lines from another track ›,
// warnings, Label track ›, Report wrong dialogue ›), or one form with
// ‹ Back (forms opened inside the main view would stack, make it scroll
// and flip over the ⓘ). A form is a history step, so Android Back returns
// to the main view. Slides in and back ("info-push").
// Reset per screen in bindDialogue.
let dview = null, dviewNav = {pushed: false, skip: false};
function dSub(view, fromPop = false) {
  if (!el.dinfoSub) return;
  const dt = dlgTrack();
  if (view && !dt) view = null;
  if (view === (dview || null)) return;
  dview = view;
  const main = el.dinfoMain, sub = el.dinfoSub, shown = !el.dinfoPop.hidden;
  if (view) {
    const title = {label: "Label track", lines: "Lines from another track"}[view] || "Report wrong dialogue";
    sub.innerHTML = `<div class="dsub-head"><button type="button" class="linkbtn dsub-back" data-dback aria-label="Back">‹ Back</button><b>${
      title}</b></div>${view === "label" ? labelBody(dt) : view === "lines" ? linesBody(dt) : reportForm()}`;
    if (view === "label") wireLabelForm(dt); else if (view === "lines") wireLines(); else wireReport();
    if (!dviewNav.pushed) try { Nav.pushSame({dview: 1}); dviewNav.pushed = true; } catch { dviewNav.pushed = false; }
  } else {
    sub.innerHTML = "";
    if (dviewNav.pushed && !fromPop) { dviewNav.skip = true; history.back(); }
    dviewNav.pushed = false;
  }
  const pop = el.dinfoPop;
  main.hidden = !!view;
  sub.hidden = !view;
  pop.classList.toggle("form", !!view);
  const sc = pop.querySelector(".bubble-in") || pop;
  sc.scrollTop = 0;
  // The box takes its new width at once, under the content's fade and
  // slide (a tweened width fights Bubble's placement).
  if (shown) Bubble.place();
  if (shown && !Motion.reduced())
    (view ? sub : main).animate([{opacity: 0, transform: `translateX(${view ? 24 : -24}px)`}, {opacity: 1, transform: "none"}],
                                {duration: Motion.ms("base"), easing: Motion.EASE});
}

// ⓘ → Lines from another track: every text track as the pickers show it.
// Lines only: the audio stays. Picking the track the audio would give
// anyway drops the pick (the lines follow the audio again).
function linesBody(dt) {
  const vm = voicesMap(), tt = textTracks(), aud = audioTrack();
  const aTag = aud ? audioTags().get(aud.index) || "" : "";
  const rows = pickerOrder(tt).map(([t, what, name]) => {
    const tags = subTags(t, what).map(x => `<span class="tp-tag">${esc(x)}</span>`).join("");
    const note = subNotes(t, name).filter(Boolean).join(" · ");
    const mk = syncMark(t, vm), mark = mk ? `<span class="tp-mark${mk === OUT_OF_SYNC ? " bad" : ""}">${esc(mk)}</span>` : "";
    return `<button type="button" role="radio" class="tp-row" data-lid="${esc(t.id)}" aria-checked="${t === dt}"${emptyTrack(t) ? " disabled" : ""}>
        <span class="tp-main">${esc(trackLabel(t))}</span>${tags}${mark}${note ? `<span class="tp-note">${esc(note)}</span>` : ""}<span class="tp-dot" aria-hidden="true"></span></button>`;
  }).join("");
  return `<div class="lpick" role="radiogroup">${rows}</div>${aTag ? `<p class="lpick-foot">Lines only. Audio stays <span class="tp-tag">${esc(aTag)}</span>.</p>` : ""}`;
}
function wireLines() {
  el.dinfoSub.querySelectorAll("[data-lid]").forEach(b => b.addEventListener("click", () => {
    const id = b.dataset.lid;
    dHoldSpot();
    st.dlgPick = null;
    const auto = dlgTrack();
    st.dlgPick = auto && String(auto.id) === String(id) ? null : String(id);
    drafts.add(st.key);
    remember();
    dTrackChanged();
    dSub(null);                     // back to the main view, its note saying what changed
  }));
}

// Of several tracks that fit, the plain one: not SDH, then not forced,
// else file order (an SDH copy can come first in the file, and its [sound
// cues] get in the way of reading and of dialogue search). An SDH track is
// picked only when it's the only fit.
function plainFirst(list) {
  const rank = t => (sdhTrack(t) ? 2 : 0) + (t.forced ? 1 : 0);
  return list.map((t, i) => [t, i]).sort((x, y) => rank(x[0]) - rank(y[0]) || x[1] - y[1]).map(x => x[0]);
}

// The lines (or the burned-in text) aren't written for the voices heard.
// Plain statements, no button: the audio decides the lines, so this shows
// only when no text fits these voices, or after a pick from Lines from
// another track. "No dialogue for …" only when listening found no English
// script is these voices' words (analysis.audio_text). Only when the text
// is in the heard language (reading along, the words differ; English text
// over a French dub is read as a translation). Null when nothing to say.
function linesNote(dt, cur, vm) {
  const aud = audioTrack();
  if (!aud || (aud.kind && aud.kind !== "voices")) return null;
  const heard = lang3(aud.lang);
  // Only when whose voices the text is for is known (a dub's script not
  // yet paired, or plain "ENG text", says nothing).
  const off = t => { const a = t && trackInfo(t), v = t && vm.get(String(t.id));
    return !!a && a.role === "full" && !!v && !v.loose && lang3(textLang(t)) === heard && !matchesAudio(t, vm); };
  const pill = x => `<span class="tp-tag">${esc(x)}</span>`;
  const words = new Map(pickerOrder(textTracks().concat(cur && !textTracks().includes(cur) ? [cur] : [])));
  const pills = t => subTags(t, words.get(t) || "").map(pill).join(" ");
  const aTag = audioTags().get(aud.index) || "";
  const heardP = `<span class="dw-nb">${aTag ? pill(aTag) : esc(`${langName(aud.lang)} audio`)}</span>`;
  const fits = plainFirst(textTracks().filter(t => { const a = trackInfo(t);
    return a && a.role === "full" && !emptyTrack(t) && langOk(t) && matchesAudio(t, vm); }));
  const none = ((st.d.subtitles.analysis || {}).audio_text || {})[String(aud.index)] === "none";
  const parts = [];
  if (heard && off(dt)) {
    if (!fits.length && none) parts.push(`<b class="dw-no">No dialogue for</b> ${heardP}<b class="dw-no">.</b> Lines are from ${pills(dt)}; wording differs from what's heard.`);
    else if (fits.length) parts.push(`Lines are from ${pills(dt)}; the text for ${heardP} is ${pills(fits[0])}.`);
    else parts.push(`Lines are from ${pills(dt)}; you're hearing ${heardP}. Wording may differ.`);
  }
  if (heard && subsOn() && cur && cur !== dt && off(cur)) parts.push(`Burn-in is ${pills(cur)}; you're hearing ${heardP}.`);
  return parts.length ? {text: parts.join(" ")} : null;
}

// Where the selection's Start sits in the list's box, so a change of
// track keeps it on the same spot of the screen (the same scroll in pixels
// is another time on the other track's lines). A track still loading
// takes the spot when its lines arrive (linesChanged). dHoldSpot runs
// before the track changes (the audio pick, Lines from another track):
// measured after, the list already reads as the new track.
function dHoldSpot() { st.dkeep = dSelSpot(); }
function dSelSpot() {
  if (st.unset || !dlgMode() || fv() || el.dwrap.hidden || !dlgData()) return null;
  return el.dwrap.offsetTop + yAt(st.start, dGeo()) - el.dscroll.scrollTop;
}
function dKeepSpot() {
  if (st.dkeep == null || st.unset || !dlgMode() || fv() || el.dwrap.hidden || !dlgData()) return;
  st.dgeo = null;                       // measured now: a geometry cached while the list was hidden reads 0
  const sc = el.dscroll, at = el.dwrap.offsetTop + yAt(st.start, dGeo());
  sc.scrollTop = Math.max(0, at - st.dkeep);
  st.dkeep = null;
  const y = at - sc.scrollTop;          // a short track can't put it there: centred instead
  if (y < 0 || y > sc.clientHeight - 24) dGoClip(false);
}

// The burn-in track, the audio track or the lines' track changed.
function dTrackChanged() {
  const dt = dlgTrack();
  if (dt) loadLines(dt.id);
  dVoicesPill();
  st.dgeo = null;
  st.dspan = null;
  st.vis = null;
  dNotes();
  renderAdvSum();
  if (dlgMode()) { dRender(); dKeepSpot(); dScrub(); }
  updateTiles();
}

// A track's lines arrived (or its reading progress moved on).
function linesChanged(id) {
  const L = st.linesBy[id];
  if (L && L.state === "ok" && !L.all.length) { dAvailChanged(); return; }   // read, empty: Find becomes unavailable
  renderLines();
  const dt = dlgTrack();
  if (dt && String(dt.id) !== String(id) && otherVersions().some(v => String(v.t.id) === String(id))) {
    const D = dlgData(), was = st.dcurM;
    if (D && was && st.dq) {                                 // the same hit stays current as theirs sort in
      const k = allMatches(D, st.dq.trim()).findIndex(m => m.i === was.i && m.k === was.k);
      if (k >= 0) st.dcur = k;
    }
    if (st.dq && dlgMode() && !st.ddrag) dRender();          // another version's hits come in
    DSheet.refresh();
    return;
  }
  if (!dt || String(dt.id) !== String(id)) return;
  snapAt();
  if (dlgMode() && !st.ddrag) { dRender(); dKeepSpot(); dScrub(); }
  DSheet.refresh();
  updateTiles();
  if (st.d && !st.unset && el.track) tlBar();      // Refine's line ticks: the film may have been drawn before the lines came
}

// From a search result's Clip button: once the lines are in, the range is
// the picked line(s) cut the way Start here / End here cut them (padding
// capped at half the silence; at the boundary when lines touch), so it
// never starts inside the line before. Only until anything is edited.
function snapAt() {
  const a = st.atSnap, D = dlgData();
  if (!a || !D) return;
  st.atSnap = null;
  if (Math.abs(st.start - a.s0) > .001 || Math.abs(st.end - a.e0) > .001) return;   // edited meanwhile
  const near = t => D.lines.findIndex(l => Math.abs(l.s - t) < .05);
  let i = near(a.s);
  if (i < 0) i = D.lines.findIndex(l => l.s <= a.s + CUT_TOL && l.e > a.s);
  let j = D.lines.findIndex(l => Math.abs(l.e - a.e) < .05 && l.s >= a.s - CUT_TOL);
  if (j < 0) j = i;
  if (i < 0) return;
  const s = cutBefore(D, D.lb[i]), e = cutAfter(D, D.lb[j]);
  if (!(e > s)) return;
  st.start = s; st.end = e;
  rezoom();
  update();
  padLater(D);
}

// Reading progress, drawn into box. Redrawn only when its kind
// changes, so the bar glides between polls and the dots keep pulsing.
function paintReading(box, L, extra = "") {
  if (L && L.state === "error") {
    const k = `err:${L.error}`;
    if (box.dataset.k === k) return;
    box.dataset.k = k;
    const msg = L.error === "Lines didn't load" ? L.error : `Couldn't read subtitles: ${esc(L.error)}`;
    box.innerHTML = `<p class="note err">${msg}</p>` +
      (box.id === "dstate" ? `<button class="btn" type="button" data-lines-retry>Retry</button>` : "");
    return;
  }
  // Asked, no answer yet (lines already read usually come back at once):
  // an activity bar so a slow connection never looks frozen.
  if (!L || L.state === "loading") {
    const k = `load${extra}`;
    if (box.dataset.k === k) return;
    box.dataset.k = k;
    // Find's card: the loading frame's own centred Loading, the bar only
    // once it's a real wait, the note under the list hidden (otherwise
    // "Loading lines", its bar and the subtitle note flash for a frame or
    // two between the loading frame and the lines).
    if (box.id === "dstate") box.innerHTML = `<div class="dload"><p class="sk-wait">Loading${DOTS}${esc(extra)}</p>
        <div class="readbar busy" role="progressbar" aria-label="Loading lines"><i></i></div></div>`;
    else box.innerHTML = `<div class="readbar busy" role="progressbar" aria-label="Loading lines"><i></i></div><p class="note">Loading lines${esc(extra)}</p>`;
    return;
  }
  if (L && (L.state === "ok" || L.state === "image")) { box.dataset.k = ""; box.innerHTML = ""; return; }
  if (L && L.state === "reading" && !L.external && !L.waiting) {
    const pct = Math.round(L.progress * 100);
    if (box.dataset.k !== "bar") {
      box.dataset.k = "bar";
      box.innerHTML = `<div class="readbar" role="progressbar" aria-label="Reading subtitles"
            aria-valuemin="0" aria-valuemax="100"><i></i></div><p class="note readline"></p>`;
    }
    box.querySelector(".readbar i").style.width = `${pct}%`;
    box.querySelector(".readbar").setAttribute("aria-valuenow", pct);
    box.querySelector(".readline").textContent =
      `Reading subtitles · ${pct}%${L.eta != null ? ` · ${fmtEta(L.eta)}` : ""}${extra}`;
    return;
  }
  const label = L && L.waiting ? "Waiting to read subtitles"
    : L && L.external ? "Downloading subtitle file · no time estimate" : "Reading subtitles";
  const k = `dots:${label}${extra}`;
  if (box.dataset.k === k) return;
  box.dataset.k = k;
  box.innerHTML = `<p class="note">${esc(label + extra)}${DOTS}</p>`;
}

// ----- the list -----

// The list has no header, so there is nothing to draw.
function dHead() {}

// Rows: every line, a silence row where lines are further apart than
// 30 s (gapS), and the stop row at its time: splitting its silence, or
// right before the line it falls in, or before the first line or after
// the last (so a stop during a line, or in the credits, has a row too).
// The silence a clip sits wholly inside always gets its row, however short
// (without one its box isn't drawn and the clip vanishes from the lines);
// the box wraps "— 2 s without dialogue · View frames —". Before the
// first line and after the last too.
function dItems(D) {
  const items = [], GAP = gapS(), m = st.marker, STOP = m ? m.t : null;
  // With inClip's slack (CUT_TOL): a clip in the silence that pokes under
  // 0.1 s into a line next to it counts as in neither line, so it must count
  // as in the silence, or no row holds it and it vanishes from the lines
  // (59.9-60.1 between lines 59.52 and 60.02, for example).
  const holds = (t0, t1) => !st.unset && st.start >= t0 - CUT_TOL && st.end <= t1 + CUT_TOL && t1 > t0;
  let a = null, placed = STOP == null;          // a: end of everything said so far
  const stop = () => { items.push({kind: "stop", t0: STOP, t1: STOP}); placed = true; };
  if (D.lines.length && holds(0, D.lines[0].s) && (placed || STOP >= D.lines[0].s)) items.push({kind: "gap", t0: 0, t1: D.lines[0].s});
  D.lines.forEach((l, i) => {
    if (a != null) {
      const b = l.s;
      if (!placed && STOP >= a && STOP < b) {
        if (STOP - a > 1 || holds(a, STOP)) items.push({kind: "gap", t0: a, t1: STOP});
        stop();
        if (b - STOP > 1 || holds(STOP, b)) items.push({kind: "gap", t0: STOP, t1: b});
      } else if (b - a > GAP || holds(a, b)) items.push({kind: "gap", t0: a, t1: b});
    }
    if (!placed && STOP < l.e) stop();          // before the first line, or during this one
    items.push({kind: "line", i, t0: l.s, t1: l.e});
    a = a == null ? l.e : Math.max(a, l.e);
  });
  if (!placed) stop();                          // after the last line
  if (a != null && holds(a, st.dur || Infinity) && !(STOP != null && STOP >= a && STOP <= st.end)) items.push({kind: "gap", t0: a, t1: st.dur || st.end});
  return items;
}

// The lines arriving (read at last): one fade of the list, the box and its
// tabs (one animation per row would part them from the clip).
function dLinesIn() {
  if (!el.dlist || el.dwrap.hidden || Motion.reduced()) return;
  const o = {duration: Motion.ms("base"), easing: Motion.EASE};
  [el.dlist, el.dbox, el.tabS, el.tabE, el.dpanel.querySelector(".dfoot")].forEach(n => n && n.animate([{opacity: 0}, {opacity: 1}], o));
}

// Rebuilt at rest only. While an edge is dragged the rows don't change at
// all (flags and buttons are hidden for the whole drag), so a drag moves
// just the box, the tabs, the header, the tiles and the strip.
function dRender() {
  if (!el.dlist || !dlgMode()) return;
  if (fv()) fPaint();
  if (!dlgTrack()) return;                           // frames only
  dHead();
  const D = dlgData();
  const arriving = !!D && el.dwrap.hidden && !el.dstate.hidden;     // "Reading subtitles…" → the lines
  el.dstate.hidden = !!D;
  el.dwrap.hidden = !D;
  if (!D) { paintReading(el.dstate, linesOf(dlgTrack())); st.vis = null; return; }
  if (arriving) requestAnimationFrame(() => dLinesIn());
  // No selection yet: nothing is in the clip, nothing is cut.
  const {start, end} = st.unset ? {start: -1, end: -1} : st, dragging = !!st.ddrag;
  const q = st.dq.trim(), M = q ? allMatches(D, q) : [], cur = M.length ? Math.min(st.dcur, M.length - 1) : -1, curM = M[cur];
  const alts = st.dalts = q ? otherHits(D, q) : new Map();
  st.dcurM = curM ? {i: curM.i, k: curM.k} : null;     // kept on it when other versions' hits come in
  const items = st.ditems = dItems(D);
  const inn = it => (it.kind === "stop" ? it.t0 >= start && it.t0 <= end : it.t1 > start && it.t0 < end);
  el.dlist.innerHTML = items.map(it => {
    if (it.kind === "gap") {
      const d = it.t1 - it.t0, inC = Math.min(end, it.t1) - Math.max(start, it.t0);
      const part = inn(it) && !dragging && inC < d - .05 ? ` · ${fmtDur(inC)} in clip` : "";
      // View frames ▦: says what a tap does; the icon is the corner's.
      const go = !st.thumbsOff && st.d.part_id != null ? ` · <span class="gview">View frames ${SW_FRAMES(15)}</span>` : "";
      const dur = d < 10 ? fmtDur(d) : shortTime(Math.round(d));    // a short one (the clip's): "0.5 s", not "0:01"
      return `<li class="gap${go ? " go" : ""}" data-g="${it.t0}" data-e="${it.t1}">— ${dur} without dialogue${part}${go} —</li>`;
    }
    if (it.kind === "stop") return `<li class="stop"><span class="mkline"><i class="${st.marker.exact ? "exact" : "approx"}"></i>${esc(st.marker.label)}</span></li>`;
    // While a tab is held the flags stay as they were when it was grabbed
    // (each is a line of height, so removing or adding one would move the
    // list under the finger); the new ones come in on release.
    const was = dragging ? st.ddrag.was : null;
    const l = D.lines[it.i], cutS = !st.unset && (was ? cutByStart(l, was[0], was[1]) : cutByStart(l)),
      cutE = !st.unset && (was ? cutByEnd(l, was[0], was[1]) : cutByEnd(l));
    const tapped = st.dtapped === it.i && !dragging, cut = cutS || cutE;
    const curK = curM && curM.i === it.i ? curM.k : -1;
    // A cut line: a red flag. Its buttons, like any line's, open on a tap:
    // Include line / Trim it out here, Start here / End here elsewhere.
    const flag = cut ? `<em class="cutflag">Cut off at ${cutS && cutE ? "start and end" : cutS ? "start" : "end"}</em>` : "";
    // Its buttons are in the action bubble (dActSync), not the row.
    const extra = flag ? `<div class="xtra" data-x="${it.i}:f">${flag}</div>` : "";
    return `<li class="line${tapped ? " tapped" : ""}" data-i="${it.i}"${curM && curM.i === it.i ? " data-cur" : ""}>
        <time>${shortTime(Math.floor(l.s))}</time><div class="lt"><span>${markMatches(l.t, q ? findIn(l.t, q) : [], curK)}</span>${
      alts.has(it.i) ? `<div class="dalts${curM && curM.i === it.i && curK < 0 ? " cur" : ""}">${altHtml(alts.get(it.i))}</div>` : ""}${extra}</div></li>`;
  }).join("");
  st.dgeo = null;
  el.dcount.textContent = q ? (M.length ? `${cur + 1} of ${M.length}` : "None") : "";
  el.dcount.classList.toggle("none", !!q && !M.length);
  el.dprev.disabled = el.dnext.disabled = M.length < 2;
  el.dnone.hidden = true;            // "None" in the bubble's count instead
  el.dqx.hidden = !st.dq;
  // Extras that weren't there before (the cut-off flag)
  // grow open instead of popping in.
  const now = new Set();
  const entering = st.modeAt && performance.now() - st.modeAt < Motion.ms("move") + 100;
  el.dlist.querySelectorAll(".xtra").forEach(x => { now.add(x.dataset.x); if (!st.dshown.has(x.dataset.x) && !dragging && !entering) growIn(x); });
  if (!dragging) st.dshown = now;
  // Under a finger anywhere (the timeline's handles, the strip): straight
  // there, on the same frame as the timeline. Eased only otherwise.
  dPlace(!(st.drag || st.stripDragging));
  dActSync();
  if (!st.dcentered && !st.unset) { st.dcentered = true; dCenterSel(); }   // the selection, centred, once lines are in
  // Nothing selected but a stop spot: the list opens on its row.
  else if (!st.dcentered && st.unset && st.marker && dlgData()) { st.dcentered = true; dJumpTo(st.marker.t); dScrub(true); }
}

function growIn(n) {
  if (Motion.reduced()) return;
  n.classList.add("grow");
  const h = n.offsetHeight;
  const a = n.animate([{height: "0px", opacity: 0}, {height: `${h}px`, opacity: 1}], {duration: Motion.ms("base"), easing: Motion.EASE});
  followLayout(a);
  a.finished.then(() => n.classList.remove("grow"), () => {});
}
// While rows grow or fold, the box and tabs stay on them every frame:
// the row geometry is re-measured each frame, and an eased move (dPlace)
// aims at the live layout rather than the one measured when it started.
// Once the last one ends, one final measure puts the edges on the real
// row edges (the flag and buttons sit inside the box).
function followLayout(anim) {
  const mine = st;
  st.growing = (st.growing || 0) + 1;
  let live = true;
  const end = () => {
    live = false;
    if (st !== mine) return;
    st.growing = Math.max(0, st.growing - 1);
    if (st.growing || st.ddrag) return;
    st.dgeo = null;
    if (!st.visTw) { st.vis = dTarget(dGeo()); dPaint(st.vis); }
  };
  anim.finished.then(end, end);
  const f = () => {
    if (!live || st !== mine || st.ddrag) return;
    st.dgeo = null;
    if (!st.visTw) { st.vis = dTarget(dGeo()); dPaint(st.vis); }
    requestAnimationFrame(f);
  };
  requestAnimationFrame(f);
}

// ----- time <-> position in the list -----

// Row geometry, cached until the list changes. hm: the part of a row that
// maps to its time (the text, not the flag and buttons under it).
function dGeo() {
  if (st.dgeo) return st.dgeo;
  const items = st.ditems || [];
  // Not kept while the lines are hidden (frames showing): it would hold zeros.
  const keep = g => (el.dscroll.hidden ? g : (st.dgeo = g));
  return keep([...el.dlist.children].map((li, k) => {
    const sp = li.querySelector(".lt > span"), h = li.offsetHeight;
    return {li, kind: items[k].kind, top: li.offsetTop, h,
            hm: sp ? Math.min(h, sp.offsetTop + sp.offsetHeight + 7) : h, t0: items[k].t0, t1: items[k].t1};
  }));
}
// last: for End, the last row holding t (overlapping lines)
function yAt(t, rows, last = false) {
  if (!rows.length) return 0;
  if (last) {
    for (let i = rows.length - 1; i >= 0; i--) {
      const r = rows[i];
      if (t > r.t1) return r.top + r.h;
      if (t >= r.t0 && r.t1 > r.t0) return r.top + (t - r.t0) / (r.t1 - r.t0) * r.hm;
    }
    return rows[0].top;
  }
  for (const r of rows) {
    if (t < r.t0) return r.top;
    if (t <= r.t1 && r.t1 > r.t0) return r.top + (t - r.t0) / (r.t1 - r.t0) * r.hm;
  }
  const z = rows[rows.length - 1];
  return z.top + z.h;
}
function tAt(y, rows) {
  for (const r of rows) {
    if (y < r.top) return r.t0;
    if (y <= r.top + r.hm) return r.t1 > r.t0 ? r.t0 + (y - r.top) / r.hm * (r.t1 - r.t0) : r.t0;
    if (y <= r.top + r.h) return r.t1;
  }
  return rows.length ? rows[rows.length - 1].t1 : 0;
}

// ----- the box and the tabs -----

// u for a point on a rail: past the corner, or partway round it.
function uSide(which, y, g) {
  if (which === "start") return y >= g.T + RAD ? INSET + ARC + (y - g.T - RAD) : INSET + Math.max(0, y - g.T) / RAD * ARC;
  return y <= g.B - RAD ? INSET + ARC + (g.B - RAD - y) : INSET + Math.max(0, g.B - y) / RAD * ARC;
}

// Where everything should be. Being dragged: that edge is the finger, its
// tab on the edge. At rest: a clean cut is the edge; a cut inside a line
// keeps the edge at that row and puts the tab on the rail at the cut.
function dTarget(rows) {
  const D = dlgData();
  if (!D) return null;
  const {start, end} = st;
  const ins = rows.filter(r => (r.kind === "stop" ? r.t0 >= start && r.t0 <= end
    : r.kind === "line" ? inClip({s: r.t0, e: r.t1}, start, end) : r.t1 > start && r.t0 < end));
  if (!ins.length) return null;
  const W = el.dlist.offsetWidth, z = ins[ins.length - 1];
  const ys = yAt(start, rows), ye = yAt(end, rows, true);
  const g = {L: 15, Rr: W - 15, ys, ye};
  const dr = st.ddrag, dS = dr && dr.moved && dr.which === "start", dE = dr && dr.moved && dr.which === "end";
  g.cs = !isClean(D, start); g.ce = !isClean(D, end);
  g.T = dS ? dr.fy : g.cs ? ins[0].top : ys;
  g.B = dE ? dr.fy : g.ce ? z.top + z.h : ye;
  if (dS) g.ys = g.T;
  if (dE) g.ye = g.B;
  g.uS = dS || !g.cs ? 0 : uSide("start", ys, g);
  g.uE = dE || !g.ce ? 0 : uSide("end", ye, g);
  // Dashes only at rest; the edge being dragged stays solid.
  g.dash = {top: g.cs && !dS, bot: g.ce && !dE, sideS: g.cs && !dS, sideE: g.ce && !dE};
  return g;
}

function drawBox(g) {
  const svg = el.dbox;
  svg.setAttribute("width", el.dwrap.offsetWidth);
  svg.setAttribute("height", el.dwrap.offsetHeight);
  if (!g) { svg.innerHTML = ""; return; }
  const {L, Rr, T, B} = g, R = Math.max(0, Math.min(RAD, (B - T) / 2));
  const ys = g.dash.sideS ? Math.max(T + R, Math.min(B - R, g.ys)) : T + R;
  const ye = g.dash.sideE ? Math.max(ys, Math.min(B - R, g.ye)) : B - R;
  const top = `M${L},${T + R} A${R},${R} 0 0 1 ${L + R},${T} L${Rr - R},${T} A${R},${R} 0 0 1 ${Rr},${T + R}`;
  const bot = `M${L},${B - R} A${R},${R} 0 0 0 ${L + R},${B} L${Rr - R},${B} A${R},${R} 0 0 0 ${Rr},${B - R}`;
  const side = (a, b) => (b > a + .5 ? `M${L},${a} L${L},${b} M${Rr},${a} L${Rr},${b}` : "");
  const solid = (g.dash.top ? "" : top) + side(ys, ye) + (g.dash.bot ? "" : bot);
  const dashed = (g.dash.top ? top : "") + side(T + R, ys) + side(ye, B - R) + (g.dash.bot ? bot : "");
  // Same elements every paint, only the shapes change: a rebuilt path
  // restarts the red length-limit pulse each frame and is cut off red when
  // the pulse ends (the box snaps back to orange).
  const [sp, dp] = svg.querySelectorAll("path.bx");
  if (sp && dp && svg.querySelector("#barS")) { sp.setAttribute("d", solid); dp.setAttribute("d", dashed); return; }
  svg.innerHTML = `<path class="bx" d="${solid}"/><path class="bx dash" d="${dashed}"/>
      <line class="bar" id="barS"/><line class="bar" id="barE"/>`;
}

// u -> the point on the outline, its inward normal, and how far round the corner (p).
function outline(which, g, u) {
  const isStart = which === "start", cx = isStart ? g.L + RAD : g.Rr - RAD, cy = isStart ? g.T + RAD : g.B - RAD;
  if (u <= INSET) return isStart ? {x: cx + INSET - u, y: g.T, nx: 0, ny: 1, p: 0} : {x: cx - INSET + u, y: g.B, nx: 0, ny: -1, p: 0};
  if (u <= INSET + ARC) {
    const k = (u - INSET) / RAD, a = isStart ? -Math.PI / 2 - k : Math.PI / 2 - k;
    const x = cx + RAD * Math.cos(a), y = cy + RAD * Math.sin(a);
    return {x, y, nx: (cx - x) / RAD, ny: (cy - y) / RAD, p: (u - INSET) / ARC};
  }
  const d = u - INSET - ARC;
  return isStart ? {x: g.L, y: cy + d, nx: 1, ny: 0, p: 1} : {x: g.Rr, y: cy - d, nx: -1, ny: 0, p: 1};
}

function paintTab(which, g) {
  const tab = which === "start" ? el.tabS : el.tabE, bar = document.getElementById(which === "start" ? "barS" : "barE");
  tab.hidden = !g;
  if (!g) return;
  const w = tab.offsetWidth, h = tab.offsetHeight, dir = which === "start" ? 1 : -1;
  const o = outline(which, g, which === "start" ? g.uS : g.uE);
  // On the edge the tab runs inward from its spot; on the rail it sits a bar's length in.
  const x = o.x + o.nx * o.p * (BAR + w / 2) + dir * (1 - o.p) * (w / 2);
  const y = o.y + o.ny * o.p * (BAR + h / 2);
  tab.style.transform = `translate(${x - w / 2}px, ${y - h / 2}px)`;
  if (bar) {
    bar.classList.toggle("blue", tab.classList.contains("picked") || tab.classList.contains("active"));
    const v = {x1: o.x, y1: o.y, x2: o.x + o.nx * o.p * BAR, y2: o.y + o.ny * o.p * BAR};
    Object.entries(v).forEach(([k, n]) => bar.setAttribute(k, n));
    bar.style.opacity = o.p > .05 ? 1 : 0;
  }
}

function dPaint(g) { if (!el.dbox) return; drawBox(g); paintTab("start", g); paintTab("end", g); dNowPlace(); }

// The preview's place in the lines (between lines, nothing else says where
// the preview is): a short white tick inside the box's left edge, by the
// times, moving down through lines and silences as it plays (the lines' own
// scale, as the box's edges), held where it stopped. Like the frames view's
// white tile; no handle, nothing to grab, taps go through. t null: none
// (nothing played yet, frames showing).
function dNow(t) {
  if (!st) return;
  st.dnowT = t;
  dNowPlace();
}
function dNowPlace() {
  const n = el.dwrap && el.dwrap.querySelector(".dnow");
  if (!n) return;
  const t = st.dnowT;
  // Not while an edge is moved or the pane shows an edge's frame (the dash
  // would mark the playhead while the pane shows the edge, the two
  // disagreeing); back once the pane is the playhead's.
  const edge = st.drag || st.ddrag || st.fdrag || st.stepEdge;
  if (t == null || edge || st.unset || fv() || !dlgMode() || !dlgData() || el.dscroll.hidden) { n.hidden = true; return; }
  const rows = dGeo();
  if (!rows.length) { n.hidden = true; return; }
  n.hidden = false;
  n.style.top = `${yAt(t, rows)}px`;
}

// Redraw the box and tabs: straight there while dragging (the edge is the
// finger), eased otherwise (the shared curve, Motion.ms("base"), 200 ms), e.g. the snap on release.
function dPlace(animate) {
  if (!el.tabS || el.dwrap.hidden || el.dscroll.hidden) return;   // hidden: nothing to measure (frames showing)
  if (st.unset) { st.vis = null; return; }      // no box (hidden by .nosel)
  for (const [tab, which] of [[el.tabS, "start"], [el.tabE, "end"]]) {
    tab.classList.toggle("active", !!st.ddrag && st.ddrag.which === which);
    tab.setAttribute("aria-valuetext", fmt1(which === "start" ? st.start : st.end));
  }
  const tg = dTarget(dGeo());
  st.visTw = null;
  if (!tg || !st.vis || !animate || Motion.reduced() || (st.ddrag && st.ddrag.moved)) { st.vis = tg; dPaint(tg); return; }
  const keys = ["T", "B", "ys", "ye", "uS", "uE"], from = {...st.vis}, t0 = performance.now(), job = st.visTw = {}, mine = st;
  if (keys.every(k => Math.abs(from[k] - tg[k]) < .5)) { st.visTw = null; st.vis = tg; dPaint(tg); return; }
  const step = now => {
    if (st !== mine || st.visTw !== job) return;
    // Rows still growing: aim at where they are now, not where they were.
    if (st.growing) st.dgeo = null;
    const live = st.growing ? dTarget(dGeo()) || tg : tg;
    const q = Math.min(1, (now - t0) / (Motion.ms("base") || 1)), k = Motion.ease(q), g = {...live};
    for (const key of keys) g[key] = from[key] + (live[key] - from[key]) * k;
    st.vis = g;
    dPaint(g);
    if (q < 1) { requestAnimationFrame(step); return; }
    st.visTw = null;
    st.dgeo = null;
    st.vis = dTarget(dGeo()) || live;
    dPaint(st.vis);
  };
  requestAnimationFrame(step);
}

// ----- scrolling, search -----

function dCenter(y, h, smooth) {
  const sc = el.dscroll;
  sc.scrollTo({top: Math.max(0, el.dwrap.offsetTop + y - sc.clientHeight / 2 + h / 2),
               behavior: smooth && !Motion.reduced() ? "smooth" : "auto"});
}
function dCenterSel() {
  if (fv() && !st.unset) { fScrollTo(st.start, 1 / 3); fScrub(); return; }
  if (!dlgMode() || st.unset || !dlgData()) return;
  dGoClip(false);
  dScrub(true);
}
const dJumpTo = t => { if (fv()) fScrollTo(t); else if (dlgData()) dCenter(yAt(t, dGeo()), 0, false); };
function dGoCur(smooth) {
  const li = el.dlist && el.dlist.querySelector("li[data-cur]");
  if (li) dCenter(li.offsetTop, li.offsetHeight, smooth);
}
function dClearQ() { st.dq = ""; el.dq.value = ""; dRender(); }
function dStep(d) {
  const D = dlgData(), n = D && st.dq.trim() ? allMatches(D, st.dq.trim()).length : 0;
  if (!n) return;
  if (st.fview === "frames") fSet("lines");
  st.dcur = (st.dcur + d + n) % n;
  dRender();
  dGoCur(true);
}
// The strip's window band marks where the list is. Silences are squeezed
// into one short row, so the time the list shows swings wildly as they
// scroll past; the band keeps one width instead (a typical screenful of
// this episode: the script's length over the list's height, times the
// visible height) and follows the time at the middle of the list, eased,
// so crossing a long silence reads as a glide.
function dSpan() {
  if (st.dspan) return st.dspan;
  const D = dlgData(), H = el.dwrap.offsetHeight, V = el.dscroll.clientHeight;
  if (!D || !D.lines.length || !H || !V) return 0;
  const len = D.lines[D.lines.length - 1].e - D.lines[0].s;
  return (st.dspan = Math.min(st.dur, len / H * V));
}
function dScrub(instant = false) {
  if (fv()) { fScrub(); return; }
  if (!dlgMode() || !el.win || !dlgData()) return;
  dJumpBtn();
  const rows = dGeo(), sc = el.dscroll, off = el.dwrap.offsetTop;
  const target = tAt(sc.scrollTop + sc.clientHeight / 2 - off, rows);
  // No selection yet: the pane shows the picture at the middle of the list.
  if (st.unset && st.scrub == null && st.thumbS) { st.listT = target; previewTile(st.thumbS, "No selection ·", target); }
  if (st.both) return;       // wide: the band is the card's window (Timeline's)
  if (st.bandC == null || instant === true || Motion.reduced()) {
    cancelAnimationFrame(st.bandRaf);
    st.bandRaf = 0;
    st.bandC = st.bandTo = target;
    drawBand();
    return;
  }
  st.bandTo = target;
  drawBand();                // where it is now (update() may have redrawn the strip)
  if (!st.bandRaf) { st.bandLast = null; st.bandRaf = requestAnimationFrame(bandStep); }
}
function bandStep(now) {
  if (!st || !st.d) return;
  st.bandRaf = 0;
  if (!dlgStrip()) return;
  const dt = st.bandLast == null ? 16 : Math.min(50, now - st.bandLast);
  st.bandLast = now;
  st.bandC += (st.bandTo - st.bandC) * (1 - Math.exp(-dt / 50));   // settles in about 150 ms
  if (Math.abs(st.bandTo - st.bandC) < st.dur / 4000) st.bandC = st.bandTo;
  else st.bandRaf = requestAnimationFrame(bandStep);
  drawBand();
}
function drawBand() {
  const half = dSpan() / 2;
  const [l, w] = stripBox(st.bandC - half, st.bandC + half, 20);
  el.win.hidden = false;
  el.win.style.visibility = "";
  el.win.style.left = `${l}px`;
  el.win.style.width = `${w}px`;
  const W = el.dpanel.clientWidth || 1;
  setTail(el.dpanel, l + w / 2, W);
}

// ----- tapping lines: Start here / End here, Include line / Trim it out -----
// All four land on clean cuts, so one tap clears a run of overlapping lines.

function dOnList(e) {
  if (e.target.closest("li.stop")) { stopEnd(); return; }
  // A silence: Frames opens at its start.
  const gap = e.target.closest("li.gap");
  if (gap) {
    if (st.thumbsOff || st.d.part_id == null) return;
    st.fghost = {a: +gap.dataset.g, b: +gap.dataset.e, s: st.start, e: st.end, u: st.unset};
    fSet("frames", st.fghost.a);
    fScrollTo(st.fghost.a, .3);        // its first row clear of the corner buttons
    return;
  }
  const li = e.target.closest("li.line"), btn = e.target.closest("button[data-act]"), D = dlgData();
  if (!li || !D) return;
  const i = +li.dataset.i;
  if (!btn) {
    // Nothing selected yet: the line tapped is where the clip starts (Start
    // here / End here first would be a second tap for what people mean by
    // the first one). End here is there afterwards.
    if (st.unset) { dAct(D, i, "first"); return; }
    // A tap opens this line's action bubble (Include line / Trim it out on
    // a line the clip starts or ends inside, Start here / End here
    // otherwise), or closes it.
    st.dtapped = st.dtapped === i ? null : i;
    dRender();
    return;
  }
  dAct(D, i, btn.dataset.act);
}
// The action bubble for the tapped line: pointed at its row after every
// redraw; gone while dragging or with no line tapped.
function dActSync() {
  if (fv()) { if (st.dpop) { st.dpop = false; st.dtapped = null; ActPop.hide(); } return; }   // the frames own it while they show
  const D = dlgData(), i = st.dtapped;
  const li = i != null && !st.ddrag && !st.unset && D && !el.dscroll.hidden && !el.dpanel.hidden ? el.dlist.querySelector(`li.line[data-i="${i}"]`) : null;
  if (!li) { if (st.dpop) { st.dpop = false; ActPop.hide(); } return; }
  const l = D.lines[i], cut = cutByStart(l) || cutByEnd(l);
  st.dpop = true;
  // Another version's hit on this line: Hear it (audio and lines switch together).
  const hear = ((st.dalts && st.dalts.get(i)) || []).map(x => [`hear:${x.aud}`, `Hear ${esc(x.tag)}`]);
  ActPop.show(li, cut ? [["inc", "Include line"], ["trim", "Trim it out"]] : [["start", "Start here"], ["end", "End here"]], {
    scroller: el.dscroll, more: hear,
    onAct: a => { st.dpop = false; st.dtapped = null;
      if (a.startsWith("hear:")) return hearVersion(Number(a.slice(5)), l);
      const D2 = dlgData(); if (D2) dAct(D2, i, a); else dRender(); },
    // No redraw here: this runs on the pointerdown of the next tap, and
    // rebuilding the rows under it would swallow that tap's click.
    onDismiss: () => { st.dpop = false; if (st.dtapped === i) { st.dtapped = null; const r = el.dlist.querySelector("li.tapped"); if (r) r.classList.remove("tapped"); } },
  });
}
// Hear another version: its voices, and so its lines; the search stays, on
// the same moment in the new lines.
function hearVersion(aud, l) {
  if (!el.audioSel || !(st.d.audio.tracks || []).some(t => t.index === aud)) return;
  el.audioSel.value = String(aud);
  el.audioSel.dispatchEvent(new Event("change"));
  const D = dlgData(), q = st.dq.trim();
  if (!D) return;
  const M = q ? allMatches(D, q) : [];
  let k = M.findIndex(m => D.lines[m.i].e > l.s - .05 && D.lines[m.i].s < l.e + .05);
  if (k < 0) k = 0;
  st.dcur = k;
  dRender();
  requestAnimationFrame(() => { if (st && st.d) dGoCur(false); });
}
function dAct(D, i, a) {
  const l = D.lines[i], bi = D.lb[i];
  if (!l) return;
  const was = [st.start, st.end];
  if (st.unset && a === "first") {
    // The first tap: just this line, padded as a search result's line is, on
    // clean cuts.
    st.dtapped = null;
    firstPick(cutBefore(D, bi), cutAfter(D, bi));
    padLater(D);
    return;
  }
  if (st.unset && (a === "start" || a === "end")) {
    // The first selection from Start here / End here: about 10 s from or to
    // this line, on clean cuts at both ends.
    st.dtapped = null;
    const [s0, e0] = firstFromLine(D, bi, a === "start");
    settle(s0, e0, a);
    padLater(D);
    return;
  }
  if (a === "start") { st.start = cutBefore(D, bi); if (st.start >= st.end) st.end = cutAfter(D, bi); }
  if (a === "end") { st.end = cutAfter(D, bi); if (st.end <= st.start) st.start = cutBefore(D, bi); }
  // Past a length limit: the other end is pulled in, onto a clean cut inside it.
  const fit = (t, isEnd) => {
    const ok = edgeCuts(D, isEnd).filter(c => isEnd ? c <= t + 1e-6 && c > st.start + .1 : c >= t - 1e-6 && c < st.end - .1);
    // No clean cut inside: the limit itself, on a tenth inside it.
    return ok.length ? (isEnd ? Math.max(...ok) : Math.min(...ok)) : (isEnd ? Math.floor(t * 10 + 1e-6) / 10 : Math.ceil(t * 10 - 1e-6) / 10);
  };
  if (a === "start" || a === "end") {
    [st.start, st.end] = tapLimit(a, st.start, st.end, fit, was);   // fit reads the tapped edge, already set
  }
  const cS = cutByStart(l), cE = cutByEnd(l);
  if (a === "inc") {
    if (cS) st.start = cutBefore(D, bi);
    if (cE) st.end = cutAfter(D, bi);
    // The limit holds here too, like Start here / End here (a line can take
    // a GIF past its 10 s): the edge that moved to take the line in stays,
    // the other end is pulled in.
    [st.start, st.end] = tapLimit(cS ? "start" : "end", st.start, st.end, fit, was);
  }
  if (a === "trim") {
    // At Start: Start goes to just before the next block (the silence goes
    // too); at End: End to just after the previous block.
    const nx = D.blocks[bi + 1], pv = D.blocks[bi - 1];
    if (cS) st.start = nx && nx[0] < st.end ? cutBefore(D, bi + 1) : cutAfter(D, bi, true);
    if (cE) st.end = pv && pv[1] > st.start ? cutAfter(D, bi - 1) : cutBefore(D, bi, true);
  }
  if (st.end - st.start < .1) [st.start, st.end] = was;
  st.dtapped = null;
  if (a === "start" || a === "end") st.lastTouch = a;
  dChanged();
  padLater(D);
  if (a === "end") endToRefine();
}

// A first selection from a line's Start here (fromStart) or End here: the
// line's block plus whole blocks up to about 10 s (GIF: 2 s) the other way,
// never past the length limit.
function firstFromLine(D, bi, fromStart) {
  const B = D.blocks, max = lims().max || Infinity, want = Math.min(defLen(), max);
  if (fromStart) {
    const s0 = cutBefore(D, bi);
    let j = bi;
    while (j + 1 < B.length && B[j + 1][0] < s0 + want && cutAfter(D, j + 1) - s0 <= max) j++;
    return [s0, Math.min(st.dur, Math.max(cutAfter(D, j), Math.min(st.dur, s0 + 1)))];
  }
  const e0 = cutAfter(D, bi);
  let j = bi;
  while (j - 1 >= 0 && B[j - 1][1] > e0 - want && e0 - cutBefore(D, j - 1) <= max) j--;
  return [Math.max(0, Math.min(cutBefore(D, j), e0 - 1)), e0];
}

// The selection changed from the list: everything else follows.
function dChanged() {
  drafts.add(st.key);
  remember();
  if (st.both) reframe();   // wide: the timeline's window glides to its new framing
  else { rezoom(); update(); }   // tiles, strip, header, and the list (dRender)
  dScrub();
}

// ----- dragging Start or End -----
// The box edge is the finger (a marquee), in tenths, live. On release it
// snaps to the nearest clean cut by position, so it never stays inside a
// line's text. A silence never keeps a cut. ↑/↓ jump between cuts.

function dWireTab(tab) {
  const which = tab.dataset.which;
  tab.addEventListener("pointerdown", e => {
    if (e.button || !dlgData()) return;
    e.preventDefault();
    // One finger drags: a second one on the other tab is ignored, and so are
    // its moves and lift (otherwise it takes over the drag, and the first
    // finger then moves the wrong edge).
    if (st.ddrag) return;
    if (e.pointerType === "mouse") tab.focus({preventScroll: true});   // arrows carry on from here
    tab.setPointerCapture(e.pointerId);
    const edgeY = g => (which === "start" ? g.ys : g.ye);
    const before = st.vis ? el.dwrap.getBoundingClientRect().top + edgeY(st.vis) : null;
    Step.hide();
    st.ddrag = {which, pid: e.pointerId, y: e.clientY, y0: e.clientY, off: 0, moved: false, raf: 0, fy: 0, was: [st.start, st.end], t0: performance.now()};
    st.lastTouch = which;
    st.dtapped = null;
    dRender();                 // flags and buttons hide for the drag, so rows never move under it
    // Hiding them can move this edge (rows above it got shorter): scroll the
    // list by the same amount, so nothing moves under the pointer, and paint
    // the box there at once (no eased move to fight the drag).
    const g = dTarget(dGeo());
    if (g && before != null) el.dscroll.scrollTop += el.dwrap.getBoundingClientRect().top + edgeY(g) - before;
    st.visTw = null;
    st.vis = g;
    dPaint(g);
    const r = tab.getBoundingClientRect();
    st.ddrag.off = e.clientY - (r.top + r.height / 2);
    applyPicked();
    updateTiles();
    dLoop();
  });
  tab.addEventListener("pointermove", e => {
    const d = st && st.ddrag;
    if (!d || e.pointerId !== d.pid) return;
    d.y = e.clientY;
    if (!d.moved && Math.abs(d.y - d.y0) < 3) return;
    d.moved = true;
    dDragUpdate();
  });
  const up = e => {
    const d = st && st.ddrag;
    if (!d || (e && e.pointerId != null && e.pointerId !== d.pid)) return;
    cancelAnimationFrame(d.raf);
    const D = dlgData();
    if (d.moved && D) {
      const rows = dGeo(), isEnd = d.which === "end", {max} = lims();
      let best = null, bd = Infinity;
      for (const c of edgeCuts(D, isEnd)) {
        if (max && (isEnd ? c - st.start : st.end - c) > max + 1e-6) continue;    // never past the max
        const dist = Math.abs(yAt(c, rows, isEnd) - d.fy);
        if (dist < bd) { bd = dist; best = c; }
      }
      // Edges stop between lines.
      if (best != null) { if (isEnd) st.end = best; else st.start = best; }
    }
    st.ddrag = null;
    st.limHit = null;
    limHold(null);                      // red at the max fades back
    st.touchEnd = performance.now();
    dChanged();
    if (which === "end" && e && e.type === "pointerup" && endToRefine()) return;   // not an interrupted touch
    if (!d.moved && stepTap(d)) Step.show(which, tab);     // a quick tap: the step arrows
  };
  tab.addEventListener("pointerup", up);
  tab.addEventListener("pointercancel", up);
  tab.addEventListener("lostpointercapture", up);   // a lift never seen: the drag still ends
  tab.addEventListener("keydown", e => { if (dKey(which, e)) e.stopPropagation(); });
}

// ↑/← previous clean cut, ↓/→ next; the list follows the edge. True if handled.
function dKey(which, e) {
  const k = {ArrowUp: -1, ArrowLeft: -1, ArrowDown: 1, ArrowRight: 1}[e.key], D = dlgData();
  if (!k || !D || e.altKey || e.ctrlKey || e.metaKey) return false;
  e.preventDefault();
  const cur = which === "start" ? st.start : st.end;
  const ts = edgeCuts(D, which === "end").sort((a, b) => a - b);
  const nx = k > 0 ? ts.find(x => x > cur + .05) : [...ts].reverse().find(x => x < cur - .05);
  if (nx == null) return true;
  const {max} = lims();
  if (max && (which === "end" ? nx - st.start : st.end - nx) > max + 1e-6) { limFlash("red", which); return true; }
  if (which === "start" && nx < st.end) st.start = nx;
  if (which === "end" && nx > st.start) st.end = nx;
  st.lastTouch = which;
  dChanged();
  dShowEdge(which);
  return true;
}
// Scroll the list just enough to keep a moved edge in view.
function dShowEdge(which) {
  const rows = dGeo(), y = which === "start" ? yAt(st.start, rows) : yAt(st.end, rows, true);
  const sc = el.dscroll, top = y + el.dwrap.offsetTop, M = 48;
  if (top < sc.scrollTop + M || top > sc.scrollTop + sc.clientHeight - M)
    sc.scrollTo({top: Math.max(0, top - sc.clientHeight / 2), behavior: Motion.reduced() ? "auto" : "smooth"});
}
// A blue Start or End (last touched) takes the arrow keys even without
// focus, e.g. after Start here, unless typing somewhere or another control has them.
document.addEventListener("keydown", e => {
  if (!st || !st.d || !dlgMode() || st.unset || st.ddrag) return;
  if (st.lastTouch !== "start" && st.lastTouch !== "end") return;
  const f = document.activeElement;
  // main is the scroll box (tabindex -1): a click on a blank spot focuses it; not a control.
  if (f && f !== document.body && f !== $app && f.matches("input, select, textarea, button, a, [tabindex]")) return;
  dKey(st.lastTouch, e);
});

function dDragUpdate() {
  const d = st.ddrag, rows = dGeo(), isEnd = d.which === "end";
  let y = d.y - d.off - el.dwrap.getBoundingClientRect().top;
  // At least a line's height between Start and End, and never past the
  // first or last row (beyond them the list would grow and scroll forever).
  const other = isEnd ? yAt(st.start, rows) : yAt(st.end, rows, true);
  y = isEnd ? Math.max(y, other + 24) : Math.min(y, other - 24);
  const first = rows[0], last = rows[rows.length - 1];
  y = Math.max(first.top, Math.min(last.top + last.h, y));
  // The max length is a hard stop: the edge stays there and flashes red.
  const {max} = lims();
  let hit = false;
  if (max) {
    const yl = isEnd ? yAt(st.start + max, rows, true) : yAt(st.end - max, rows);
    if (isEnd ? y > yl : y < yl) { y = yl; hit = true; }
  }
  d.fy = y;
  const t = r10(tAt(y, rows));
  if (isEnd) st.end = dragStop("end", Math.min(st.dur, Math.max(t, r10(st.start + .1))), hit);
  else st.start = dragStop("start", Math.max(0, Math.min(t, r10(st.end - .1))), hit);
  // Only what changed: header, tiles, the strip's selection, box and tabs.
  dHead();
  syncSave();          // the length on Export
  updateTiles();
  const [sl, sw] = stripBox(st.start, st.end, 8);
  el.ssel.style.left = `${sl}px`;
  el.ssel.style.width = `${sw}px`;
  if (st.both) tlBar();      // wide: the timeline side moves on the same frame
  dPlace(false);
  dScrub();
}

// The list scrolls when the finger nears its top or bottom.
function dLoop() {
  const d = st && st.ddrag;
  if (!d) return;
  const r = el.dscroll.getBoundingClientRect();
  let v = 0;
  if (d.moved && d.y < r.top + 40) v = -Math.ceil((r.top + 40 - d.y) / 5);
  else if (d.moved && d.y > r.bottom - 40) v = Math.ceil((d.y - (r.bottom - 40)) / 5);
  // Pinned at the max length: no scrolling further that way, so the
  // lines don't slide under an edge that can't follow them. Back the other
  // way (shortening) still scrolls.
  if (st.limHit === d.which && (d.which === "end" ? v > 0 : v < 0)) v = 0;
  if (v) { el.dscroll.scrollTop += v; dDragUpdate(); }
  d.raf = requestAnimationFrame(dLoop);
}

// ----- the Go to marker, the cut-off bubble, the line under the pane -----

// The Go to marker: after search's Go to 13:15, a thin blue line at that
// time with a small `13:15` label, so the spot is plain to see: in the
// lines between the rows at that time (proportional within a gap, at a
// line's top inside one), in the frames across the tile that holds it
// (placed in the tile by time), and a small tick on the rough bar. It stays
// until the next change (a pick, an edge drag, a tap, another search), then
// fades.
function goMark(t) {
  goClear(true);
  st.goMark = {t, sel: `${st.unset}:${st.start}:${st.end}`, at: performance.now()};
  goDraw();
}
// A tap anywhere but the search sheet is the next change.
document.addEventListener("click", e => {
  if (st && st.goMark && performance.now() - st.goMark.at > 300 && !e.target.closest(".dsheet")) goClear();
}, true);
function goClear(now = false) {
  const nodes = [...document.querySelectorAll(".gomark")];
  if (st) st.goMark = null;
  for (const n of nodes) {
    if (now || Motion.reduced()) { n.remove(); continue; }
    n.classList.add("out");
    setTimeout(() => n.remove(), Motion.ms("base") + 50);
  }
}
function goDraw() {
  const g = st && st.goMark;
  if (!g || !el.dwrap) return;
  if (g.sel !== `${st.unset}:${st.start}:${st.end}`) { goClear(); return; }   // the selection changed: a pick, End here, a drag
  const mk = (box, cls) => {
    let n = box.querySelector(`:scope > .gomark.${cls}`);
    if (!n) {
      n = document.createElement("div");
      n.className = `gomark ${cls}`;
      n.setAttribute("aria-hidden", "true");
      n.innerHTML = `<span>${shortTime(Math.floor(g.t))}</span>`;
      box.appendChild(n);
    }
    return n;
  };
  // The rough bar's tick.
  if (el.strip) mk(el.strip, "gstrip").style.left = `${g.t / st.dur * 100}%`;
  // The lines.
  const lines = dlgMode() && !fv() && !el.dwrap.hidden ? dGeo() : [];
  if (lines.length) {
    let y = null, prev = null;
    for (const r of lines) {
      if (g.t >= r.t0 && g.t <= r.t1) { y = r.top; break; }
      if (g.t < r.t0) { y = prev ? prev.top + prev.h + (g.t - prev.t1) / Math.max(1e-6, r.t0 - prev.t1) * (r.top - prev.top - prev.h) : r.top; break; }
      prev = r;
    }
    if (y == null) y = prev.top + prev.h;
    mk(el.dwrap, "glines").style.top = `${Math.round(y)}px`;
  } else el.dwrap.querySelectorAll(":scope > .gomark").forEach(n => n.remove());
  // The frames.
  const fr = fv() && el.dframes && !el.dfscroll.hidden ? el.dframes.children : null;
  if (fr && fr.length) {
    const k = Math.max(0, Math.min(fr.length - 1, Math.floor(g.t / FR_STEP))), li = fr[k], im = li.querySelector(".frs-img") || li;
    const n = mk(el.dfscroll, "gframes"), f = (g.t - +li.dataset.t) / FR_STEP;
    n.style.left = `${el.dframes.offsetLeft + li.offsetLeft + im.offsetLeft + f * im.offsetWidth}px`;
    n.style.top = `${el.dframes.offsetTop + li.offsetTop + im.offsetTop}px`;
    n.style.height = `${im.offsetHeight}px`;
  } else if (el.dfscroll) el.dfscroll.querySelectorAll(":scope > .gomark").forEach(n => n.remove());
}

// The cut-off warning, tapped: a bubble under the box saying what's cut,
// then Find's own Include line / Trim it out (dAct), the fix made in place.
// Two different lines cut: a row per edge (Start, End). One line running
// through the whole clip: Include line only (both edges grow to cover it).
function cutPop(btn) {
  const D = dlgData();
  if (!D || st.unset) return;
  if (ActPop.isOpen() && ActPop.anchor() === btn) { ActPop.hide(); return; }
  let ls = null, le = null;
  D.lines.forEach((l, i) => {
    if (l.s >= st.end || !inClip(l)) return;
    if (ls == null && cutByStart(l)) ls = i;
    if (cutByEnd(l)) le = i;
  });
  if (ls == null && le == null) return;
  const head = CUT_SAYS({s: ls != null, e: le != null});
  const two = [["inc", "Include line"], ["trim", "Trim it out"]];
  if (ls != null && ls === le) {
    ActPop.show(btn, [["inc", "Include line"]], {head, onAct: () => dAct(D, ls, "inc")});
    return;
  }
  if (ls == null || le == null) {
    const i = ls != null ? ls : le;
    ActPop.show(btn, two, {head, onAct: k => dAct(D, i, k)});
    return;
  }
  const rows = [{label: "Start", acts: two.map(([k, t]) => [`s-${k}`, t])}, {label: "End", acts: two.map(([k, t]) => [`e-${k}`, t])}];
  ActPop.show(btn, null, {head, rows, onAct: a => { const [w, k] = a.split("-"); dAct(D, w === "s" ? ls : le, k); }});
}
// A tap on the box: Find in its normal size (full screen would change
// everything at once and the tapped box would vanish), the switch
// sliding to Find, on its lines (from frames too) at the tapped line; a
// preview playing pauses. Phone and wide alike.
function plOpen() {
  if (!st || st.unset || st.d.unclippable || el.pLine.classList.contains("say")) return;
  const t = st.plT != null ? st.plT : st.start;
  if (st.ap && st.ap.playing) st.ap.audio.pause();
  if (st.mode !== "dialogue") setMode("dialogue");
  if (st.mode !== "dialogue") return;                 // Find greyed (nothing to show)
  if (dlgTrack() && fv()) fSet("lines");
  const me = st, go = () => { if (st === me && st.d && dlgMode()) dJumpTo(t); };
  requestAnimationFrame(go);
  setTimeout(go, Motion.ms("move") + 40);               // after the slide's own re-fit
}

// The dialogue line under the pane (over the paused frame it would read as
// burned-in subtitles): in a small dark box just under the picture, the
// app's dialogue icon (Find's switcher's) then one line with an ellipsis.
// The line at the pane's frame, also while a preview plays, burned-in
// subtitles or not: icon in the accent, text upright and bright. In a
// silence it shows the last line before that frame within the clip, tagged
// EARLIER, or with none before the next one ahead, tagged NEXT, grey and
// italic (grey against white alone doesn't say which line is being spoken).
// No line in the clip at all: "No dialogue in clip" (blank would read as if
// the box had gone). Video only: a GIF has no box. No dialogue at all: no
// box and no room.
// A tap on the line: Find in its normal size on that line (on the clip's
// Start for No dialogue in clip), pausing a preview (plOpen). The cut-off
// warning sits at its right end, a red outlined triangle, while a line in
// the clip is cut; a tap opens the cut-off bubble under it.
// It holds still while an edge is dragged (it would flicker on every move)
// and catches up on release.
function cutEdges(D) {
  const key = `${st.start}|${st.end}`;
  if (st.cutMemo && st.cutMemo.key === key && st.cutMemo.D === D) return st.cutMemo;
  let s = false, e = false;
  for (const l of D.lines) {
    if (l.s >= st.end) break;
    if (!inClip(l)) continue;
    if (cutByStart(l)) s = true;
    if (cutByEnd(l)) e = true;
  }
  return (st.cutMemo = {key, D, s, e});
}
const CUT_SAYS = c => `Dialogue cut off ${c.s && c.e ? "at both ends" : c.s ? "at the start" : "at the end"}`;
// The box under the pane, then the screen's fit when it came or went
// (otherwise Video ⇄ GIF, where the box leaves and returns, leaves the page
// 44 px taller than a phone's screen, scrollable, the Export bar off its
// place, and Find's card shrinking as it re-fits against the overflow).
function tileLines() {
  const P = el.pLine, was = P ? P.hidden : true;
  tileLinesDraw();
  if (P && P.hidden !== was && st && st.d) {
    if (el.dscroll && dlgMode()) { st.dlistH = 0; fitDlist(); }
    fillNow();
  }
}
function tileLinesDraw() {
  dNowPlace();                          // the list's playhead dash follows what the pane shows
  const P = el.pLine;
  if (!P) return;
  // GIF: no box at all, and no room for it (the preview already draws the
  // caption as it'll be burned in; the summary row says No caption /
  // 2 captions, and the Caption editor is in Clip options).
  if (isGif()) {
    if (!P.hidden) P.hidden = true;
    st.plT = null;
    if (ActPop.isOpen() && ActPop.anchor() === P.querySelector(".pl-warn")) ActPop.hide();
    return;
  }
  const D = !st.unset ? dlgData() : null;
  const rows = D ? D.lines : [];
  const W = P.querySelector(".pl-warn"), A = P.querySelector(".pl-act");
  // No lines yet (or none in the wanted language): what the track is doing,
  // in the box's grey (renderLines, st.dlgSay).
  const say = !st.unset && !D ? st.dlgSay : null;
  P.classList.toggle("say", !!say);
  if (say) {
    P.hidden = false;
    st.plT = null;
    W.hidden = true;
    P.classList.remove("on", "none");
    const tg = P.querySelector(".tag"), sp = P.querySelector(".tx");
    tg.hidden = true;
    if (sp.textContent !== say.text) sp.textContent = say.text;
    if (A.dataset.h !== say.btns) { A.innerHTML = say.btns; A.dataset.h = say.btns; }
    A.hidden = !say.btns;
    return;
  }
  if (!A.hidden) A.hidden = true;
  P.hidden = st.unset || !D || !rows.length;
  if (P.hidden) { st.plT = null; return; }
  if (!st.drag && !st.stripDragging) {
    const c = D ? cutEdges(D) : null, on = !!c && (c.s || c.e);
    if (W.hidden === on) W.hidden = !on;
    if (on && W.getAttribute("aria-label") !== CUT_SAYS(c)) W.setAttribute("aria-label", CUT_SAYS(c));
    if (!on && ActPop.isOpen() && ActPop.anchor() === W) ActPop.hide();
  }
  const pf = paneFrame(), t = pf.t;
  // Only lines in the clip: none there, "No dialogue in clip" (its room kept).
  const inC = x => x.e > st.start + .1 && x.s < st.end - .1;
  let l = rows.find(x => x.s <= t + .02 && t < x.e && inC(x)), tag = "";
  if (!l) {
    for (const x of rows) { if (x.s > t) break; if (inC(x)) l = x; }                  // the last one before, within the clip
    if (l) tag = "Earlier";
    else if ((l = rows.find(x => x.s > t && inC(x)) || null)) tag = "Next";             // else the next one ahead, within the clip
  }
  const txt = l ? l.t.replace(/\n/g, " ") : "No dialogue in clip";
  st.plT = l ? l.s : null;
  P.classList.toggle("on", !!l && !tag);
  P.classList.toggle("none", !l);
  const tg = P.querySelector(".tag"), sp = P.querySelector(".tx");
  if (tg.textContent !== tag) tg.textContent = tag;
  tg.hidden = !tag;
  if (sp.textContent !== txt) sp.textContent = txt;
}

// ----- preview stills: full-res frames at Start and End, no subtitles -----

function stillUrl(t) {
  const p = new URLSearchParams({t, ...itemParams(st.item)});
  if (drawSubsOnStills()) p.set("sub_id", st.subId);
  return `/api/still?${p}`;
}

export {
  bindDialogue, bothFits, dCenter, dCenterSel, dChanged, dGeo, dGoClip, dGoCur, dJumpBtn, dJumpTo,
  dNotes, dPaint, dPlace, dRender, dScrub, dSearchRow, dHoldSpot, dTrackChanged, dviewNav, layoutCheck, linesChanged,
  dNow, goClear, goDraw, goMark, matchesAudio, paintReading, pickerOrder, plainFirst, segInd, setMode, stillUrl, tAt, tileLines,
  voicesMap, WIDE, yAt
};
