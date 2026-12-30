// Media Clips: Clip screen, Find: dialogue tracks, the dialogue search sheet, read on open.

import {cutsAround, snapS, spansCover, textToSecs, updateTiles} from "./refine.js";   // load order
import {esc} from "../core.js";
import {Me} from "../account.js";
import {api, itemParams, langName, Settings, shortTime} from "../util.js";
import {cutEndAt, cutStartAt, DLG_PAD, endWithin, idxNextBtn, Motion, startWithin} from "../shared.js";
import {
  CHEV, CHEV_L, findIn, followKeyboard, PageLock, FULL_SVG, INFO_FILL, INFO_SVG, markMatches, SW_FRAMES, SW_LINES, XSVG
} from "../ui.js";
import {el, st} from "./clip.js";
import {
  audioTags, audioTrack, CC_IN_VIDEO, curTrack, IMAGE_SUBS, SUB_NAMES, subsOn
} from "./tracks.js";
import {renderAdvSum} from "./preview.js";
import {applyAnalysis, isGif, loadCaption, loadLines, renderCaps, renderLines} from "./export.js";
import {lims, placeAt, rezoom, setRange, settle} from "./range.js";
import {FindFull, fScrollTo, fSet, fv} from "./frames.js";
import {
  dCenter, dGeo, dGoCur, dNotes, dRender, dScrub, dSearchRow, goClear, goMark, layoutCheck, matchesAudio,
  paintReading, plainFirst, setMode, voicesMap, WIDE, yAt
} from "./lines.js";
import {Nav} from "../main.js";

// =================== Dialogue mode ===================
// A second editor over the same Start and End, led by the subtitles: the
// whole script as a list, the clip as a rounded box drawn over it, Start
// and End as tabs on its edges. Works in tenths of a second. Clean cuts sit
// in the silences between talk blocks (overlapping lines merged), padded
// by the dialogue padding (0.5 s), capped at half the silence.

const r10 = t => Math.round(t * 10) / 10;
// The other edge at a length limit, on a tenth and never past it: "the edge
// at exactly limit, then r10" rounds outward about half the time when the
// fixed edge sits off a tenth (a snapped cut, a line edge), so a "10 s" GIF
// would come out 10.04 s and be refused, and Export would grey at the max.
// endWithin / startWithin: shared.js (the length rules), re-exported here.

const r3 = t => Math.round(t * 1000) / 1000;   // a snapped edge's exact time (snap points), to the ms
const CUT_TOL = .1;   // subtitle timing slop: a cut this close to a line's edge doesn't cut it
// The one rule for every part of the page (box, flags, counts, tiles, the
// timeline card's line): a line is in the clip only if it overlaps it by
// more than CUT_TOL, and Start or End cuts it only if it lands more than
// CUT_TOL inside it. The box (isClean) works the same way; if the flags and
// counts didn't, a line a hair past Start would be flagged while the box
// draws a clean cut.
const inClip = (l, a = st.start, b = st.end) => l.e > a + CUT_TOL && l.s < b - CUT_TOL;
const cutByStart = (l, a = st.start, b = st.end) => inClip(l, a, b) && l.s < a - CUT_TOL;
const cutByEnd = (l, a = st.start, b = st.end) => inClip(l, a, b) && l.e > b + CUT_TOL;
// Dialogue mode always shows the tenth (14:10.0), so widths never change while dragging.
const fmt1 = t => { const r = r10(t), w = Math.floor(r + 1e-9); return `${shortTime(w)}.${Math.round((r - w) * 10)}`; };
const fmtDur = d => (d < 60 ? `${r10(d) % 1 ? r10(d).toFixed(1) : Math.round(d)} s` : shortTime(Math.round(d)));
// Wide screens: from 680 px of width (an unfolded foldable, a tablet, a
// desktop window), Find on the left and Refine on the right, editing the
// same selection; no mode switch. Only when Find has something to show,
// dialogue or frames (neither: one column, Refine). st.mode keeps the
// phone's choice, so narrowing (rotating, folding) goes back to it, with the
// selection unchanged. In both, Find's side runs as in Dialogue mode
// (dlgMode() is true); Refine's card stays up beside it.
const dlgMode = () => !!st && (st.mode === "dialogue" || !!st.both);
// The rough strip in Dialogue mode's way (a tap jumps the list, the band is
// the list's stretch). Wide (both panes) uses Timeline's way instead: tap or
// drag moves the clip, the band is the card's window (the list's own
// scrollbar already says where it is).
const dlgStrip = () => !!st && st.mode === "dialogue" && !st.both;
// On screen: whole seconds only (tile captions, the clip length). Tenths
// matter only for cutting around dialogue; they stay in Exact times.
// Except a clip under a second (0.4 s would read 0:00): its length shows
// the tenth, 0:00.4.
const fmtT = t => shortTime(r10(t));
const fmtLen = t => (r10(t) < 1 ? fmt1(t) : shortTime(Math.round(r10(t))));
// Dialogue padding (0.5 s) and the silence that makes a gap row (30 s): fixed, not settings.
// A GIF has no padding (a silent GIF gains nothing from it, only frames
// after the caption has gone): its line picks sit on the line's own times
// (in tenths, so up to a tenth outside it).
const padS = () => (isGif() ? 0 : DLG_PAD);
const gapS = () => 30;
const RAD = 10, INSET = 8, BAR = 8, ARC = Math.PI * RAD / 2;
const READABLE = new Set(["srt", "subrip", "ass", "ssa", "vtt", "webvtt"]);
// Captions carried inside the video stream (EIA-608/708 on WEB-DLs): no
// read can list them, so they're never a text track here.

// ----- which track the list reads -----

// Text tracks the server can read (an external one only as srt/ass/vtt).
// Image tracks (PGS) count once the index's OCR has read lines from them.
const ocrRead = t => { const a = ((st.d.subtitles.analysis || {}).tracks || {})[String(t.id)]; return !!a && a.kept > 0; };
const textTracks = () => (st.d.subtitles.tracks || []).filter(t => IMAGE_SUBS.has(t.codec) ? ocrRead(t)
  : !CC_IN_VIDEO.has(t.codec) && (!t.external || READABLE.has(t.codec)));
// The burn-in track when it's text; otherwise the one picked here, or the
// server's choice (clipper.dialogue_track: forced tracks last).
// Only the wanted language is picked by itself (the viewing's subtitles,
// else the Dialogue language setting; untagged tracks count). Another
// language only when chosen: Use Danish, the Dialogue track picker, or a
// burn-in track picked by hand.
const LANG_ALIASES = {fra: "fre", deu: "ger", zho: "chi", nld: "dut", ces: "cze", ell: "gre", ron: "rum",
                      isl: "ice", msa: "may", slk: "slo", eus: "baq", nob: "nor", nb: "nor", fil: "tgl", scr: "hrv"};
const langNorm = l => { const c = (l || "").toLowerCase(); return LANG_ALIASES[c] || c; };
const wantLang = () => langNorm(st.d.subtitles.dialogue_lang || Settings.get("dlgLang") || "eng");
function textLang(t) {
  const a = ((st.d.subtitles.analysis || {}).tracks || {})[String(t.id)];
  return a && a.lang && a.lang !== "und" ? a.lang : t.lang;
}
// What the ingest rules made of each track, once the file has been read
// (server: ingest.py; "analysis" in the details and in /api/sub-lines):
// the text's own language, and whether it's full dialogue or only signs
// and songs.
const trackInfo = t => ((st.d.subtitles.analysis || {}).tracks || {})[String(t.id)] || null;
const dialogueOk = t => { const a = trackInfo(t); return !a || a.role === "full"; };
// Read and nothing in it: never the dialogue track, whatever picked it. An
// empty untagged track as the dialogue would be a blank list with only
// Report wrong dialogue; Request subtitles is on the unavailable notice.
// Labelled No text counts too.
const emptyTrack = t => { const a = trackInfo(t), L = linesOf(t);
  return (!!a && ((a.kept === 0 && a.role !== "full") || a.role === "empty")) || !!(L && L.state === "ok" && !L.all.length); };
const langOk = t => { const l = langNorm(textLang(t)); return !l || l === "und" || l === wantLang(); };
// Burn-in and dialogue are different tracks AND the burn-in track holds
// dialogue (or hasn't been read, so it might): only then can their lines
// differ. Watched with signs/songs, commentary or an empty track, the
// dialogue coming from the transcript is the intended setup, no warning
// (the ⓘ doesn't turn amber).
function splitTracks() {
  // Burn-in off: no subtitles in the clip to differ.
  const cur = curTrack(), dt = dlgTrack();
  if (!subsOn() || !cur || !dt || cur === dt) return false;
  const a = trackInfo(cur);
  if (a && sameScript(cur, dt)) return false;
  return !a || a.role === "full";
}
// Two tracks the reading grouped as one script (near-duplicate words, e.g.
// an .srt and the file's SDH copy) and found in sync with each other: the
// burn-in and the lines are the same words at the same times, so no split
// warning ("lines may differ" would be false). A copy timed for another
// release (out_of_sync) still warns.
function sameScript(x, y) {
  const a = trackInfo(x), b = trackInfo(y);
  if (!a || !b || a.out_of_sync || b.out_of_sync) return false;
  return String(a.same_as || x.id) === String(b.same_as || y.id);
}
function dlgTrack() {
  // Only a track being burned in steers the dialogue (with Subtitles Off
  // the picked track is just the last choice, not a choice).
  const cur = subsOn() ? curTrack() : null, tt = textTracks(), d = st.d.subtitles;
  // A track picked in the ⓘ's Dialogue track picker comes first (with the
  // burn-in track first, subtitles on English track 1 would make a pick of
  // track 2 ignored and the picker go back). Changing the audio track clears
  // the pick, as does picking the track that would be used without one.
  if (st.dlgPick != null) {
    const p = tt.find(t => String(t.id) === String(st.dlgPick));
    if (p && !emptyTrack(p)) return p;
  }
  // The audio decides the lines: the text written for the voices picked (a
  // dub's own script, or the translation for the original voices), plain
  // before SDH; the rules' pick, then the watched track, first when they
  // fit. The burn-in track doesn't override that (it's its own choice).
  // Only a text in the wanted language (langOk): otherwise a Russian image
  // track, read by the English OCR as gibberish, counts as "text for
  // English voices" and becomes the lines of a TrueHD track whose own
  // script is paired with the other English audio.
  const vm = voicesMap(), fits = tt.filter(t => { const a = trackInfo(t);
    return a && a.role === "full" && !emptyTrack(t) && langOk(t) && matchesAudio(t, vm); });
  if (fits.length) {
    const def0 = fits.find(t => String(t.id) === String(d.dialogue));
    return def0 || (cur && fits.includes(cur) ? cur : plainFirst(fits)[0]);
  }
  // No text for these voices: the next best.
  if (cur && tt.includes(cur) && langOk(cur) && dialogueOk(cur) && !emptyTrack(cur)) {
    // A sidecar copying a track inside the file (a Bazarr .srt can be out
    // of sync): the inside one, the same words timed for this release
    // (ingest picks it as the original).
    const a = trackInfo(cur), twin = cur.external && a && a.same_as && tt.find(t => String(t.id) === String(a.same_as));
    return twin && !twin.external && !emptyTrack(twin) ? twin : cur;
  }
  const def = tt.find(t => String(t.id) === String(d.dialogue));
  return def && !emptyTrack(def) ? def : null;
}
// Text tracks in other languages, one per language, as "Use Danish" offers.
function dlgOffers() {
  const seen = new Set(), out = [];
  for (const t of plainFirst(textTracks())) {             // a language's plain track, not its SDH copy
    const l = langNorm(textLang(t));
    if (langOk(t) || !dialogueOk(t) || seen.has(l)) continue;
    seen.add(l);
    out.push(t);
  }
  return out.sort((a, b) => a.forced - b.forced).slice(0, 3);
}
function dlgReason() {
  const tracks = st.d.subtitles.tracks || [];
  if (!tracks.length) return "no subtitle track";
  // Only closed captions carried inside the video (EIA-608/708): no read
  // in the app uses them. They get their own reason: they aren't image
  // subtitles, and no read of them failed.
  if (tracks.every(t => CC_IN_VIDEO.has(t.codec))) return "captions in video only";
  // The image formats actually there (not always PGS: DVD rips carry
  // VobSub, read by OCR like PGS).
  if (!textTracks().length) {
    const img = [...new Set(tracks.filter(t => IMAGE_SUBS.has(t.codec)).map(t => SUB_NAMES[t.codec]))];
    return `image subtitles only${img.length && Me.admin ? ` (${img.join(", ")})` : ""}`;   // format names: admins only
  }
  // Read, and the wanted language's tracks hold only signs and songs.
  const read = textTracks().filter(t => trackInfo(t) && langNorm(textLang(t)) === wantLang());
  if (read.length && read.every(t => trackInfo(t).role === "commentary"))
    return `only commentary in ${langName(wantLang())}`;
  if (read.some(t => !dialogueOk(t)))
    return `only signs and songs in ${langName(wantLang())}`;
  return `no ${langName(wantLang())} text subtitles`;
}
// The badge on the greyed Find (its popover is a sibling of the switch, in
// #segwrap, so it hangs under it); the Refine card's box keeps the sentence.
// Neither dialogue nor frames: the bubble names both ("No searchable
// dialogue" alone leaves out half the reason).
const unavailHtml = () => subInfoHtml(framesOk() ? true : "both");
// Frames turn out missing after the screen is drawn (thumbnails 404), so
// framesSync re-draws the greyed Find's ⓘ when that flips.
function unavailSync(force = false) {
  if (!el.unavail) return;
  const k = framesOk() ? "dlg" : "both";
  if (force || el.unavail.dataset.k !== k) { el.unavail.innerHTML = unavailHtml(); el.unavail.dataset.k = k; }
  el.unavail.hidden = !!st.both || findOk();
}

// ⓘ beside "Unavailable · …": why there's no dialogue, Request subtitles
// (one open request per item per person; it lands on /admin's Reports card,
// no automatic fetch), and, when the only tracks were taken for commentary,
// a way to say they aren't.
const commentaryOnly = () => /^only commentary/.test(dlgReason());
function subInfoHtml(badge = false) {
  const r = dlgReason(), lang = langName(wantLang());
  const srv = (Me.user && Me.user.server) || "the server";
  // The effect first, in the user's terms (dialogue search is what Find
  // is for; a message about subtitles doesn't say that search is what's
  // missing), then the cause.
  const ir = st.imgRead && st.imgRead.state;
  const cause = /^no subtitle track/.test(r) ? `No subtitles on ${srv}.`
    : /^image subtitles/.test(r) && ir === "off" ? `${r[0].toUpperCase()}${r.slice(1)}.`
    : /^image subtitles/.test(r) && imgBusy() ? (imgText().replace(/\. Frames work meanwhile\.$/, "") + ".")
    : /^image subtitles/.test(r) ? "Image subtitles couldn't be read."
    : /^captions in video/.test(r) ? "Captions inside the video can't be searched."
    : commentaryOnly() ? `Only commentary tracks in ${lang}.`
    : `No ${lang} subtitles.`;
  // both: no frames either; one button files whichever reports aren't open.
  const both = badge === "both";
  const asked = both ? !!(st.d.subs_requested && st.d.frames_requested) : !!st.d.subs_requested;
  // Being read now (read on open): nothing to report yet.
  const busy = imgBusy() && /^image subtitles/.test(r) && !both;
  const head = both ? "No dialogue or frames" : busy ? "Dialogue not ready" : "No searchable dialogue";
  // Image subtitles off on this server: the second line says so.
  const off = ir === "off" && /^image subtitles/.test(r) ? ["Reading them is off on this server."] : [];
  const causes = [cause, ...off, ...(both ? ["No preview thumbnails."] : [])];
  const req = both ? `data-bothreq` : `data-subreq`, label = both ? "Report missing" : "Report missing dialogue";
  // badge: the popover comes straight out of the ⓘ (its tail on it),
  // above it when there's room (data-prefer).
  const inner = `<span class="why"><b>${head}</b>${causes.map(c => `<span class="cause">${esc(c)}</span>`).join("")}</span>
        <span class="acts"${busy ? " hidden" : ""}><button class="btn sm" type="button" ${req}${asked ? " disabled" : ""}>${asked ? "Reported" : label}</button>${
        commentaryOnly() ? `<button class="linkbtn" type="button" data-notcomm>Not commentary</button>` : ""}${
        idxNextBtn(st.d.rating_key)}</span>
        <span class="note err subpop-err" role="alert"></span>`;
  if (badge === "inner") return inner;           // the switcher's bubble (swPop): its own shell
  return ` <button class="infobtn sm subinfo" type="button" data-subinfo aria-label="About dialogue search" aria-expanded="false">${badge ? INFO_FILL : INFO_SVG}</button>
      <span class="note subpop bubble" role="dialog" aria-label="${badge === "both" ? "Dialogue and frames unavailable" : "Dialogue search unavailable"}"${badge ? ' data-prefer="up"' : ""} hidden>${inner}</span>`;
}
// The same for missing frames: why, and Report missing frames (one open
// request per item per person, on /admin's Reports card).
function frInfoHtml() {
  const asked = !!st.d.frames_requested, srv = (Me.user && Me.user.server) || "The server";
  return `<span class="why"><b>No frames</b><span class="cause">No preview thumbnails for this file.${
      Me.admin ? ` ${esc(srv)} makes them when its preview thumbnails setting is on.` : ""}</span></span>
        <span class="acts"><button class="btn sm" type="button" data-frreq${asked ? " disabled" : ""}>${asked ? "Reported" : "Report missing frames"}</button></span>
        <span class="note err subpop-err" role="alert"></span>`;
}
async function subAction(btn) {
  const pop = btn.closest(".subpop"), err = pop.querySelector(".subpop-err");
  const comm = btn.hasAttribute("data-notcomm"), frames = btn.hasAttribute("data-frreq");
  if (btn.hasAttribute("data-bothreq")) return bothAction(btn, err);
  const ct = comm ? textTracks().find(t => { const a = trackInfo(t) || {};
    return a.role === "commentary" && !/marked on \/admin/.test(a.note || "") && langNorm(textLang(t)) === wantLang(); }) : null;
  if (comm && !ct) { err.textContent = "Marked as commentary on the admin page."; return; }
  btn.disabled = true;
  try {
    await api("/api/index/report", {method: "POST", body: JSON.stringify({
      rating_key: String(st.d.rating_key), reason: comm ? "not_commentary" : frames ? "missing_frames" : "missing_subs",
      stream_id: ct ? String(ct.id) : null, language: frames ? null : wantLang() || null, at_ms: null})});
    if (comm) btn.textContent = "Reported";
    else if (frames) { st.d.frames_requested = true; btn.textContent = "Reported"; }
    else { st.d.subs_requested = true; document.querySelectorAll("[data-subreq]").forEach(b => { b.disabled = true; b.textContent = "Reported"; }); }
    err.textContent = "";
  } catch (e) {
    btn.disabled = false;
    err.textContent = e.message;
  }
}

// Report missing (no dialogue and no frames): the two reports, each only
// if it isn't open already; two rows on /admin's Reports card.
async function bothAction(btn, err) {
  btn.disabled = true;
  const rk = String(st.d.rating_key), d = st.d;
  try {
    if (!d.subs_requested) {
      await api("/api/index/report", {method: "POST", body: JSON.stringify({
        rating_key: rk, reason: "missing_subs", stream_id: null, language: wantLang() || null, at_ms: null})});
      d.subs_requested = true;
    }
    if (!d.frames_requested) {
      await api("/api/index/report", {method: "POST", body: JSON.stringify({
        rating_key: rk, reason: "missing_frames", stream_id: null, language: null, at_ms: null})});
      d.frames_requested = true;
    }
    btn.textContent = "Reported";
    err.textContent = "";
  } catch (e) {
    btn.disabled = false;              // a retry files only what's still missing
    err.textContent = e.message;
  }
}

// A track became (or stopped being) the dialogue track: everything that
// depends on whether Dialogue is available follows.
function dAvailChanged() {
  const dt = dlgTrack();
  if (dt) loadLines(dt.id);
  // No dialogue after all (an empty read, a reclassified track): Find
  // shows the frames instead of an empty lines card.
  if (!dt && st.fview !== "frames" && st.d.part_id != null && !st.thumbsOff) st.fview = "frames";
  const b = el.modeseg.querySelector('[data-mode="dialogue"]');
  if (findOk()) b.removeAttribute("aria-disabled"); else b.setAttribute("aria-disabled", "true");
  unavailSync(true);
  st.dgeo = null; st.dspan = null; st.vis = null;
  dNotes();
  renderAdvSum();
  renderLines();
  updateTiles();
  DSheet.refresh();
  framesSync();
  if (dlgMode() && st.fview === "frames" && el.dfscroll && (!st.fbuilt || el.dfscroll.hidden)) fSet("frames");
  if (dlgMode()) { dRender(); dScrub(); }
  layoutCheck();
}
const linesOf = tr => (tr && st.linesBy[String(tr.id)]) || null;

// The dialogue track's lines, talk blocks (overlaps merged) and each
// line's block, worked out once per track.
function dlgData() {
  const L = linesOf(dlgTrack());
  if (!L || L.state !== "ok") return null;
  if (st.dblk && st.dblk.src === L.all) return st.dblk;
  // Lines that really overlap (two people at once) form one block; lines
  // that only touch, or overlap by under CUT_TOL (fast dialogue, sloppy
  // timing), stay separate, with a clean cut at their boundary. Merging
  // touching lines would make a whole rapid exchange one block, so Start
  // here and End here would jump to its far ends.
  const lines = L.all, blocks = [], lb = [];
  for (const l of lines) {
    const b = blocks[blocks.length - 1];
    if (b && l.s < b[1] - CUT_TOL) b[1] = Math.max(b[1], l.e); else blocks.push([l.s, l.e]);
    lb.push(blocks.length - 1);
  }
  return (st.dblk = {src: L.all, lines, blocks, lb});
}
// Start just before block bi / End just after it, always on a tenth: the
// padding, capped at half the silence; with no silence (lines touching),
// the boundary itself, rounded to the tenth (at most CUT_TOL into a line).
// The padding never crosses a shot cut (Start here on a line would pad back
// into the shot before, where a drag snaps to the cut): a cut between the
// padded edge and the line takes the edge, as a snap would put it (Start
// after the cut's last frame, End before its first). Only cuts already
// scanned; padLater asks for the rest.
// asEnd / asStart: Trim it out uses the cut before a block as an End and
// the cut after one as a Start; a cut there goes where that edge snaps.
// A cut up to CUT_TOL inside the line counts too (subtitles often appear
// a frame or two before the picture changes).
function cutBefore(D, bi, asEnd = false, pad = padS()) {
  const x = D.blocks[bi][0], t = cutStartAt(x, bi > 0 ? D.blocks[bi - 1][1] : 0, pad), S = snapS(), fr = S.fr || 24;
  let c = null;
  for (const p of S.cuts) if (p[1] > t + 1e-6 && p[1] <= x + CUT_TOL && (!c || p[1] > c[1])) c = p;
  return c == null ? t : Math.min(x + CUT_TOL, Math.max(t, asEnd ? c[0] - .5 / fr : c[1] - .3 / fr));
}
function cutAfter(D, bi, asStart = false, pad = padS()) {
  const x = D.blocks[bi][1], t = cutEndAt(x, bi < D.blocks.length - 1 ? D.blocks[bi + 1][0] : st.dur, st.dur, pad), S = snapS(), fr = S.fr || 24;
  let c = null;
  for (const p of S.cuts) if (p[0] >= x - CUT_TOL && p[0] < t - 1e-6 && (!c || p[0] < c[0])) c = p;
  return c == null ? t : Math.max(x - CUT_TOL, Math.min(t, asStart ? c[1] - .3 / fr : c[0] - .5 / fr));
}
// After an edge is set from a line (Start here / End here, Include line,
// a first pick, a search result's Clip): where the cuts round that line
// aren't scanned yet, ask (cutsAround), and when they arrive, if nothing
// moved meanwhile, pull the edge in to a cut in its padding. Only ever
// inward, so a length limit can't be crossed.
function padLater(D) {
  // Find only: in Refine the settle's own scan (snapFetch) brings the cuts,
  // and a second ask would cancel it (one scan per account at a time).
  if (!D || st.unset || !dlgMode()) return;
  const mine = st, after = [st.start, st.end], eq = (a, b) => Math.abs(a - b) < 1e-6;
  let bs = D.blocks.findIndex((b, i) => eq(cutBefore(D, i), st.start)), sAs = false;
  let be = D.blocks.findIndex((b, i) => eq(cutAfter(D, i), st.end)), eAs = false;
  if (bs < 0) { bs = D.blocks.findIndex((b, i) => eq(cutAfter(D, i, true), st.start)); sAs = bs >= 0; }   // Trim it out's Start
  if (be < 0) { be = D.blocks.findIndex((b, i) => eq(cutBefore(D, i, true), st.end)); eAs = be >= 0; }    // and End
  const xs = [bs >= 0 ? D.blocks[bs][sAs ? 1 : 0] : null, be >= 0 ? D.blocks[be][eAs ? 0 : 1] : null];
  const need = x => x != null && !spansCover(Math.max(0, x - 1), Math.min(st.dur, x + 1));
  if (!need(xs[0]) && !need(xs[1])) return;
  const still = () => st === mine && !st.unset && !st.drag && !st.fdrag && !st.ddrag && dlgData() === D &&
                      eq(st.start, after[0]) && eq(st.end, after[1]);     // nothing moved meanwhile
  (async () => {
    // One at a time: the server keeps only an account's newest scan going.
    for (const x of xs) { if (!still()) return; if (need(x)) await cutsAround(x); }
    if (!still()) return;
    const s = bs >= 0 ? Math.max(st.start, sAs ? cutAfter(D, bs, true) : cutBefore(D, bs)) : st.start;
    const e = be >= 0 ? Math.min(st.end, eAs ? cutBefore(D, be, true) : cutAfter(D, be)) : st.end;
    if (e - s < .1 || (eq(s, st.start) && eq(e, st.end))) return;
    // An End (Start) filled in automatically stays automatic at its new place.
    if (st.auto && eq(st.auto.t, st.auto.edge === "end" ? st.end : st.start)) st.auto.t = st.auto.edge === "end" ? e : s;
    setRange(s, e);
  })();
}
// Switching Video <-> GIF (a clip opened from search comes padded, and
// keeping that in a GIF leaves ~0.5 s of frames after the caption). To GIF:
// an edge still where a line pick's padding put it (Start here / End here,
// a search result, Include line) moves to the line's own edge. Not Trim it
// out's edges: those face the next line, and without padding they'd move
// toward it, adding frames. Back to Video: the edges this switch moved get
// their padding back, only if nothing has moved since (an unpadded line
// edge is a tenth people pick by hand too, so the position alone can't say
// it was a pick). Before the lines are in there is nothing to compare with;
// a search result's own snap (snapAt) then cuts by the format it finds.
// Never past the length limit.
function padSwap(toGif) {
  const D = dlgData(), eq = (a, b) => Math.abs(a - b) < 1e-6, w = st.padSwapped;
  st.padSwapped = null;
  if (!D || st.unset) return false;
  let s = st.start, e = st.end;
  if (toGif) {
    const bs = D.blocks.findIndex((b, i) => eq(cutBefore(D, i, false, DLG_PAD), st.start));
    const be = D.blocks.findIndex((b, i) => eq(cutAfter(D, i, false, DLG_PAD), st.end));
    if (bs >= 0) s = cutBefore(D, bs, false, 0);
    if (be >= 0) e = cutAfter(D, be, false, 0);
  } else {
    if (!w || !eq(w.after[0], st.start) || !eq(w.after[1], st.end)) return false;   // moved since
    [s, e] = w.before;
  }
  if (e - s < .1 || (eq(s, st.start) && eq(e, st.end))) return false;
  if (!toGif && lims().max && e - s > lims().max + .05) return false;
  if (toGif) st.padSwapped = {before: [st.start, st.end], after: [s, e]};
  if (st.auto && eq(st.auto.t, st.auto.edge === "end" ? st.end : st.start)) st.auto.t = st.auto.edge === "end" ? e : s;
  st.confirm = null;
  setRange(s, e);
  rezoom();
  return true;
}
// A cut within CUT_TOL of a line's start or end doesn't count as cutting it.
const isClean = (D, t) => !D.lines.some(l => l.s < t - CUT_TOL && l.e > t + CUT_TOL);
// Clean cuts an edge may take, keeping at least one line in the clip.
function edgeCuts(D, isEnd) {
  const out = [];
  D.blocks.forEach((b, i) => {
    if (isEnd ? b[1] > st.start + .05 : b[0] < st.end - .05) {
      const c = isEnd ? cutAfter(D, i) : cutBefore(D, i);
      if (isEnd ? c > st.start : c < st.end) out.push(c);
    }
  });
  return out;
}
const allMatches = (D, q) => {
  const own = D.lines.flatMap((l, i) => findIn(l.t, q).map((r, k) => ({i, k})));
  const alt = otherHits(D, q);
  if (!alt.size) return own;
  return [...own, ...[...alt.keys()].map(i => ({i, k: -1, other: true}))].sort((a, b) => a.i - b.i || a.k - b.k);
};
// Find searches every version. The other versions: each other voices track
// with a text of its own (as the lines would be if it were picked), one per
// text.
function otherVersions() {
  const cur = dlgTrack(), aud = audioTrack(), vm = voicesMap(), tags = audioTags(), tt = textTracks();
  if (!cur || !aud) return [];
  const out = [], seen = new Set([String(cur.id)]);
  for (const a of st.d.audio.tracks || []) {
    if (a.index === aud.index || (a.kind && a.kind !== "voices")) continue;
    const fits = tt.filter(t => { const i = trackInfo(t); return i && i.role === "full" && !emptyTrack(t) && langOk(t) && matchesAudio(t, vm, a); });
    if (!fits.length) continue;
    // The track Hear would land on (dlgTrack's own order).
    const burn = subsOn() ? curTrack() : null;
    const t = fits.find(x => String(x.id) === String(st.d.subtitles.dialogue)) || (burn && fits.includes(burn) ? burn : plainFirst(fits)[0]);
    if (seen.has(String(t.id))) continue;
    seen.add(String(t.id));
    out.push({t, aud: a.index, tag: tags.get(a.index) || ""});
  }
  return out;
}
// {line index: [{tag, aud, t, r}]}: other versions' lines with the query,
// at the shown line they share most of their time with (and only where the
// shown line doesn't say it: the moment is already found).
// Their lines load as a search starts.
// Kept until the query, the shown lines or another version's lines change
// (it runs on every redraw and keystroke).
function otherHits(D, q) {
  const out = new Map();
  if (!q) return out;
  const vs = otherVersions(), Ls = vs.map(v => { loadLines(v.t.id); return linesOf(v.t); });
  const c = st.ohc;
  if (c && c.D === D && c.q === q && c.Ls.length === Ls.length && c.Ls.every((x, k) => x === Ls[k])) return c.res;
  // The first shown line that could share time with t (lines are in start order).
  const from = t => { let lo = 0, hi = D.lines.length; while (lo < hi) { const m = (lo + hi) >> 1; if (D.lines[m].s < t - 30) lo = m + 1; else hi = m; } return lo; };
  vs.forEach((v, n) => {
    const L = Ls[n];
    if (!L || L.state !== "ok") return;
    for (const ol of L.all) {
      const r = findIn(ol.t, q);
      if (!r.length) continue;
      let best = -1, bs = 0.3;
      for (let i = from(ol.s); i < D.lines.length; i++) {
        const l = D.lines[i];
        if (l.s > ol.e) break;
        const sh = (Math.min(l.e, ol.e) - Math.max(l.s, ol.s)) / Math.max(.05, Math.min(l.e - l.s, ol.e - ol.s));
        if (sh >= bs) { bs = sh; best = i; }
      }
      if (best < 0 || findIn(D.lines[best].t, q).length) continue;
      const g = out.get(best) || [];
      const had = g.find(x => x.aud === v.aud);
      if (had) { had.t += ` ${ol.t}`; had.r = findIn(had.t, q); }
      else g.push({tag: v.tag, aud: v.aud, t: ol.t, r});
      out.set(best, g);
    }
  });
  st.ohc = {D, q, Ls, res: out};
  return out;
}
const altHtml = g => (g || []).map(x => `<span class="dalt"><span class="dver">${esc(x.tag)}</span><span class="dalt-t">${
  markMatches(x.t.replace(/\n/g, " "), x.r)}</span></span>`).join("");

// ----- markup -----

function segHtml() {
  const off = !findOk();
  return `<div class="modeseg" id="modeseg" role="radiogroup" aria-label="Editing mode"><span class="seg-ind" aria-hidden="true"></span>
      <button type="button" role="radio" data-mode="dialogue" aria-checked="${dlgMode()}"${off ? ' aria-disabled="true"' : ""}>Find</button>
      <button type="button" role="radio" data-mode="timeline" aria-checked="${!dlgMode()}">Refine</button>
    </div>`;
}

function dpanelHtml() {
  // No header row: small round buttons float over the top corners of the
  // list: the voices pill (two or more audio tracks) at the left; 🔍 (opens
  // the search sheet) and the lines' ⓘ at the right. After a pick the
  // search field spans the row instead, holding the query, its count and
  // ▴ ▾ (a field there all the time covers too much of a small card). The
  // view switcher floats at the bottom left, with its word.
  return `<div class="dpanel" id="dpanel" hidden><div class="dinner">
      <p class="dnone" id="dnone" hidden></p>
      <div class="dbody" id="dbody">
      <div class="dfloat" id="dfloat">
        <button class="dvoices" id="dvoices" type="button" hidden></button>
        <div class="dstep" id="dstep" role="group" aria-label="Time between frames" hidden></div>
        <div class="dsearch dbubble" id="dsearchRow" hidden>
          <svg class="dq-ic" viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6.5" fill="none" stroke="currentColor" stroke-width="2.4"/><path d="M15.5 15.5L21 21" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/></svg>
          <input id="dq" class="search" type="search" readonly autocomplete="off" spellcheck="false"
            placeholder="Search dialogue or a time" aria-label="Search dialogue or a time (opens the search)">
          <button class="search-x" id="dqx" type="button" aria-label="Close search" hidden>${XSVG}</button>
          <span class="dcount" id="dcount" aria-live="polite"></span>
          <button class="dnav" id="dprev" type="button" aria-label="Previous match">${CHEV(true)}</button>
          <button class="dnav" id="dnext" type="button" aria-label="Next match">${CHEV(false)}</button>
        </div>
        <button class="dicon dsearch-btn" id="dsearchBtn" type="button" aria-label="Search dialogue or a time" hidden><svg viewBox="0 0 24 24" width="19" height="19" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6.5" fill="none" stroke="currentColor" stroke-width="2.4"/><path d="M15.5 15.5L21 21" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/></svg></button>
        <button class="dicon dinfo-btn" id="dinfoBtn" type="button" aria-label="About this subtitle track, report wrong dialogue" aria-expanded="false"
                aria-controls="dinfoPop" hidden><svg viewBox="0 0 24 24" width="19" height="19" aria-hidden="true">
          <circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" stroke-width="2"/>
          <path d="M12 11v6M12 7.5v.5" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/></svg></button>
      </div>
      <div class="dimgst" id="dimgSt" role="status" hidden></div>
      <div class="dswitch" id="dswitch">
        <button class="dsw" id="dframesBtn" type="button" aria-label="Frames"><span class="dsw-ic" id="dswIc">${SW_FRAMES()}</span><span class="dsw-word" id="dswWord">Frames</span><span class="dsw-badge" aria-hidden="true">${INFO_FILL}</span></button>
        <span class="note subpop bubble swpop" id="swPop" role="dialog" aria-label="View unavailable" data-prefer="up" data-host=".dpanel" hidden></span>
      </div>
      <button class="dplay" id="dplayBtn" type="button" hidden><svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path d="M7 4.8v14.4c0 .8.9 1.3 1.6.8l11-7.2c.6-.4.6-1.2 0-1.6l-11-7.2C7.9 3.5 7 4 7 4.8z" fill="currentColor"/></svg>Play clip</button>
      <div class="dfloat dfloatl"><button class="dicon dfull-btn" id="dfullBtn" type="button" aria-label="Full screen" aria-pressed="false">${FULL_SVG(false)}</button></div>
      <div class="note dinfo-pop bubble scroll" id="dinfoPop" role="dialog" aria-label="Dialogue track" data-lock-side data-host=".dpanel" hidden><div id="dinfoMain"><div id="dinfoTop"></div><div id="dinfoRep"></div></div><div id="dinfoSub" hidden></div></div>
      <div class="dscroll" id="dscroll">
        <div class="dstate" id="dstate" hidden></div>
        <div class="dwrap" id="dwrap">
          <ol class="lines" id="dlist"></ol>
          <svg class="dbox" id="dbox" aria-hidden="true"></svg>
          <i class="dnow" aria-hidden="true" hidden></i>
          <div class="rtab" id="tabS" data-which="start" tabindex="0" role="slider" aria-label="Start">Start</div>
          <div class="rtab" id="tabE" data-which="end" tabindex="0" role="slider" aria-label="End">End</div>
        </div>
        <p class="note foot dfoot">Times and wording come from the subtitle track and may not match the audio.</p>
      </div>
      <div class="dfscroll" id="dfscroll" hidden><div class="dfsel dfghost" id="dfghost" aria-hidden="true"></div><div class="dfsel" id="dfsel" aria-hidden="true"></div><ol class="dframes" id="dframes"></ol>
        <div class="rtab" id="ftabS" data-which="start" tabindex="0" role="slider" aria-label="Start" hidden>Start</div>
        <div class="rtab" id="ftabE" data-which="end" tabindex="0" role="slider" aria-label="End" hidden>End</div></div>
      <button class="djump up" id="djumpUp" type="button" hidden></button>
      <button class="djump down" id="djumpDown" type="button" hidden></button>
      </div>
    </div></div>`;
}

// ----- dialogue search sheet -----
// Find's search field opens a sheet over the whole Clip screen (over the Dialogue column on
// a wide screen): field at the top, every matching line below with the
// line before and after, sized to the space above the keyboard. Nothing
// behind it moves, so the keyboard can't make the page jump (a field in the
// page would slide it and re-fit it on every step of the keyboard's
// animation). A time typed as 49:03 offers "Go to 49:03". Picking a row
// closes it: the list centres on the line (placing a selection there if
// there's none yet), and the bubble keeps the query with ▴ ▾.
const DSheet = (() => {
  let box = null, inp = null, list = null, status = null, pushed = false, skipPop = false, mine = null, unfollow = null, unlock = null;
  // A time: with colons (49:03, 1:02:03), or bare digits filled from the
  // right in pairs (107 -> 1:07, 11541 -> 1:15:41). Bare digits need at
  // least three (minutes and seconds), so typing a lone 3 doesn't offer
  // 0:03. A tenth is accepted and dropped.
  const RX_TIME = /^(\d{1,2}(:\d{1,2}){1,2}|\d{3,6})(\.\d)?$/;
  const MAX = 200;

  function open() {
    if (box && !box.isConnected) drop();   // its screen was redrawn under it (Reset)
    if (box || !st || !st.d || !dlgTrack()) return;
    mine = st;
    box = document.createElement("div");
    box.className = "dsheet" + (st.both ? " inpanel" : "");
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-label", "Search dialogue");
    box.innerHTML = `<div class="dsheet-top">
          <button class="dsheet-back" type="button" aria-label="Close search">${CHEV_L}</button>
          <div class="searchbox"><input class="search" type="search" placeholder="Search dialogue or a time" autocomplete="off"
            enterkeyhint="search" spellcheck="false" aria-label="Search dialogue">
          <button class="search-x" type="button" aria-label="Clear search" hidden>${XSVG}</button></div></div>
        <p class="dsheet-status" role="status"></p>
        <ol class="dres dsheet-res"></ol>`;
    inp = box.querySelector("input");
    list = box.querySelector("ol");
    status = box.querySelector(".dsheet-status");
    const x = box.querySelector(".search-x");
    inp.value = st.dq || "";
    inp.addEventListener("input", () => { x.hidden = !inp.value; render(); });
    inp.addEventListener("keydown", e => {
      if (e.key === "Escape") { e.preventDefault(); close(); }
      // Enter takes the first row; for bare digits ("112", "1250") a line
      // that says them beats the Go to row above it.
      else if (e.key === "Enter") { e.preventDefault(); const bare = /^\d+(\.\d)?$/.test(inp.value.trim());
        const f = (bare && list.querySelector("li[data-i]")) || list.querySelector("li[data-i], li[data-t]"); if (f) pick(f); }
    });
    x.addEventListener("pointerdown", e => e.preventDefault());
    x.addEventListener("click", () => { inp.value = ""; x.hidden = true; render(); });
    x.hidden = !inp.value;
    box.querySelector(".dsheet-back").addEventListener("click", () => close());
    // A row tapped with the keyboard up: no blur first (the list would
    // move under the finger as the keyboard closed).
    list.addEventListener("pointerdown", e => { if (e.target.closest("li[data-i], li[data-t], li[data-frames]")) e.preventDefault(); });
    list.addEventListener("click", e => {
      if (e.target.closest("li[data-frames]")) { close(); if (!dlgMode()) setMode("dialogue"); fSet("frames"); return; }
      const li = e.target.closest("li[data-i], li[data-t]"); if (li) pick(li);
    });
    if (st.both) el.dpanel.appendChild(box);
    else {
      document.body.appendChild(box);
      document.documentElement.classList.add("sheet-open");
      fit();
      if (window.visualViewport) { visualViewport.addEventListener("resize", fit); visualViewport.addEventListener("scroll", fit); }
      unfollow = followKeyboard(box, fit);
      unlock = PageLock.hold();           // iPhone: the page stays still under it (ui.js)
    }
    // Android Back closes the sheet, not the screen.
    try { Nav.pushSame({dsheet: 1}); pushed = true; } catch { pushed = false; }
    render();
    if (!Motion.reduced()) box.animate([{opacity: 0, transform: "translateY(12px)"}, {opacity: 1, transform: "none"}],
                                       {duration: Motion.ms("base"), easing: Motion.EASE});
    inp.focus({preventScroll: true});
    const n = inp.value.length;
    try { inp.setSelectionRange(n, n); } catch {}
  }

  // Phone: the sheet is the visible area (above the keyboard), wherever the page is.
  function fit() {
    if (!box || box.classList.contains("inpanel")) return;
    const vv = window.visualViewport;
    box.style.top = `${vv ? vv.offsetTop : 0}px`;
    box.style.height = `${vv ? vv.height : innerHeight}px`;
  }

  function close(fromPop = false) {
    if (!box) return;
    if (unfollow) { unfollow(); unfollow = null; }
    if (unlock) { unlock(); unlock = null; }
    box.remove();
    box = inp = list = status = null;
    document.documentElement.classList.remove("sheet-open");
    if (window.visualViewport) { visualViewport.removeEventListener("resize", fit); visualViewport.removeEventListener("scroll", fit); }
    if (pushed && !fromPop) { pushed = false; skipPop = true; history.back(); }
    pushed = false;
  }

  // The screen changed under it (another route): gone, without touching history.
  function drop() { if (box) { pushed = false; close(true); } }
  // The screen is drawn again in place (Reset): closed, with its Back step
  // taken off when that's the entry the page is on.
  function shut() { if (box) close(!(history.state || {}).dsheet); }

  window.addEventListener("popstate", () => {
    if (skipPop) { skipPop = false; return; }
    if (box) close(true);
  });
  window.addEventListener("hashchange", drop);   // pushState and Back to it never fire this

  function render() {
    if (!box) return;
    if (st !== mine || !st || !st.d) { drop(); return; }
    const q = inp.value.trim(), D = dlgData();
    let h = "";
    // A time: one row above any text results.
    if (RX_TIME.test(q)) {
      const t = textToSecs(q);
      if (t != null && t < st.dur) h += `<li class="go" data-t="${Math.floor(t)}"><time>${shortTime(Math.floor(t))}</time><span>Go to ${shortTime(Math.floor(t))}</span></li>`;
    }
    if (!D) {
      paintReading(status, linesOf(dlgTrack()), q ? " · results when done" : "");
      status.hidden = false;
      list.innerHTML = h;
      return;
    }
    const alt = otherHits(D, q);
    const hits = q ? D.lines.map((l, i) => ({l, i, r: findIn(l.t, q), alt: alt.get(i)})).filter(x => x.r.length || x.alt) : [];
    // The time sits beside the matching line, the grey lines around it.
    const ctx = l => l ? `<i></i><span class="ctx">${esc(l.t.replace(/\n/g, " "))}</span>` : "";
    h += hits.slice(0, MAX).map(x => `<li class="hit" data-i="${x.i}">${ctx(D.lines[x.i - 1])}<time>${shortTime(Math.floor(x.l.s))}</time>
          <span>${markMatches(x.l.t, x.r)}${altHtml(x.alt)}</span>${ctx(D.lines[x.i + 1])}</li>`).join("")
      + (hits.length > MAX ? `<li class="more">${hits.length - MAX} more</li>` : "");
    // No line says it: frames, where Find can still look (the frames view is
    // easy to miss, so it's offered where the dialogue falls short). Not
    // from the frames view: they're behind it.
    if (q && !hits.length && framesOk() && !fv())
      h += `<li class="go fr" data-frames><span>View frames ${SW_FRAMES(15)}</span></li>`;
    list.innerHTML = h;
    status.className = "dsheet-status";
    status.hidden = !q;
    status.textContent = !q ? "" : hits.length ? `${hits.length} line${hits.length === 1 ? "" : "s"}` : `No lines with “${q}”`;
  }

  function pick(li) {
    const q = inp.value.trim(), D = dlgData();
    if (li.dataset.t != null) {
      const t = +li.dataset.t;
      close();
      if (st.unset) placeAt(t);
      else if (fv()) fScrollTo(t);
      else if (dlgMode()) dCenter(yAt(t, dGeo()), 0, !Motion.reduced());
      goMark(t);                      // the blue Go to marker at that time
      return;
    }
    goClear();                        // another search: the Go to marker goes
    if (!D) return;
    if (st.fview === "frames") fSet("lines");          // a dialogue result lands in the lines
    const i = +li.dataset.i, bi = D.lb[i];
    st.dq = q;
    el.dq.value = q;
    st.dcur = Math.max(0, allMatches(D, q).findIndex(m => m.i === i));
    st.dsOpen = true;
    st.dtapped = null;
    dSearchRow();
    close();
    if (st.unset) { settle(cutBefore(D, bi), cutAfter(D, bi), "both"); padLater(D); }
    else dRender();
    requestAnimationFrame(() => { if (st && st.d) dGoCur(false); });
  }

  return {open, close, drop, shut, refresh: render, isOpen: () => !!box};
})();

// ----- Frames -----
// Seconds between the frames shown (the switch at the grid's top left,
// frames.js → fStep). Every title opens at FR_OPEN.
const FR_OPEN = 10, FR_LOADS = 6;
let FR_STEP = FR_OPEN;
const setFrStep = s => { FR_STEP = s; };
// 0, 10, 20 … up to the last whole second before the end.
const frameTimes = dur => { const out = []; for (let t = 0; t <= Math.max(0, Math.ceil(dur) - 1); t += FR_STEP) out.push(t); return out; };

// Find's view switcher: one button at the card's bottom left showing the
// view a tap switches to (Frames over the lines, Dialogue over the frames),
// with its word. A view that isn't there (no dialogue track; no preview
// thumbnails, found out when the first few fail): the button is greyed with
// an ⓘ badge and a tap opens a bubble saying why, with the report button,
// so nothing around it moves. Find itself needs dialogue or thumbnails.
const framesOk = () => st.d.part_id != null && !st.thumbsOff;
const findOk = () => !!dlgTrack() || framesOk();
const swTo = () => (st.fview === "frames" ? "lines" : "frames");      // where a tap goes
const swOk = () => (swTo() === "lines" ? !!dlgTrack() : framesOk());
function framesSync() {
  if (!el.dframesBtn) return;
  const wide = !!st.both || WIDE.matches;   // Find fills its column there
  if (el.dfullBtn) el.dfullBtn.hidden = wide;
  if (FindFull.isOn() && (!dlgMode() || wide)) FindFull.exit();
  const fb = el.modeseg && el.modeseg.querySelector('[data-mode="dialogue"]');
  if (fb) { if (findOk()) fb.removeAttribute("aria-disabled"); else fb.setAttribute("aria-disabled", "true"); }
  // Nothing for Find to show: Refine.
  if (!findOk() && st.mode === "dialogue" && !st.both) {
    const mine = st;
    setTimeout(() => { if (st === mine && st.mode === "dialogue" && !findOk()) setMode("timeline", false); }, 0);
  }
  const b = el.dframesBtn, to = swTo(), ok = swOk(), name = to === "lines" ? "Dialogue" : "Frames";
  if (b.dataset.to !== to) { el.dswIc.innerHTML = to === "lines" ? SW_LINES() : SW_FRAMES(); el.dswWord.textContent = name; b.dataset.to = to; }
  b.setAttribute("aria-disabled", String(!ok));
  b.setAttribute("aria-label", ok ? name : `${name} unavailable`);
  b.title = name;
  el.dswitch.hidden = !findOk();
  dSearchRow();
  unavailSync();
  if (!el.swPop.hidden && (ok || el.swPop.dataset.to !== to)) swPop(false);
}
function swPop(open) {
  const p = el.swPop, b = el.dframesBtn;
  if (!p) return;
  if (open) {
    const to = swTo();
    p.dataset.to = to;
    p.innerHTML = to === "lines" ? subInfoHtml("inner") : frInfoHtml();
    p.setAttribute("aria-label", to === "lines" ? "Dialogue unavailable" : "Frames unavailable");
  }
  p.hidden = !open;
  if (open) b.setAttribute("aria-expanded", "true"); else b.removeAttribute("aria-expanded");
}
// ----- Read on open -----
// An image-only file (PGS / VobSub, nothing to read as text) opened here
// goes to the front of the server's reading queue (with Image subtitles
// on), even with the background index off. Meanwhile Find works on frames,
// with the status strip at the top of the card (the switcher greyed); when
// the lines arrive, three pulses on the switcher and "✓ Dialogue ready" fading
// in at the strip's right end, in the bar's place (no progress on the
// switcher itself: the strip is the one place to look).
// Never a jump out of frames. Leaving the screen keeps the file's place in
// the queue.
const IMG_POLL = 2000;
// readBusy: anything queued or being read (the strip, the polling);
// imgBusy: an image-only file's, the one with no lines meanwhile. sideRead:
// a downloaded subtitle file's lines while the file's own track is read:
// the lines work, the strip says they may be out of sync.
const readBusy = () => !!st.imgRead && (st.imgRead.state === "queued" || st.imgRead.state === "reading");
const sideRead = () => !!st.imgRead && !!st.imgRead.sidecar;
const imgBusy = () => readBusy() && !sideRead();
function imgReadInit() {
  el.dimgSt = document.getElementById("dimgSt");
  const r = st.d.subtitles && st.d.subtitles.image_read;
  st.imgRead = r ? {state: r, sidecar: !!st.d.subtitles.image_read_sidecar} : null;
  imgSync();
  if (readBusy()) imgPoll();
}
function imgPoll() {
  const mine = st, side = sideRead();
  api(`/api/image-read?${new URLSearchParams({lang: Settings.get("dlgLang") || "eng", ...(side ? {side: 1} : {}), ...itemParams(st.item)})}`)
    .then(r => {
      if (st !== mine) return;
      st.imgFails = 0;
      if (r.state === "ready") {
        st.imgRead = {state: "ready", sidecar: side};
        applyAnalysis(r.analysis);
        dAvailChanged();
        imgSync();
        st.capKey = null;                  // a GIF's caption: the dialogue is here now
        loadCaption();
        renderCaps();
        const b = el.dframesBtn;
        if (b && !side) { b.classList.remove("pulse"); void b.offsetWidth; b.classList.add("pulse"); }
        setTimeout(() => { if (st === mine && st.imgRead && st.imgRead.state === "ready") { st.imgRead = null; imgSync(); } }, 6000);
        return;
      }
      // Nothing waits any more and no new lines came (a sidecar read gone): the strip goes.
      st.imgRead = side && r.state === "none" ? null : {...r, sidecar: side || !!r.sidecar};
      imgSync();
      if (readBusy()) setTimeout(() => { if (st === mine) imgPoll(); }, IMG_POLL);
    })
    .catch(() => {
      // A few failed asks in a row (signed out, the item gone): stop asking.
      if (st !== mine || (st.imgFails = (st.imgFails || 0) + 1) > 5) return;
      setTimeout(() => { if (st === mine) imgPoll(); }, IMG_POLL * 3);
    });
}
// "Dialogue queued · 2 ahead. Frames work meanwhile." / "Reading image subtitles · about 2 min"
function imgText() {
  const r = st.imgRead;
  if (!r) return "";
  if (r.sidecar) {
    // "Lines from a downloaded subtitle file. May be out of sync." / "Reading built-in subtitles · about 2 min"
    const own = r.state === "queued" ? `built-in subtitles queued${r.ahead ? ` · ${r.ahead} ahead` : ""}`
      : `reading built-in subtitles${r.eta == null ? "" : r.eta < 60 ? " · under a minute" : ` · about ${Math.round(r.eta / 60)} min`}`;
    return `Lines from a downloaded subtitle file. May be out of sync.\n${own[0].toUpperCase()}${own.slice(1)}`;
  }
  if (r.state === "queued") return `Dialogue queued${r.ahead ? ` · ${r.ahead} ahead` : ""}. Frames work meanwhile.`;
  if (r.state === "reading") {
    // Under a minute, 10 s steps ("under a minute" can hold for 63 s with a
    // slow bar and look stuck), then "a few seconds".
    const left = r.eta == null ? "" : r.eta < 15 ? " · a few seconds"
      : r.eta < 60 ? ` · about ${Math.min(50, Math.round(r.eta / 10) * 10)} s` : ` · about ${Math.round(r.eta / 60)} min`;
    return `Reading image subtitles${left}`;
  }
  return "";
}
// The strip is built once and updated in place: rebuilding it each poll
// would throw the bar away, so it would jump instead of gliding.
function imgSync() {
  const box = el.dimgSt, r = st.imgRead;
  if (!box) return;
  const side = sideRead();
  const show = !!r && (readBusy() || r.state === "ready") && (side || framesOk());
  box.hidden = !show;
  // An image-only read holds the top (no lines yet); a downloaded file's lines stay searchable under it.
  el.dpanel && el.dpanel.classList.toggle("imgst", show && !side);
  el.dpanel && el.dpanel.classList.toggle("imgside", show && side);
  box.classList.toggle("side", show && side);
  // A downloaded file's lines (.side): the strip is in the card's flow,
  // under the corner buttons and above the list, so it covers no line and
  // stays in view (app.css); an image-only read's lies over the card.
  dSearchRow();                      // the row steps aside while the status shows ("✓ Dialogue ready" included)
  el.dframesBtn && el.dframesBtn.classList.toggle("imgbusy", imgBusy());
  if (!show) { box.classList.remove("ok"); return; }
  if (!box.querySelector(".it")) {
    box.innerHTML = `<span class="it"></span><span class="ibar"><i></i></span><span class="iok">✓ Dialogue ready</span>`;
    box._at = 0;
  }
  const ready = r.state === "ready";
  box.classList.toggle("ok", ready);
  box.classList.toggle("wait", r.state === "queued");
  if (!ready) box.querySelector(".it").textContent = imgText();
  if (r.state === "reading" || ready) imgBar(box.querySelector(".ibar i"), ready ? 1 : r.progress || 0, ready);
}
// Each step eases over the time since the last one (the export bar's way),
// so the bar keeps moving through a late poll instead of stopping and
// jumping. Never backwards.
function imgBar(i, p, done) {
  const box = el.dimgSt, now = performance.now(), gap = done ? 0 : box._at ? now - box._at : 0;
  const w = Math.max(parseFloat(i.style.width) || 0, Math.round(p * 1000) / 10);
  box._at = now;
  // The last fill takes --m-move, the swap to the ✓ waits that long (app.css).
  const fill = done ? Motion.ms("move") : gap && Math.round(Math.min(4000, Math.max(300, gap)));
  i.style.transition = fill ? `width ${fill}ms linear` : "none";
  i.style.width = `${w}%`;
}

function bindFrames() {
  el.dframesBtn.addEventListener("click", () => {
    el.dframesBtn.classList.remove("pulse");     // tapped: the pulses have done their job
    if (!swOk()) { swPop(el.swPop.hidden); return; }
    swPop(false);
    fSet(swTo());
    Settings.set("findView", st.fview);       // the next open with nothing to start from uses it
  });
  // A tap elsewhere closes the bubble: the page's one listener for .subpop
  // (bindDialogue) does it, the switcher being the element before it.
  framesSync();
}

export {
  allMatches, altHtml, ARC, BAR, bindFrames, CUT_TOL, cutAfter, cutBefore, cutByEnd, cutByStart,
  dAvailChanged, dlgData, dlgMode, dlgOffers, dlgStrip, dlgTrack, dpanelHtml, DSheet, edgeCuts,
  emptyTrack, findOk, fmt1, fmtDur, fmtLen, fmtT, FR_LOADS, FR_OPEN, FR_STEP, framesSync, frameTimes, gapS,
  imgReadInit, inClip, INSET, isClean, langNorm, langOk, linesOf, ocrRead,
  otherHits, otherVersions, padLater, padSwap, r10, r3, setFrStep, endWithin, startWithin, RAD, segHtml, splitTracks, subAction, textLang,
  textTracks, trackInfo, unavailHtml, unavailSync, wantLang
};
