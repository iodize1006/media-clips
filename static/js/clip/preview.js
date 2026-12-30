// Media Clips: Clip screen: the preview pane (render, play, seek, the cover over seeks).

import {audioTrack, burnTracks, curTrack, estimate, langCode, subsOn} from "./tracks.js";   // load order
import {resPref} from "../account.js";
import {Expand} from "../expand.js";
import {Track} from "../usage.js";
import {api, itemParams, langName, Settings, shortTime} from "../util.js";
import {esc} from "../core.js";
import {AudioDelay, FrameLog, SoundFallback, TRIM_MS, TRIM_OK} from "../devpanel.js";
import {DOTS, limitsOf, Motion} from "../shared.js";
import {el, lastPaint, onScreen, st} from "./clip.js";
import {attribOpts, capOver, capOverNow, captionBody, fitLen, isGif, maxRes, OptSheet} from "./export.js";
import {
  frac, shownEdges, xCss
} from "./range.js";
import {barRest, endFrameT, paneShow, snapS, startFrameT, Step, timeAt, updateTiles} from "./refine.js";
import {dlgData, dlgMode, fmt1, r10, splitTracks, textLang} from "./find.js";
import {fFollow} from "./frames.js";
import {dNow, stillUrl, tileLines} from "./lines.js";

// ----- Preview: the clip played in the pane -----
// A tap on the pane plays the clip from the playhead (or from Start) and
// pauses it; ↺ / Check ending check the cut. The video is rendered on the
// first play (the selection ±2 s) and again only when an edge moves past
// that, or the burned-in subtitles or audio change.
const LISTEN_MAX = 300;      // as the server's AUDIO_MAX_SECONDS
const OVER_MSG = `Preview works up to ${shortTime(LISTEN_MAX)}. Shorten the clip, or use Export / Share.`;
const apOver = () => st.end - st.start > LISTEN_MAX + .05;
const curRange = () => `${st.start}-${st.end}`;
const apFresh = () => !!(st.ap && st.ap.audio && st.ap.range === curRange() && !st.ap.error);
// ap.audio is the player's element: the preview video (with its own sound)
// when it covers the clip, else an empty one that never plays, standing in
// while a tap waits for the render. ap.base is the source time at that
// element's 0.
const apT = () => (st.ap && st.ap.audio ? st.ap.base + st.ap.audio.currentTime : null);
// ----- Sound trimmed at End -----
// Over Bluetooth, an untrimmed preview runs 0.3-0.5 s into the next line
// past End, by an amount that changes from play to play: sound handed to
// the phone can't be called back, and neither a pause, a mute nor the
// volume stops it (and a lead measured for muting drifts over weeks). So
// nothing is timed: the player is given the sound only up to End. The
// server sends the render as two files, picture and sound
// (clipper.preview_parts), fed to the one video element through Media
// Source Extensions: the picture whole (edge frames and scrubs need the
// 2 s either side), the sound with its append window closed at End.
// One player, one clock. A new End re-feeds the sound from the bytes
// already here (no new render inside the pad). Measured on Bluetooth
// earbuds: six plays ended within 0.01 s of End; untrimmed, 0.40 and
// 0.47 s past it.
// Where it can't be done (iPhone has no MediaSource; a GIF has no sound;
// a part that fails) the one file plays and apTail mutes a lead instead.
const Trim = (() => {
  let url = null, loading = null;
  // Let go of the player's address and stop a download still running.
  const drop = () => { if (loading) { loading.abort(); loading = null; } if (url) { URL.revokeObjectURL(url); url = null; } };
  // The codec names the player asks for, read from a file's own header (up to its first piece).
  const codec = u8 => {
    const at = (name, to) => { for (let i = 0; i < to; i++) if (u8[i] === name.charCodeAt(0) && u8[i + 1] === name.charCodeAt(1) && u8[i + 2] === name.charCodeAt(2) && u8[i + 3] === name.charCodeAt(3)) return i; return -1; };
    const all = Math.min(u8.length, 200000) - 12, piece = at("moof", all), n = piece < 0 ? all : piece;
    const hex = b => b.toString(16).padStart(2, "0"), two = b => String(b).padStart(2, "0");
    let i = at("avcC", n);
    if (i >= 0) return `video/mp4; codecs="avc1.${hex(u8[i + 5])}${hex(u8[i + 6])}${hex(u8[i + 7])}"`;
    if ((i = at("vpcC", n)) >= 0) return `video/mp4; codecs="vp09.${two(u8[i + 8])}.${two(u8[i + 9])}.${two(u8[i + 10] >> 4)}"`;
    if (at("mp4a", n) >= 0) return 'audio/mp4; codecs="mp4a.40.2"';
    if (at("Opus", n) >= 0) return 'audio/mp4; codecs="opus"';
    return null;
  };
  const done = sb => new Promise((ok, fail) => {
    const off = () => { sb.removeEventListener("updateend", yes); sb.removeEventListener("error", no); };
    const yes = () => { off(); ok(); }, no = () => { off(); fail(new Error("the player refused a part")); };
    sb.addEventListener("updateend", yes); sb.addEventListener("error", no);
  });
  // Everything is in: the source is ended, so the picture runs (and seeks)
  // past the sound's end without waiting for more sound. Called when the
  // picture's last piece lands and after each feed; whichever is later does it.
  const finish = t => { if (t.picDone && t.ms.readyState === "open" && !t.ab.updating && !t.vb.updating) t.ms.endOfStream(); };
  // The picture's changes, one at a time.
  const vq = (t, fn) => (t.vqP = (t.vqP || Promise.resolve()).catch(() => {}).then(fn));
  const last = b => (b.length ? b.end(b.length - 1) : 0);
  // The picture past t.picEnd taken out of the player (see cut). Only once it has all arrived.
  const cutNow = t => vq(t, async () => {
    const {vb} = t, end = t.picEnd;
    if (end == null || !t.picDone || last(vb.buffered) <= end) return;
    vb.remove(end, Infinity);
    await done(vb);
    t.cutMade = true;
    finish(t);
  });
  // The sound up to `end` (the video's seconds): out with what's held, in again with the window closed there.
  async function feed(t, end) {
    const {ab} = t;
    if (ab.buffered.length) { ab.remove(0, Infinity); await done(ab); }
    ab.appendWindowEnd = Math.max(.05, end);
    ab.appendBuffer(t.sound);
    await done(ab);
    // One unbroken stretch from the start (a phone short of memory can drop part of it without saying).
    if (ab.buffered.length !== 1 || ab.buffered.start(0) > .2) throw new Error("the player dropped part of the sound");
    t.end = end;
    t.full = ab.buffered.end(0);      // the sound can be a little shorter than asked for (the item's own end)
    finish(t);
  }
  // Part of the sound gone from the player. Chrome frees what it holds from
  // before the playhead when it wants the memory, and doesn't say so
  // (Safari does: bufferedchange, below): stopped at End, that's the clip's
  // start. A seek there then waits for ever, and every later seek behind it:
  // the picture stays on End's frame and taps do nothing.
  const holed = t => {
    if (t.ab.updating || t.ms.readyState === "closed") return false;
    const a = t.ab.buffered;
    return a.length !== 1 || a.start(0) > .2 || (t.end != null && a.end(0) < Math.min(t.end, t.full) - .1);
  };
  return {
    drop, holed,
    can: parts => !!(parts && TRIM_OK),
    // Both parts into vid: the sound whole (it's small), the picture as it
    // downloads, so a long preview starts once its first pieces are in.
    // Resolves once the picture's start and the sound are in; `keep` is
    // handed the trim state at once (v.trim); `fail` is called if the rest
    // of the picture can't be loaded later. Rejects when it can't be done.
    async load(vid, parts, end, live, keep, fail) {
      if (loading) loading.abort();
      const ctl = loading = new AbortController();
      const get = async u => { const r = await fetch(u, {credentials: "same-origin", signal: ctl.signal}); if (!r.ok || !r.body) throw new Error(`part ${r.status}`); return r; };
      const [picR, soundR] = await Promise.all([get(parts.video), get(parts.audio)]);
      const sound = await soundR.arrayBuffer(), rd = picR.body.getReader();
      // The picture's header (and first pieces): enough to read its codec from.
      let head = new Uint8Array(0), all = false;
      while (head.length < 4096 && !all) {
        const {value, done: d} = await rd.read();
        if (value) { const m = new Uint8Array(head.length + value.length); m.set(head); m.set(value, head.length); head = m; }
        all = d;
      }
      const vt = codec(head), at = codec(new Uint8Array(sound));
      if (!vt || !at || !TRIM_MS.isTypeSupported(vt) || !TRIM_MS.isTypeSupported(at)) throw new Error(`can't play ${vt} / ${at} in parts`);
      if (!live()) { ctl.abort(); throw new Error("superseded"); }
      const ms = new TRIM_MS();
      if (url) URL.revokeObjectURL(url);
      vid.disableRemotePlayback = true;      // Safari only feeds a player that won't hand off to AirPlay
      vid.src = url = URL.createObjectURL(ms);
      // Opened within 5 s of being on screen (a hidden tab may not open it until it's back).
      await new Promise((ok, no) => {
        let seen = 0;
        const iv = setInterval(() => { if (!document.hidden && ++seen >= 10) { clearInterval(iv); no(new Error("the player didn't open")); } }, 500);
        ms.addEventListener("sourceopen", () => { clearInterval(iv); ok(); }, {once: true});
      });
      const vb = ms.addSourceBuffer(vt), ab = ms.addSourceBuffer(at);
      vb.timestampOffset = parts.v_off || 0;
      ab.timestampOffset = parts.a_off || 0;
      const t = {ms, vb, ab, sound, end: null, full: 0, busy: null, picDone: false, pic: [head], picEnd: null, cutMade: false, vqP: null};
      // Kept from now (keep): a play that starts once the picture is in waits for the sound through t.busy.
      const first = t.busy = (async () => { await vq(t, async () => { vb.appendBuffer(head); await done(vb); }); await feed(t, end); })();
      first.catch(() => {}).finally(() => { if (t.busy === first) t.busy = null; });
      keep(t);
      await first;
      // Safari may drop part of what it holds when memory is short
      // (bufferedchange, its own event): a hole in the sound up to End, or
      // in the picture once it's all in, and the one file plays instead.
      const intact = () => {
        if (ctl.signal.aborted || t.busy || ab.updating || vb.updating || ms.readyState === "closed") return;
        const a = ab.buffered, okA = a.length === 1 && a.start(0) <= .2 && (t.end == null || a.end(0) >= t.end - .1);
        if (!okA || (t.picDone && vb.buffered.length !== 1)) fail(new Error("the browser dropped part of the preview"));
      };
      ab.addEventListener("bufferedchange", intact);
      vb.addEventListener("bufferedchange", intact);
      // The rest of the picture, piece by piece as it arrives.
      (async () => {
        let got = all;
        while (!got) {
          const {value, done: d} = await rd.read();
          if (value && value.length) { t.pic.push(value); await vq(t, async () => { vb.appendBuffer(value); await done(vb); }); }
          got = d;
        }
        await vq(t, async () => {
          if (vb.buffered.length !== 1) throw new Error("the player dropped part of the picture");
          t.picDone = true;
          finish(t);
        });
        if (loading === ctl) loading = null;
        if (t.picEnd != null) await cutNow(t);     // a play began while it was still arriving
      })().catch(err => { if (!ctl.signal.aborted) fail(err); });
      return t;
    },
    // While it plays, the player holds no picture from `end` on either
    // (otherwise, on an iPhone, a frame of the next shot flashes at End:
    // the stop is timed off the frames, and the frame after the one it
    // pauses on still gets through). With nothing there to show, no
    // timing can. `end` is just past the clip's last frame (lastFrameEnd).
    // Doesn't hold up the play.
    cut(t, end) {
      if (t.picEnd != null && Math.abs(t.picEnd - end) < 5e-4) return Promise.resolve();
      const back = t.picEnd != null && end > t.picEnd ? this.whole(t, true) : null;   // End moved out since: all of it first
      t.picEnd = end;
      return back ? back.then(() => cutNow(t)) : cutNow(t);
    },
    // Stopped: the whole picture again (edge frames and scrubs use the 2 s
    // past End), fed from the bytes kept here.
    // back: for a play whose End moved out (cut), so also with the next cut already asked for.
    whole(t, back = false) {
      if (t.picEnd == null) return Promise.resolve();
      t.picEnd = null;
      return vq(t, async () => {
        if ((t.picEnd != null && !back) || !t.cutMade) return;        // playing again already, or nothing was taken out
        for (const c of t.pic.slice()) { t.vb.appendBuffer(c); await done(t.vb); }
        t.cutMade = false;
        finish(t);
      });
    },
    // The sound's end moved to `end`. null when it's already there; else a promise (rejects if the player refuses).
    // Sound the browser has dropped meanwhile counts as not there.
    to(t, end) {
      if (!t || (t.end != null && Math.abs(t.end - end) < 5e-4 && !t.busy && !holed(t))) return null;
      const run = async () => { if (t.end == null || Math.abs(t.end - end) >= 5e-4 || holed(t)) await feed(t, end); };
      const p = t.busy = (t.busy || Promise.resolve()).catch(() => {}).then(run).finally(() => { if (t.busy === p) t.busy = null; });
      return p;
    },
  };
})();
// The loaded preview's trim state, when its element is the player.
const apTrim = () => (st.ap && st.ap.audio === el.vpVid && st.vpLoaded && st.vpLoaded.trim) || null;
// Where the picture is cut for a play: after the clip's last frame, the
// one the pane shows for End (endFrameT: for a snapped End, half a frame
// before it; seen on an iPhone: End 847.533 on a cut, frames at 847.489
// and 847.531. The preview's frames sit a millisecond or two off the
// source's, so the next shot's first frame can be stamped 2 ms before
// End: "before End" by its time, and it flashes). A quarter frame past
// the point End's frame is aimed at: after that frame's start, before the
// next one's.
const lastFrameEnd = ap => {
  const fr = +snapS().fr || (ap.vfDt ? 1 / ap.vfDt : 24);
  return endFrameT(ap.end) + .25 / fr;
};
// Before a play: the sound ends at this player's End. null when it does
// already (the play goes out at once); else a promise the play waits on
// (a few ms: the sound is fed again from memory). A player that refuses:
// the one file instead (vpLoad picks the play up where it was).
const apTrimTo = ap => {
  const v = st.vpLoaded, t = apTrim();
  if (!t) return null;
  Trim.cut(t, lastFrameEnd(ap) - ap.base).catch(() => trimFell(v));   // no picture past the clip's last frame while it plays; not waited for
  const p = Trim.to(t, ap.end - ap.base);
  return p ? p.then(() => true, () => { trimFell(v); return false; }) : null;
};
// The clip has settled on a new End while nothing plays: the sound is fed
// to it now, so the next tap plays at once (and inside the tap, which iOS
// Safari wants for sound). A play that comes first does it itself.
function trimSettle() {
  const v = st && st.vpLoaded, t = v && v.trim;
  if (!t || isGif() || st.unset || (st.ap && (st.ap.playing || st.ap.loading)) || !vpCovers(v, st.start, st.end)) return;
  const p = Trim.to(t, st.end - v.start);
  if (p) p.catch(() => trimFell(v));
}
// Stopped (paused, or played to End): the player's whole picture back.
function trimWhole() {
  const v = st && st.vpLoaded, t = v && v.trim;
  if (t) Trim.whole(t).catch(() => trimFell(v));
}
// A seek that hasn't landed after SEEK_STUCK ms with the whole preview in
// memory never will (see holed): the sound is fed again if part of it is
// gone, which lets the waiting seek land; otherwise, or if that didn't help,
// the one file plays instead. Armed by every seek of the player.
const SEEK_STUCK = 1200;
let stuckT = 0;
// One timer from the first seek that hasn't landed: another tap doesn't put it off.
function seekLanded() { clearTimeout(stuckT); stuckT = 0; }
function seekWatch(mended = false) {
  if (stuckT) return;
  const v = st && st.vpLoaded, t = v && v.trim, mine = st;
  if (!t) return;
  stuckT = setTimeout(() => {
    stuckT = 0;
    if (st !== mine || st.vpLoaded !== v || v.trim !== t || !el.vpVid.seeking) return;
    if (document.hidden || !t.picDone || t.busy) { seekWatch(mended); return; }     // still arriving, or not on screen
    const gone = Trim.holed(t);
    FrameLog.event(gone ? "seek stuck: sound missing, fed again" : "seek stuck: the one file instead", el.vpVid.currentTime + v.start);
    if (!mended) Track.error(`Preview seek stuck: ${gone ? "sound dropped by the browser" : "no sound missing"}`);
    const p = gone && !mended ? Trim.to(t, t.end) : null;
    if (p) p.then(() => seekWatch(true), () => trimFell(v)); else trimFell(v);
  }, SEEK_STUCK);
}
function trimFell(v) {
  if (!v || v.fell) return;
  v.fell = true;
  v.trim = null;
  if (st.vp === v || st.vpLoaded === v) vpLoad(v, v.url, null);
}

// The fallback, where the sound can't be trimmed (Trim above): preview
// sound stops at End as heard (AudioDelay), muted from End minus the
// output's sound lead. A GIF preview is always muted.
// Muting, not turning the volume down. The volume would keep Chrome's
// clock from jumping (below), but sound already handed to Bluetooth
// headphones still plays at full volume, and how much is queued past the
// measured lead differs by phone and headphones, so no one lead fits: one
// pair of earbuds ran ~0.3 s past End. Muting lands on the measured lead
// (checked on two sets of phone and headphones).
// The cost: Chrome moves a muted player's sound to a silent output with
// no delay, so its clock jumps ahead by the output's delay the moment it
// mutes, and the picture skips to End. Without care a frame of the next
// shot paints in that jump. So the picture is frozen under the
// cover at the mute (vpCoverOn: the frame on screen now) and stays frozen
// until the stop puts End's own frame there. A short hold on the picture
// near End is accepted; a frame or a word past End is not.
const apTail = () => {
  const ap = st.ap, m = ap && ap.audio;
  if (!m || !ap.video) return;
  if (isGif()) { if (!m.muted) m.muted = true; return; }
  if (apTrim()) { if (m.muted) m.muted = false; return; }   // no sound past End in the player: nothing to mute
  // Never before Start + 0.3 s: a clip shorter than the delay still plays.
  const want = apT() >= Math.max(ap.end - AudioDelay.s - .02, ap.start + .3);
  if (m.muted === want) return;
  if (want && ap.playing && m === el.vpVid) { coverWant = null; vpCoverOn(); }
  m.muted = want;
  if (ap.playing) FrameLog.event(want ? "sound lead: muted, picture held" : "sound lead: unmuted", apT());
};
// A GIF's loop in its preview: the edges the export will
// use and the frames it will hold. An edge up to GIF_SNAP past a shot
// cut moves onto it (mirrors gif.snap_edges: Start/End are tenths, so End
// a tenth past a cut would keep a frame of the next shot; the cuts are the
// snap points' scan, the one the export reads too). The render lists the
// source time of every frame it holds, on the GIF's own grid
// (gif.grid_chain), so the loop runs from the GIF's first frame to just
// before the frame after its last. {from, to}: seek to from, wrap at to.
const GIF_SNAP = .12;
const gifEdges = (s, e, cuts) => {
  let a = s, b = e;
  for (const [f, l] of cuts || []) {
    if (l > s && l <= s + GIF_SNAP) a = Math.max(a, l);
    if (f >= e - GIF_SNAP && f < e) b = Math.min(b, f);
  }
  // The cut's own frame: kept at Start, dropped at End (the frame list
  // and the cuts come from the same render, so they compare exactly).
  return b - a < .5 ? [s, e] : [a, b];
};
// Where a GIF plays from: the playhead, held inside
// the GIF's own frames; before its first frame (a Start snapped onto a cut)
// or on or past its last, from its first (resuming on the last frame
// would show the next shot's).
const gifFrom = (g, from, start) => {
  const t = (from || 0) + start;
  return from > 0 && t >= g.from && t < g.last - .01 ? t : g.from;
};
const gifLoop = ap => {
  const v = ap.video && st.vpLoaded, fr = v && v.frames;
  const [a, b] = gifEdges(ap.start, ap.end, snapS().cuts);
  if (!fr || !fr.length) return {from: a, to: b - .03, last: b - .04};
  const i = fr.findIndex(t => t >= a - .001), k = fr.findIndex(t => t >= b - .001);
  const first = i < 0 ? a : fr[i];
  // One animation frame before the first frame past the GIF's last, so it never shows.
  const after = k < 0 ? b : fr[k], last = k > 0 ? fr[k - 1] : k < 0 ? fr[fr.length - 1] : first;
  return {from: first + .005, to: Math.max(first + .04, after - .02), last: Math.max(first, last) + .005};
};
// The preview's state onto the screen: the playhead, the pane (its glyph),
// Find's frames. There is no preview mode to open or close; the playhead
// is always on the film once there's a selection.
function apSync() {
  const ap = st.ap || {};
  if (!el.saveErr || !el.playhead) return;
  const over = apOver() && !ap.playing && !ap.paused;
  if (!over && el.saveErr.textContent === OVER_MSG) el.saveErr.textContent = "";
  const live = !!(ap.playing || ap.starting) && ap.audio && apFresh();
  if (live && !st.phHeld) apAt(apT());
  phSync();
  // Find's frames: the tile at the playhead, while it plays and where it stopped.
  if (!ap.playing) { const t = st.ap && st.ph != null && !st.unset ? phT() : null; fFollow(t); dNow(t); }
  tileLines();                         // the line under the pane
  vpSync();
  vpXSync();
}

// The playhead. st.ph: where it was put (a tap or drag on
// the film, a swipe of the picture, where a play stopped); null: on Start,
// following it, until something plays or it's moved. While a preview
// plays, the player's own clock.
function phT() {
  const ap = st.ap;
  if (ap && ap.audio && apFresh() && (ap.playing || ap.starting) && !st.phHeld) return apT();
  const {start, end} = shownEdges();
  return st.ph != null ? Math.max(start, Math.min(end, st.ph)) : start;
}
// The line on the film: white, 2.5 px, a thin dark outline. Hidden only
// off the window (a long clip zoomed in on a held edge).
function phSync() {
  const p = el.playhead;
  if (!p) return;
  // An edge moved past the playhead pulls it along (it stays on that edge).
  // A new selection (both edges changed: a Find pick, End here, a search
  // result) puts it back on Start.
  if (st.d && !st.unset) {
    const pe = st.phEdges;
    if (pe && st.start !== pe[0] && st.end !== pe[1] && !(st.ap && st.ap.playing)) { st.ph = null; }
    st.phEdges = [st.start, st.end];
  }
  if (st.ph != null && st.d && !st.unset && !(st.ap && st.ap.playing)) st.ph = Math.max(st.start, Math.min(st.end, st.ph));
  const on = !!st.d && !st.unset;
  const t = on ? phT() : 0;
  p.hidden = !on || t < st.w0 - .01 || t > st.w1 + .01;
  if (!p.hidden) p.style.left = xCss(frac(t));
  if (on && el.span) el.span.setAttribute("aria-valuetext", fmt1(t));
}
// Where the pane's frame is: the edge being dragged, else
// the playhead. tile: which of the two tiles holds it (End's for a
// playhead on End, so a play that stopped there holds End's frame).
function paneFrame() {
  const g = isGif() ? gifLoop({video: true, start: st.start, end: st.end}) : null;
  const endT = g ? g.last : Math.max(st.start, st.end - .04), startT = g ? g.from : startFrameT(st.start);
  const k = st.drag ? st.drag.which : st.ddrag ? st.ddrag.which : st.fdrag ? st.fdrag.which : st.stepEdge || null;   // stepEdge: the step arrows are out
  if (k === "end") return {tile: "end", t: endT};
  if (k === "start") return {tile: "start", t: startT};
  const t = phT();
  if (st.ph == null || Math.abs(t - st.start) < 1e-3) return {tile: "start", t: startT};
  if (Math.abs(t - st.end) <= .05) return {tile: "end", t: endT};
  return {tile: "start", t, mid: true};
}
// The pane flashes a play glyph when Preview starts or resumes, in the
// middle of the picture, YouTube style (a dark circle that grows as it
// fades): it grows out of the play glyph that stood there.
// A pause shows that glyph again instead of flashing (the two would
// overlap). Not after a stall mid-play.
const ICON_PLAY = `<svg viewBox="0 0 24 24" width="30" height="30"><path d="M8 5.5v13l10.5-6.5z" fill="currentColor"/></svg>`;
function vpFlash() {
  const i = el.vpIcon;
  if (!i || st.unset || st.phHeld || st.drag || st.ddrag || st.stripDragging) return;
  i.innerHTML = ICON_PLAY;
  i.classList.remove("flash");
  void i.offsetWidth;                    // restart the fade on a quick second tap
  i.classList.add("flash");
}
const apAt = t => { st.ph = t; el.playhead.style.left = xCss(frac(t)); vpFollow(t); capOver(t); fFollow(t); dNow(t); tileLines(); };

// The film is the playhead's (it never moves Start or End): a tap on it
// inside the clip puts the playhead there and the pane shows that frame; a
// drag scrubs (no time shown: the playhead, the pane's frame and the box's
// line show the position). A preview playing pauses while it's held and
// plays on from the new spot if that's inside the clip. A swipe up or
// down scrolls the page and leaves the playhead where it was. ←/→ on the
// focused film move it a second (Alt: a tenth).
function bindFilm() {
  const s = el.span;
  if (!s) return;
  // Held inside the clip: the playhead never marks a spot outside it, since
  // extending the clip is the edges' job (the grips and the arrow bar).
  const move = t => {
    st.ph = Math.max(st.start, Math.min(st.end, t));
    phSync();
    updateTiles();
  };
  let g = null;
  s.addEventListener("pointerdown", e => {
    if (e.button || st.unset || st.drag) return;
    const t0 = timeAt(e.clientX), r = el.span.getBoundingClientRect(), slop = 6 * (st.w1 - st.w0) / Math.max(1, r.width);
    if (t0 < st.start - slop || t0 > st.end + slop) return;    // outside the clip: nothing (a scroll still works)
    e.preventDefault();
    e.stopPropagation();
    Step.hide();                         // a tap elsewhere
    barRest();
    try { s.setPointerCapture(e.pointerId); } catch {}
    const ap = st.ap, was = !!(ap && ap.playing && apFresh());
    g = {id: e.pointerId, x0: e.clientX, y0: e.clientY, was, ph0: st.ph, moved: false};
    if (was) { st.ph = apT(); ap.keepPh = true; ap.quiet = true; ap.audio.pause(); }
    st.phHeld = true;
    el.playhead.classList.add("held");
    vpPlaySync();
    move(timeAt(e.clientX));
  });
  s.addEventListener("pointermove", e => {
    if (!g || e.pointerId !== g.id) return;
    const dx = Math.abs(e.clientX - g.x0), dy = Math.abs(e.clientY - g.y0);
    if (!g.moved && dy > 14 && dy > dx * 1.5) { let_go(true); return; }   // a swipe, not a tap
    if (dx > 3) g.moved = true;
    move(timeAt(e.clientX));
  });
  const let_go = back => {
    const was = g;
    g = null;
    st.phHeld = false;
    el.playhead.classList.remove("held");
    if (back) st.ph = was.ph0;
    if (was.was && st.ph != null && st.ph >= st.start && st.ph < st.end - .05) apPlay(st.ph - st.start);
    else { apSync(); updateTiles(); }
  };
  s.addEventListener("pointerup", e => { if (g && e.pointerId === g.id) let_go(false); });
  s.addEventListener("pointercancel", e => { if (g && e.pointerId === g.id) let_go(!g.moved); });
  s.addEventListener("keydown", e => {
    const d = {ArrowLeft: -1, ArrowRight: 1}[e.key];
    if (!d || st.unset) return;
    e.preventDefault();
    const ap = st.ap;
    if (ap && ap.playing && apFresh()) { st.ph = apT(); ap.keepPh = true; ap.quiet = true; ap.audio.pause(); }
    move(phT() + d * (e.altKey ? .1 : 1));
  });
}

// Swipe the picture (relative): touching down doesn't jump; the full
// width of the pane is the whole clip, from wherever the playhead is.
// Frames follow the finger (no time shown); letting go plays on
// if it was playing. A tap still plays or pauses; up and down still
// scroll the page.
function bindPaneSwipe() {
  const pane = el.tiles;
  let g = null, swiped = false;
  // With pointer capture the click that ends a swipe lands on the pane
  // itself; drop that one click here, before anything sees it.
  pane.addEventListener("click", e => {
    if (!swiped) return;
    swiped = false;
    e.stopPropagation();
    e.preventDefault();
  }, true);
  const at = e => ({x: e.clientX, y: e.clientY});
  // A mouse swipe over a still (Find's frames shown) would start the
  // browser's own image drag, which cancels the swipe after one move.
  pane.addEventListener("dragstart", e => e.preventDefault());
  pane.addEventListener("pointerdown", e => {
    if (e.button || st.unset || !e.target.closest(".tile-img")) return;
    const p = at(e);
    g = {id: e.pointerId, x0: p.x, y0: p.y, on: false};
  });
  pane.addEventListener("pointermove", e => {
    if (!g || e.pointerId !== g.id) return;
    const p = at(e), dx = p.x - g.x0, dy = p.y - g.y0;
    if (!g.on) {
      if (Math.abs(dx) < 8 || Math.abs(dx) < Math.abs(dy)) return;
      if (st.unset || (st.ap && st.ap.waiting)) { g = null; return; }
      g.on = true;
      pane.setPointerCapture(e.pointerId);
      const ap = st.ap;
      g.was = !!(ap && ap.playing && apFresh());
      if (g.was) { st.ph = apT(); ap.keepPh = true; ap.quiet = true; ap.audio.pause(); }
      g.t0 = Math.max(st.start, Math.min(st.end - .05, phT()));
      g.w = pane.getBoundingClientRect().width;
      st.phHeld = true;
      vpPlaySync();
    }
    const t = Math.max(st.start, Math.min(st.end - .05, g.t0 + dx / g.w * (st.end - st.start)));
    st.ph = t;
    phSync();
    updateTiles();
    // Find follows the swipe live (otherwise the frames view's white tile
    // and the lines' spoken line only catch up on release).
    fFollow(t);
    dNow(t);
    dSpeak(t, true);
  });
  const up = e => {
    if (!g || e.pointerId !== g.id) return;
    const was = g;
    g = null;
    if (!was.on) return;
    swiped = true;
    setTimeout(() => { swiped = false; }, 400);    // in case no click follows
    st.phHeld = false;
    if (was.was) apPlay(st.ph - st.start);
    else { apSync(); updateTiles(); }
  };
  pane.addEventListener("pointerup", up);
  pane.addEventListener("pointercancel", up);
}

// Seek the preview's media m to its time mt. When m is the
// video, the frame on screen is first copied onto a canvas over it
// (vpCoverOn), lifted once the frame asked for has painted: a preview has
// a keyframe each half second, and a seek between two can paint the
// keyframe for one frame before the frame asked for (an unrelated frame
// flashing at End and at a GIF's seam; the export never seeks).
// why: for the frame log only.
function vpSeek(m, mt, why) {
  // No cover for a seek within the frame on screen (the same picture lands; no new frame paints to lift it).
  if (m === el.vpVid && Math.abs(mt - m.currentTime) > (st.ap && st.ap.vfDt || 1 / 24) * .9) { coverWant = mt; vpCoverOn(); }
  const base = st.ap && st.ap.audio === m ? st.ap.base : st.vpLoaded ? st.vpLoaded.start : 0;
  FrameLog.seek(mt + base, why);
  m.currentTime = mt;
}
let coverT = 0, coverWant = null, coverAt = 0;
// The seek has landed: the cover lifts on the frame asked for (the painted
// frame's time within a frame of the target), not on whatever paints first
// (lifting on any frame would lift onto the stale one). A
// few frames painted elsewhere while nothing is seeking any more: lifted
// anyway (the browser may count time a little differently).
function vpCoverLanded() {
  const vid = el.vpVid;
  if (!el.vpCover || el.vpCover.hidden) return;
  let tries = 0;
  const dt = st.ap && st.ap.vfDt || 1 / 24;
  // Already painted (the frame can land 7 ms after the seek, before
  // "seeked"; the callback below would then wait for a frame that never
  // comes on a paused video, and the cover would stay 150 ms).
  if (coverWant != null && lastPaint && lastPaint.at >= coverAt && Math.abs(lastPaint.t - coverWant) <= dt + .005) { vpCoverOff(); return; }
  const cb = (now, md) => {
    if (!el.vpCover || el.vpCover.hidden) return;
    if (vid.seeking) return;                                   // another seek started: its own landing lifts it
    const hit = md && coverWant != null ? Math.abs(md.mediaTime - coverWant) <= dt + .005 : true;
    if (hit || ++tries > 3) vpCoverOff();
    else vid.requestVideoFrameCallback(cb);
  };
  if (typeof vid.requestVideoFrameCallback === "function") vid.requestVideoFrameCallback(cb);
  else requestAnimationFrame(() => requestAnimationFrame(() => { if (!vid.seeking) vpCoverOff(); }));
  // Landed on the frame already shown: nothing new paints, so no callback; lift soon after.
  const at = coverAt;
  setTimeout(() => { if (coverAt === at && !vid.seeking) vpCoverOff(); }, 150);
}
function vpCoverOn() {
  const vid = el.vpVid, c = el.vpCover;
  if (!c || !vid.classList.contains("on") || el.vpLayer.hidden || vid.readyState < 2 || !vid.videoWidth) return;
  if (!c.hidden) return;               // already up: keep its picture (the frame now could be the stale one)
  if (vid.seeking) return;             // mid-seek: the frame on screen may already be wrong
  try {
    if (c.width !== vid.videoWidth || c.height !== vid.videoHeight) { c.width = vid.videoWidth; c.height = vid.videoHeight; }
    c.getContext("2d").drawImage(vid, 0, 0, c.width, c.height);
  } catch (e) { return; }
  c.hidden = false;
  coverAt = performance.now();
  FrameLog.cover(true);
  clearTimeout(coverT);
  // Whatever happens, it lifts: after 0.5 s, or once a slow seek (a range
  // request on the phone) has landed, up to 2 s.
  const tick = () => {
    if (vid.seeking && performance.now() - coverAt < 2000) coverT = setTimeout(tick, 250);
    else vpCoverOff();
  };
  coverT = setTimeout(tick, 500);
}
function vpCoverOff() {
  const c = el.vpCover;
  clearTimeout(coverT);
  if (!c || c.hidden) return;
  c.hidden = true;
  FrameLog.cover(false);
}

// Drop the player (Video ⇄ GIF: a Video preview that had played to End
// would otherwise replay in GIF, with its sound and burned-in subtitles). The
// playhead stays where it is.
function apStop() {
  if (!st.ap) return;
  apDrop(st.ap);
  st.ap = null;
  el.vpVid.muted = true;
  if (Expand.isOn(el.tiles)) Expand.close();
  if (el.dlist) el.dlist.querySelectorAll("li.speaking").forEach(li => li.classList.remove("speaking"));
  apSync();
}

// The Check buttons (in Find too): the replay icon plays the clip from
// Start; Check ending the last end-runup (1.5 s) up to End, stopping on
// End's frame. A clip that short plays whole.
function apCheck(which) {
  if (st.unset || !st.d || st.d.unclippable) return;
  const len = st.end - st.start, ru = Motion.wait("end-runup") / 1000 || 1.5;    // a length of sound, not a motion
  apPlay(which === "end" && len > ru ? r10(len - ru) : 0);
}

// A tap waiting for the render: the turning ring at once; after VP_PCT_MS
// the render's percentage inside it (the line under the pane already shows
// the progress, so words in the ring's place would say nothing more).
// Words only for what the number can't say: "Preview queued" once it has
// waited VP_SLOW_MS, and a retry.
const VP_SLOW_MS = 4000, VP_PCT_MS = 2000;
const RENDER_FAIL = "Couldn't render the preview. Try again in a moment.";

const PLAY_TAIL = 1;
function apPlay(from, paused = false) {
  const mine = st, ap = st.ap;
  if (apOver() && !apFresh()) { el.saveErr.textContent = OVER_MSG; return; }
  vpEnsure();
  // Waiting for the video: a second tap cancels.
  if (apFresh() && ap.waiting) {
    clearTimeout(ap.waitT);
    Object.assign(ap, {waiting: false, loading: false, error: true});
    apSync();
    return;
  }
  // A player made without the video, not playing, and the video is ready by
  // now: dropped, and started again on the video.
  if (apFresh() && !ap.video && !ap.playing && vpCovers(st.vpLoaded, ap.start, ap.end)) {
    const at = from != null ? from : ap.paused ? apT() - ap.start : 0;
    apDrop(ap);
    ap.error = true;
    return apPlay(at);
  }
  // A tap (from null): pause while playing; otherwise play from the
  // playhead when it's inside the clip and short of End (within a tenth),
  // else from Start (the playhead is always on the film).
  // A playhead less than PLAY_TAIL from End plays from Start too (a play
  // from a moment short of End, often where an edge move left the
  // playhead, would play a sliver and stop, which reads as broken;
  // ↺ Check ending plays up to End on purpose).
  if (from == null) {
    if (apFresh() && ap.playing) { ap.audio.pause(); return; }
    const t = phT();
    from = st.ph != null && t >= st.start - 1e-3 && t < st.end - PLAY_TAIL ? Math.max(0, t - st.start) : 0;
  }
  barRest();
  if (apFresh()) {
    const a = ap.audio;
    // From Start: the export's first frame. A GIF: its own first frame
    // (from Start would show the frame before it).
    const g = isGif() ? gifLoop(ap) : null;
    const want = g ? gifFrom(g, from, ap.start) : from > 0 ? from + ap.start : ap.video ? startFrameT(ap.start) : ap.start;
    if (Math.abs(apT() - want) > .02 || !ap.paused) {
      vpSeek(a, want - ap.base, from > 0 ? "play from" : "play from Start");
      ap.seekGuard = performance.now() + 250;   // some phones don't report the seek at once
    }
    ap.atEnd = false;
    ap.starting = true;                       // counts as live from now: no edge frame seeks in between
    apTail();                                 // unmuted again when it plays from before End
    st.vpEdge = false;
    st.edgeWant = null;
    apAt(apT());
    // From the end, a play() sent while the seek back to Start is still
    // landing can do nothing on an Android phone (the first tap after a
    // Preview finished is lost). Play once the seek has landed, and if it
    // still hasn't started a moment later, ask once more.
    // (A start the browser refuses, iOS Safari outside a tap: lands paused, and the next tap plays.)
    const go = () => {
      if (st !== mine || st.ap !== ap) return;
      a.play().catch(err => {
        if (st !== mine || st.ap !== ap || !err || err.name !== "NotAllowedError") return;
        Object.assign(ap, {loading: false, playing: false, paused: true, starting: false});
        apSync();
      });
    };
    const start = () => { if (a.seeking) a.addEventListener("seeked", go, {once: true}); else go(); };
    const fed = apTrimTo(ap);                 // the sound ends at End (Trim)
    if (fed) fed.then(ok => { if (ok && st === mine && st.ap === ap) start(); }); else start();
    clearTimeout(ap.kickT);
    ap.kickT = setTimeout(() => { if (st === mine && st.ap === ap && !ap.playing && a.paused && !ap.paused) go(); }, 800);
    return;
  }
  // Nothing yet, or Start / End moved since: this range, made afresh (the
  // old one stops; its Preview box stays until the new one plays).
  if (ap) apDrop(ap);
  const start = st.start, end = st.end, v = st.vpLoaded;
  // A preview video that already covers the range plays on its own, with
  // its sound: one element, one clock. Otherwise the tap waits for the
  // render and Preview starts on its own when it's ready (the pane dims,
  // with a progress line; vpWaitSync). No audio-only start: sound without
  // the matching picture reads as broken.
  const vid = vpCovers(v, start, end) ? el.vpVid : null;
  const m = vid || new Audio();
  st.ap = {audio: m, base: vid ? v.start : start, video: !!vid, range: curRange(), start, end, len: end - start,
           loading: true, playing: false, paused: false};
  el.saveErr.textContent = "";
  apBind(st.ap, mine);
  if (vid) {
    vid.muted = isGif();
    vid.volume = 1;                          // the sound lead is muted, never turned down (apTail)
    vid.playbackRate = 1;
    vpSeek(vid, (isGif() ? gifFrom(gifLoop(st.ap), from, start) : from ? from + start : startFrameT(start)) - v.start, "new player");
    if (paused) {                        // handed over while paused: stay paused there
      Object.assign(st.ap, {loading: false, paused: true});
      apSync();
      return;
    }
  } else {
    const nap = st.ap;
    nap.from = from || 0;
    const coming = st.vp && ["queued", "rendering", "loading"].includes(st.vp.state) && vpCovers(st.vp, start, end);
    if (coming && !paused) {
      nap.waiting = true;
      nap.waitedAt = performance.now();
      apSync();
      return;
    }
    Object.assign(nap, {loading: false, error: true});
    if (!paused) el.saveErr.textContent = RENDER_FAIL;
    apSync();
    return;
  }
  // After a wait, play() runs outside the tap; iOS Safari refuses sound
  // there (Android allows it). Then it lands paused at that spot, so the
  // button reads Resume and the next tap plays.
  const nap = st.ap;
  const fed = apTrimTo(nap);                  // the sound ends at End (Trim)
  const play = () => { nap.asked = true; return m.play().catch(err => {
    if (st !== mine || st.ap !== nap || !err || err.name === "AbortError") return;   // a newer load or pause cut it off
    if (err.name === "NotAllowedError") Object.assign(nap, {loading: false, playing: false, paused: true});
    else {
      // The file can't be played (left as "loading", there would be no
      // message and every later tap would do nothing).
      Object.assign(nap, {loading: false, playing: false, error: true});
      el.saveErr.textContent = RENDER_FAIL;
    }
    apSync();
  }); };
  if (fed) fed.then(ok => { if (ok && st === mine && st.ap === nap) play(); }); else play();
  apSync();
}

// Stop an old player and forget its handlers (the video element is reused).
function apDrop(ap) {
  clearTimeout(ap.waitT);
  clearTimeout(ap.kickT);
  ap.waiting = false;
  if (ap.ctl) ap.ctl.abort();
  if (ap.audio) ap.audio.pause();
  if (ap.audio === el.vpVid) trimWhole();      // its own pause handler is gone by now (Video ⇄ GIF mid-play)
}

// A preview that played to End leaves End's frame on the pane (a jump back
// to Start's would leave the last frame impossible to check). The pane
// turns to the End edge; its edge frame is the one just before End, where
// the video already sits. The next tap still plays from Start. Not a GIF:
// it loops.
function apHoldEnd() {
  if (isGif() || st.unset) return;
  st.ph = st.end;
  paneShow();
}
// The player's events, scoped to this ap (aborted when it's replaced or
// handed over). Stops itself at End: the video runs 2 s past it.
function apBind(ap, mine) {
  if (ap.ctl) ap.ctl.abort();
  FrameLog.reset();
  FrameLog.event(`player: ${ap.video ? "video" : "audio"}, base ${ap.base.toFixed(3)}, clip ${ap.start.toFixed(3)}–${ap.end.toFixed(3)}`
    + (ap.video && !isGif() ? `, sound ${apTrim() ? "trimmed at End" : "muted a lead before End"}` : ""));
  const ctl = ap.ctl = new AbortController(), m = ap.audio, on = {signal: ctl.signal};
  const mineNow = () => st === mine && st.ap === ap && ap.audio === m && !ctl.signal.aborted;
  // Not while a seek is landing: on a phone a seek back to Start lands a
  // moment after play() and the position still reads the old spot
  // meanwhile (a replay from the end would stop at once). Nothing more:
  // also waiting for the position to be seen back inside the range would
  // let a play from right by End run on into the 2 s rendered past it.
  // With per-frame callbacks (vfcEnd below) this clock check is only a
  // late backstop: the clock runs ahead of the frame on screen, so acting
  // on it could stop a frame early.
  const atEnd = () => {
    if (ap.seam || m.seeking || performance.now() < (ap.seekGuard || 0)) return false;
    // A GIF loops, by the same seam as the frames' own stop (gifSeam). Half
    // a frame after that one is due: the seam holds the GIF's last frame
    // itself, so starting it early shows nothing wrong, and starting it any
    // later lets the next shot's frame through.
    if (isGif()) {
      const loop = gifLoop(ap);
      if (apT() < loop.last - (ap.vfc ? (ap.vfDt || 1 / 30) / 2 : 0)) return false;
      FrameLog.event("clock: loop", apT());
      gifSeam(loop, false);
      return false;
    }
    // The clock well ahead of the last frame reported (on an Android
    // phone, muting made the clock jump 0.58 s, see apTail; also a
    // browser that stops reporting frames): the frame-early stop can't be
    // trusted, and this backstop's End + 0.15 s lets the next shot
    // through. The clock stops it two frames early instead; the pane
    // seeks onto End's frame after it either way (under the cover apTail
    // put up at the mute).
    const dt = ap.vfDt || 1 / 30, quiet = ap.vfc && ap.vfT != null && apT() - ap.vfT > 4 * dt;   // only against a frame actually seen
    if (quiet && !ap.vfQuiet) { ap.vfQuiet = true; FrameLog.event("clock ahead of the frames: the clock stops it", apT()); }
    if (!quiet) ap.vfQuiet = false;
    if (apT() < ap.end - (quiet ? 2 * dt : .03) + (ap.vfc && !quiet ? .15 : 0)) return false;
    ap.atEnd = true;
    ap.edgeForce = true;                     // the End frame's seek always goes out (stopped early)
    FrameLog.event("clock: stop at End", apT());
    m.pause();
    if (ap.vfc) stepBack(ap.vfT != null ? ap.vfT : apT(), ap.vfDt || 1 / 30, "step back (clock)");   // the backstop: frames past End got through
    return true;
  };
  // Stopping on the clip's last frame, never a frame past it (the export
  // never has one). A check on the clock once per animation frame, a few
  // hundredths before End, isn't enough: the clock and the frame on screen
  // drift apart, and a busy page or a seek still landing lets one frame of
  // the next shot through at End, or at a GIF's seam, and sometimes holds
  // it. So each frame the video puts on screen reports its own time
  // (requestVideoFrameCallback), and the preview stops by the frames,
  // before the one after the clip's last is due.
  // A GIF's seam pauses the media for a frame's length; a pause from the
  // page meanwhile (a tap, an edge moved) is a real pause.
  const nativePause = HTMLMediaElement.prototype.pause.bind(m);
  m.pause = () => {
    if (ap.seam && mineNow()) {
      clearTimeout(ap.seam);
      ap.seam = null;
      const done = !!ap.atEnd;
      ap.quiet = false;
      Object.assign(ap, {playing: false, paused: !done, starting: false});
      apSync();
      return;
    }
    nativePause();
  };
  if (ap.video && typeof m.requestVideoFrameCallback === "function") {
    ap.vfc = true;
    const onFrame = (now, md) => {
      if (!mineNow()) return;
      const t = ap.base + md.mediaTime;
      // The frame length, from consecutive frames (the smallest step seen: a dropped frame doesn't count).
      // Not from the first frame after a seek: it reports the seek's target,
      // not the frame's own time, so the step to the next frame is a
      // fraction of one (0.016 s seen), and with the smallest step kept that
      // would stick for the player's life. The stop at End would then look
      // too short a frame ahead and the next shot would paint before it
      // stopped (a flash). A step also counts only once seen twice in a
      // row (within 4 ms), so one odd report can't set it.
      const exact = !ap.vfSought && !m.seeking;
      if (exact && ap.vfMeas != null) {
        const dd = t - ap.vfMeas;
        if (dd > .012 && dd < .12) {
          if (ap.vfLast != null && Math.abs(dd - ap.vfLast) < .004) ap.vfDt = Math.min(ap.vfDt || 1, dd);
          ap.vfLast = dd;
        }
      }
      ap.vfMeas = exact ? t : null;
      ap.vfSought = false;
      ap.vfT = t;
      // Paused (an edge frame, a scrub): the clip's End doesn't bound what's shown.
      const live = ap.playing || ap.seam;
      FrameLog.frame(t, ap.vfDt || 1 / 30, live ? ap.end : Infinity, live && isGif() ? gifLoop(ap) : null);
      if (ap.playing && !st.apScrub && !m.seeking && performance.now() >= (ap.seekGuard || 0)) vfcEnd(t);
      m.requestVideoFrameCallback(onFrame);
    };
    m.requestVideoFrameCallback(onFrame);
    m.addEventListener("seeking", () => { ap.vfT = ap.vfMeas = ap.vfLast = null; ap.vfSought = true; }, on);   // a seek's jump isn't a frame's length, nor is the step out of it
  }
  // A GIF's loop: held on its last frame for that frame's length, then back
  // to Start and on, so the seam can be watched while the edges are nudged.
  // onLast: the last frame is the one on screen. past: a frame after it is
  // (not one to hold as the cover).
  const gifSeam = (loop, onLast, past = false) => {
    if (ap.seam) return;
    const dt = ap.vfDt || 1 / 30;
    // Back to Start: the jump goes out still paused and the play only
    // once Start's frame has painted. Safari on an iPhone flickers
    // between the last frame and the first when the jump and the play go
    // out together (lifting the cover later only makes it longer); the
    // jump onto the last frame, made paused, is always clean. Still the
    // seam meanwhile (ap.seam), so the page sees it as playing and a
    // tap's pause stops it.
    const go = () => {
      if (!mineNow() || !ap.seam) return;
      clearTimeout(ap.seam);
      ap.seam = null;
      FrameLog.event("seam play", loop.from);
      ap.seekGuard = performance.now() + 250;
      m.play().catch(() => {});
    };
    const back = () => {
      if (!mineNow() || !ap.seam) return;
      clearTimeout(ap.seam);
      ap.seam = setTimeout(go, 400);     // a backstop while the seek back lands
      const at = performance.now();
      const painted = () => {
        if (!mineNow() || !ap.seam) return;
        // The seek's frame can paint before "seeked" (lastPaint); else wait for it, a frame at most.
        if ((lastPaint && lastPaint.at >= at) || typeof m.requestVideoFrameCallback !== "function") requestAnimationFrame(go);
        else { m.requestVideoFrameCallback(() => go()); setTimeout(go, 100); }
      };
      const jump = () => {
        if (!mineNow() || !ap.seam) return;
        m.addEventListener("seeked", painted, {once: true, signal: ctl.signal});
        vpSeek(m, loop.from - ap.base, "seam");
      };
      // The cover goes up first, over the same picture, and the jump two
      // animation frames later, once it's on screen. Sent together, a
      // phone can show Start's frame before the cover, then the cover's
      // last frame: a flash back at the join.
      if (m !== el.vpVid) { jump(); return; }
      coverWant = loop.from - ap.base;
      vpCoverOn();
      requestAnimationFrame(() => requestAnimationFrame(jump));
    };
    // Held on the last frame for its length: a pause the rest of the
    // page doesn't see (still playing), unless someone pauses meanwhile.
    const hold = () => { if (ap.seam) { clearTimeout(ap.seam); ap.seam = setTimeout(back, Math.max(0, dt * 1000 - 33)); } };   // less the two animation frames before the jump
    ap.seam = setTimeout(back, 400);      // a backstop while the seek onto the last frame lands
    FrameLog.event("seam hold", apT());
    if (m === el.vpVid && !past) { coverWant = null; vpCoverOn(); }   // the frame on screen now, before the pause
    nativePause();
    if (!onLast) {
      m.addEventListener("seeked", hold, {once: true, signal: ctl.signal});
      vpSeek(m, loop.last - ap.base, "seam last");
    } else hold();
  };
  const vfcEnd = t => {
    const dt = ap.vfDt || 1 / 30;
    if (isGif()) {
      // The GIF's frames are listed: its last one shows for its length, then back to the first.
      const loop = gifLoop(ap);
      // One frame early, as at End below: the pause lands a moment late,
      // so pausing on the last frame would let the one after it
      // through. Paused on the frame before, the video is seeked onto the
      // last frame under the cover and held there for its length.
      if (t + dt < loop.last - .01) return;
      if (ap.seam) return;
      // On the last frame already: held as it is. Past it (a late report): back onto it.
      gifSeam(loop, Math.abs(t - loop.last) <= .01, t > loop.last + .01);
      return;
    }
    // A frame runs from its time to the next: the last one in the clip is
    // the one whose next would start at or after End (the export's rule:
    // frames before End). The pause goes out one frame EARLY, on the
    // frame before the last: a pause takes a moment to land and the
    // picture is composited apart from the page, so pausing on the last
    // frame's callback still lets the next shot's frame through for
    // 30-180 ms, whatever the cover does (measured in Firefox and on an
    // Android phone). Pausing a frame early, the frame that slips
    // through is the clip's last one; the pane then seeks onto the End
    // frame under the cover, so what's held is the same.
    if (t + 2 * dt < ap.end - .001) return;
    ap.atEnd = true;
    ap.edgeForce = true;
    FrameLog.event(`frame: stop at End (frame ${dt.toFixed(3)} s, a frame early)`, t);
    if (m === el.vpVid) { coverWant = null; vpCoverOn(); }
    m.pause();
    stepBack(t, dt, "step back");
  };
  // Too late (frames past End got through): back onto the clip's last one.
  const stepBack = (t, dt, why) => {
    if (t < ap.end - .001) return;
    const k = Math.floor((t - (ap.end - .001)) / dt) + 1;          // frames past the last
    vpSeek(m, Math.max(ap.start, t - k * dt) + .002 - ap.base, why);
  };
  // Playhead, fill and chips follow every frame (timeupdate is only ~4 a second).
  const frame = () => {
    if (!mineNow() || !ap.playing) { ap.rafOn = false; return; }
    apTail();
    if (atEnd()) { ap.rafOn = false; return; }
    if (!st.phHeld) { apAt(apT()); phSync(); }
    requestAnimationFrame(frame);
  };
  m.addEventListener("playing", () => {
    if (!mineNow()) return;
    clearTimeout(ap.kickT);               // it started: no retry (a short play that already ended isn't a failed one)
    ap.atEnd = false;
    ap.starting = false;
    ap.waiting = false;
    apAt(apT());                       // placed before it shows: no flash at the last spot
    if (!ap.playing) vpFlash();          // not after a stall mid-play
    Object.assign(ap, {loading: false, playing: true, paused: false});
    apSync();
    // One loop at a time (each GIF wrap would otherwise start another, about one more per loop).
    if (!ap.rafOn) { ap.rafOn = true; requestAnimationFrame(frame); }
  }, on);
  // Stopped: the picture past End goes back into the player (Trim.cut took it out for the play).
  m.addEventListener("pause", () => { if (!ap.seam && m.paused && m === el.vpVid) trimWhole(); }, on);
  m.addEventListener("ended", () => { if (m === el.vpVid) trimWhole(); }, on);
  m.addEventListener("pause", () => {
    if (!mineNow() || ap.seam || !m.paused) return;   // a GIF's seam (or already playing again): still playing
    if (m.ended && isGif() && !st.apScrub) return;    // it loops: "ended" is next
    ap.starting = false;
    const done = (m.ended && !isGif()) || ap.atEnd;
    ap.quiet = false;                   // (no pause flash: the play glyph appearing is the feedback)
    // The playhead stays where it stopped (a pause the page made for a
    // drag or a scrub has already put it where it wants it).
    if (!ap.keepPh && !st.phHeld) st.ph = done ? st.end : apT();
    ap.keepPh = false;
    Object.assign(ap, {playing: false, paused: !done});
    if (ap.asked) ap.loading = false;   // paused before it had started (a drag right after the tap): not starting any more, or no play glyph
    if (done && el.dlist) el.dlist.querySelectorAll("li.speaking").forEach(li => li.classList.remove("speaking"));
    if (done) apHoldEnd();
    apSync();
  }, on);
  m.addEventListener("ended", () => {
    if (!mineNow()) return;
    // A GIF's loop when End is the item's own end: the render stops right
    // there, so the media can end before the End check sees it.
    if (isGif() && !st.apScrub) {
      FrameLog.event("ended: loop", apT());
      gifSeam(gifLoop(ap), true);
      return;
    }
    Object.assign(ap, {playing: false, paused: false});
    if (el.dlist) el.dlist.querySelectorAll("li.speaking").forEach(li => li.classList.remove("speaking"));
    apHoldEnd();
    apSync();
  }, on);
  m.addEventListener("timeupdate", () => {
    if (!mineNow() || st.apScrub) return;
    if (ap.playing) apTail();
    if (ap.playing && atEnd()) return;
    dSpeak(apT(), false);              // Dialogue mode: the line being spoken
  }, on);
  m.addEventListener("error", () => {
    if (!mineNow()) return;
    Object.assign(ap, {loading: false, playing: false, paused: false, error: true});
    const max = limitsOf(st.d.limits).max_clip_seconds;
    el.saveErr.textContent = max && ap.end - ap.start > max ? `Preview goes up to ${shortTime(max)}.`
      : "Couldn't play the preview. Try again in a moment.";
    apSync();
  }, on);
}

// ----- Video preview -----
// The video is rendered on the server on the first Preview tap (360p,
// subtitles burned in as set, the clip's audio as exported, the selection
// plus up to VP_PAD s either side so a small nudge needs no new render).
// Until it's ready the tap waits (vpWaitSync), with a thin progress
// line along the pane's bottom. Once it's ready the video is the one
// player, sound and picture together (vpHandoff): two separate players
// drift apart on phones (Bluetooth adds its own audio delay), and
// Android can pause one when the other starts.
// Shown while Preview is playing or paused (or being swiped); dragging an
// edge, or Preview ending, puts that edge's frame back. Attribution is
// the tiles' own live overlay, laid over the video the same way.
const VP_PAD = 2;
// A GIF's preview is its own render: no subtitles, the GIF's frame rate, played muted.
const vpKey = () => (isGif() ? "gif" : `${subsOn() && st.subId != null ? st.subId : ""}|${st.audio ?? ""}`);
const vpIsPlayer = () => !!(st.ap && st.ap.audio === el.vpVid);
const vpCovers = (v, s, e) => !!v && v.key === vpKey() && v.start <= s + .05 && v.end >= Math.min(st.dur, e) - .05;

function vpEnsure() {
  if (!el.vpLayer || st.unset) return;
  const cur = st.vp;
  if (cur && cur.state !== "error" && vpCovers(cur, st.start, st.end)) return;
  if (vpCovers(st.vpLoaded, st.start, st.end)) { st.vp = st.vpLoaded; vpBar(); return; }   // the loaded one still fits
  const mine = st, vs = Math.max(0, r10(st.start - VP_PAD)), ve = Math.min(st.dur, r10(st.end + VP_PAD));
  const p = new URLSearchParams({start: vs, end: ve, ...itemParams(st.item)});
  if (isGif()) p.set("gif", "1");
  else if (subsOn() && st.subId != null) p.set("sub_id", st.subId);
  if (st.audio != null) p.set("audio_index", st.audio);
  const v = st.vp = {key: vpKey(), start: vs, end: ve, state: "queued", progress: 0, id: null};
  vpBar();
  const poll = async first => {
    if (st !== mine || st.vp !== v) return;
    try {
      const j = await api(first ? `/api/video-preview?${p}` : `/api/video-preview/${v.id}`, first ? {method: "POST"} : {});
      if (st !== mine || st.vp !== v) return;
      if (j.retry && !v.retry && st.vpG && st.vpG.v === v) st.vpG = null;   // tried again from the start: the line too
      Object.assign(v, {id: j.id, state: j.state, progress: j.progress, start: j.start, end: j.end, retry: !!j.retry,
                         frames: j.frames || null});
      if (j.state === "rendering" && !v.renderAt) v.renderAt = performance.now();
      if (j.state === "done") { vpLoad(v, j.url, j.parts); return; }
      // Cancelled: the same account started a preview on another screen
      // (one per account), not a failure here.
      if (j.state !== "queued" && j.state !== "rendering") {
        v.state = "error"; vpBar();
        // Stalled twice (the server's watchdog): a tap on the pane tries again.
        vpGaveUp(j.state === "cancelled" ? "Preview stopped: started on another screen."
                 : /stalled/i.test(j.error || "") ? "Preview stalled. Tap the picture to try again."
                 : /^(Couldn't read the subtitles|This audio track can't be read)/.test(j.error || "") ? j.error : null);
        return;
      }
      vpBar();
      setTimeout(() => poll(false), 400);
    } catch (err) {
      if (st === mine && st.vp === v) { v.state = "error"; vpBar(); vpGaveUp(err.status === 429 ? err.message : null); }
    }
  };
  poll(true);
}
// No video coming: a tap that's waiting for it stops, and says so.
function vpGaveUp(msg) {
  const ap = st.ap;
  if (!ap || !ap.waiting) return;
  Object.assign(ap, {waiting: false, loading: false, error: true});
  el.saveErr.textContent = msg || RENDER_FAIL;
  apSync();
}

function vpLoad(v, url, parts) {
  const vid = el.vpVid, mine = st;
  // The element is about to hold another file. If it's the player now
  // (burn-in switched mid-Preview), note where it was and stop it.
  const ap = st.ap, wasPlayer = vpIsPlayer() && apFresh();
  // (Kept on the preview: when its parts fail it's loaded again as the one
  // file, and by then the player it took over from is already dropped.)
  const resume = v.resume = wasPlayer ? {t: apT(), play: !!(ap.playing || ap.loading || ap.starting), live: !!(ap.playing || ap.paused || ap.loading || ap.starting)} : v.resume || null;
  if (vpIsPlayer()) { apDrop(ap); ap.error = true; }
  v.state = "loading";
  v.url = url;
  v.trim = null;
  const gen = v.gen = (v.gen || 0) + 1;      // a second load of the same preview (the one file, after its parts failed)
  st.vpLoaded = null;              // never map times onto it meanwhile
  vid.classList.remove("on"); vpCoverOff();
  vid.muted = true;
  vpBar();
  const ok = () => {
    vid.removeEventListener("loadeddata", ok);
    if (st !== mine || st.vp !== v || v.gen !== gen) return;
    v.state = "ready";
    st.vpLoaded = v;
    vpBar();
    v.resume = null;
    vpHandoff(v, resume);
    const t = apT();
    if (!el.vpLayer.hidden) vpFollow(t != null ? t : st.start);
  };
  vid.addEventListener("loadeddata", ok);
  vid.addEventListener("error", () => {
    if (st !== mine || v.gen !== gen) return;
    if (trying) { trimFell(v); return; }      // the parts wouldn't play: the one file
    // Never reused once it has failed, even after it loaded (with a file
    // gone from the server, after a restart or the sweep, vpEnsure would
    // keep handing back the broken one and the pane would stay dead).
    if (st.vpLoaded === v) st.vpLoaded = null;
    if (st.vp !== v) return;
    v.state = "error";
    vpBar();
    const ap = st.ap;
    if (ap && vpIsPlayer() && !ap.waiting && (ap.loading || ap.playing)) {
      Object.assign(ap, {loading: false, playing: false, error: true});
      el.saveErr.textContent = RENDER_FAIL;
      apSync();
    } else vpGaveUp();
  }, {once: true});
  // The sound trimmed at End where it can be (Trim); else the one file,
  // with the sound lead muted before End (apTail), which needs the
  // output's delay read.
  const trying = !v.fell && !isGif() && Trim.can(parts);
  if (trying) {
    const fell = err => {
      if (st !== mine || v.gen !== gen || v.fell) return;
      console.warn("preview: sound not trimmed, playing the one file:", err && err.message);
      trimFell(v);
    };
    Trim.load(vid, parts, Math.min(v.end, st.end) - v.start, () => st === mine && st.vp === v && v.gen === gen, t => { v.trim = t; }, fell)
      .catch(fell);
    return;
  }
  Trim.drop();
  if (!isGif()) SoundFallback.need();
  vid.src = url;
  vid.load();
}

// The video, loaded, becomes the player: for a tap that was waiting for it,
// or again after it was swapped for a new render (resume: where it was,
// playing or paused).
function vpHandoff(v, resume) {
  const ap = st.ap;
  if (!ap || ap.range !== curRange() || !vpCovers(v, ap.start, ap.end)) return;
  if (resume) {                          // the video was the player and got a new render
    if (resume.live) apPlay(Math.max(0, resume.t - ap.start), !resume.play);
    return;
  }
  if (ap.waiting && apFresh()) {         // a tap is waiting for it: start with the video
    const at = ap.from || 0;
    apDrop(ap);
    ap.error = true;
    apPlay(at);
  }
}

function vpBar() {
  if (!el.vpBar) return;
  const v = st.vp, busy = !!v && ["queued", "rendering", "loading"].includes(v.state) && !vpCovers(st.vpLoaded, st.start, st.end);
  el.vpBar.hidden = !busy;
  if (busy) vpGlide(v, v.state === "loading" ? 1 : v.progress || 0);
  else st.vpG = null;
  vpWaitSync();
}
// The render line glides between the server's updates instead of jumping:
// each new value is reached over about the time the last update took to
// come, starting from where the line is. It only ever heads for a value
// already reported, so it never runs ahead of the render.
function vpGlide(v, p) {
  const now = performance.now(), mine = st;
  let g = st.vpG;
  if (!g || g.v !== v) g = st.vpG = {v, shown: 0, from: 0, to: 0, t0: now, D: 450, last: now, raf: 0};
  if (p > g.to) {
    const gap = now - g.last;
    if (g.to > 0) g.D = Math.max(150, Math.min(1500, g.D * .5 + gap * .5));
    Object.assign(g, {from: g.shown, to: p, t0: now, last: now});
  }
  const paint = () => el.vpBar.style.setProperty("--p", `${(g.shown * 100).toFixed(2)}%`);
  if (Motion.reduced()) { g.shown = g.to; paint(); return; }
  if (g.raf) return;
  const step = t => {
    if (st !== mine || st.vpG !== g) return;
    const q = Math.min(1, Math.max(0, (t - g.t0) / g.D));
    g.shown = g.from + (g.to - g.from) * q;
    paint();
    g.raf = q < 1 ? requestAnimationFrame(step) : 0;
  };
  g.raf = requestAnimationFrame(step);
}

// A tap waiting for the render: the pane's frame dims under the progress
// line and the ring turns in the glyph's place, with the percentage in it
// after VP_PCT_MS. Words (in the ring's place) only for a queue or a retry;
// once shown, they stay until Preview starts or the wait ends.
function vpWaitSync() {
  if (!el.vpWait) return;
  const ap = st.ap, v = st.vp, waiting = !!(ap && ap.waiting && apFresh());
  el.tiles.classList.toggle("vpwait", waiting);
  const hidBefore = el.vpWait.hidden, ringWas = !!el.vpPlay && el.vpPlay.classList.contains("busy");
  const pct = el.vpPlay && el.vpPlay.querySelector(".vpp");
  if (!waiting) {
    el.vpWait.hidden = true; clearTimeout(st.vpWaitT); st.vpWaitT = null;
    if (el.vpPlay) el.vpPlay.classList.remove("pct");
    if (ringWas) vpPlaySync();
    return;
  }
  if (el.vpPlay && !ringWas && hidBefore) vpPlaySync();      // the tap just started waiting: the ring at once
  const now = performance.now(), p = !v ? 0 : v.state === "loading" ? 1 : v.state === "rendering" ? v.progress || 0 : 0;
  const shown = st.vpG && st.vpG.v === v ? st.vpG.shown : p;     // the number matches the line
  // Words, each only while it's true (kept up once shown, "queued" would
  // turn into "retrying" when the render begins): a retry
  // until the new render has moved; a server-side queue (not just asked
  // for: no id yet) after VP_SLOW_MS, or at once if it was already said.
  const words = v && v.retry && shown < .01 ? "Rendering preview · retrying"
    : v && v.state === "queued" && v.id != null && (!hidBefore || now - ap.waitedAt >= VP_SLOW_MS) ? "Preview queued" : "";
  const show = !!words;
  el.vpWait.hidden = !show;
  if (show !== !hidBefore) vpPlaySync();                    // the words take the ring's place, and give it back
  if (show) el.vpWait.textContent = words;
  // The number in the ring: rendering (or done, about to load), after VP_PCT_MS.
  const num = !show && !!v && (v.state === "rendering" || v.state === "loading") && now - ap.waitedAt >= VP_PCT_MS;
  if (el.vpPlay) el.vpPlay.classList.toggle("pct", num);
  if (pct) pct.textContent = num ? `${Math.min(99, Math.round(shown * 100))}%` : "";
  if (!st.vpWaitT) {
    const mine = st;
    st.vpWaitT = setTimeout(() => { if (st === mine) { st.vpWaitT = null; vpWaitSync(); } }, 250);
  }
}

// The video layer, mounted in the shown tile (under its attribution
// overlay). While a preview plays (or waits to): the player. Otherwise,
// when a render covers it, the exact frame the pane shows (paneFrame: the
// playhead, or the edge being dragged), seeked to; Plex's thumbnails (every
// ~2 s) under it otherwise.
function vpSync() {
  if (!el.vpLayer) return;
  const ap = st.ap || {}, dragging = !!(st.drag || st.ddrag || st.fdrag || st.stripDragging);
  const live = !st.unset && !dragging && !st.phHeld && apFresh() && !!(ap.playing || ap.loading || ap.starting);
  const tile = el.tileE.classList.contains("shown") ? el.tileE : el.tileS;
  const box = tile.querySelector(".tile-img");
  if (el.vpLayer.parentElement !== box) box.querySelector("img").after(el.vpLayer);
  const was = !el.vpLayer.hidden;
  const pf = live || st.unset ? null : paneFrame(), v = st.vpLoaded;
  const edge = !!pf && !!v && v.key === vpKey() && pf.t >= v.start - .02 && pf.t <= v.end + .02;
  // Playing and something else wants the pane (an edge dragged, the
  // playhead held): it stops there, quietly (no flash), the playhead kept.
  if (!live && !st.unset && vpIsPlayer() && ap.playing) {
    if (!st.phHeld) st.ph = apT();
    ap.keepPh = true; ap.quiet = true; ap.audio.pause();
  }
  st.vpEdge = edge;
  if (!edge) st.edgeWant = null;
  el.vpLayer.hidden = !(live || edge);
  if (el.vpLayer.hidden) vpCoverOff();
  el.tiles.classList.toggle("vplive", live || edge);
  capOverNow();
  if (edge) {
    el.vpVid.classList.add("on");
    vpEdgeSeek(pf.t);
  } else if (!live) {
    if (!vpIsPlayer() && !el.vpVid.paused) el.vpVid.pause();
    if (was) { el.vpVid.classList.remove("on"); vpCoverOff(); }
  } else {
    // Burn-in switched while previewing: the picture changes, so render again.
    if (st.vp && st.vp.key !== vpKey() && !apOver()) vpEnsure();
    const t = apT();
    vpFollow(t != null ? t : st.start);
  }
  vpBar();
  syncSaveFrame();
  vpPlaySync(dragging);
}

// The pane's play glyph (without it, a tap playing a preview isn't
// obvious): in the middle of the picture whenever a preview could start or
// resume and nothing is in motion (playing, a render being waited for, a
// swipe, a held playhead, an edge drag). Before the first play it stays,
// like a poster's play button; once a preview has played here, each
// showing (a pause, a finished loop, a drag released) fades out after
// play-hint, so the frame can be looked at. A tap anywhere plays (tapPane).
function vpPlayWant(dragging = !!(st.drag || st.ddrag || st.stripDragging)) {
  const ap = st.ap || {};
  return !!st.d && !st.unset && !st.d.unclippable && !(apOver() && !apFresh())
    && !ap.playing && !ap.waiting && !ap.loading && !ap.starting && !st.apScrub && !st.phHeld && !dragging;
}
// The expanded pane's progress row (Expand): the clip's own times in
// white, under the picture when there's room, else over its foot.
function xpPaneTick(box) {
  const prog = el.vpProg, vid = el.vpVid;
  if (!prog || !Expand.isOn(el.tiles)) return;
  const W = el.tiles.clientWidth, H = el.tiles.clientHeight;
  const vw = vid.videoWidth || 16, vh = vid.videoHeight || 9;
  const dh = Math.min(H, W * vh / vw);
  const below = (H + dh) / 2 + 14, over = H - below < 64;
  prog.classList.toggle("over", over);
  // Over the picture (the screen sideways): kept inside the picture's own
  // width, clear of the screen's rounded corners.
  const side = over ? Math.max(16, (W - Math.min(W, H * vw / vh)) / 2 + 16) : 16;
  Object.assign(prog.style, over ? {top: "", bottom: "14px", left: `${side}px`, right: `${side}px`}
                                 : {top: `${below}px`, bottom: "", left: "", right: ""});
  const len = Math.max(.1, st.end - st.start);
  const t = phT();
  const f = Math.max(0, Math.min(1, (t - st.start) / len));
  const fill = prog.querySelector("i");
  const w = `${(f * 100).toFixed(2)}%`;
  if (fill.style.width !== w) fill.style.width = w;
  const [a, b] = prog.querySelectorAll(".xptimes span");
  const ta = fmtTenth(f * len), tb = fmtTenth(len);
  if (a.textContent !== ta) a.textContent = ta;
  if (b.textContent !== tb) b.textContent = tb;
}
// Expand and the Check buttons: whenever there's a selection.
// Over Preview's 5 minutes, neither.
function vpXSync() {
  const on = !!st.d && !st.unset && !st.d.unclippable && !apOver();
  if (el.vpExp) {
    el.vpExp.hidden = !on;
    if (!on && Expand.isOn(el.tiles)) Expand.close();
  }
  const chOff = !!st.unset || apOver();      // like Expand: over Preview's 5 minutes nothing can play
  if (el.checks && el.checks.hidden !== chOff) {
    el.checks.hidden = chOff;
    fitLen();                              // the row's ends changed
  }
}
function vpPlaySync(dragging = !!(st.drag || st.ddrag || st.stripDragging)) {
  vpXSync();
  dSpeakOff();
  const b = el.vpPlay;
  if (!b) return;
  if (st.ap && st.ap.playing) st.played = true;
  // A tap waiting for the render: the ring in the glyph's place until
  // words show (vpWaitSync) or the preview starts.
  const ap = st.ap, busy = !dragging && !st.unset && !st.phHeld && !st.apScrub
    && !!(ap && ap.waiting && apFresh()) && !!el.vpWait && el.vpWait.hidden;
  const want = vpPlayWant(dragging) || busy, was = !b.hidden, wasBusy = b.classList.contains("busy");
  const tile = el.tileE.classList.contains("shown") ? el.tileE : el.tileS;
  const box = tile.querySelector(".tile-img");
  if (want && b.parentElement !== box) box.appendChild(b);   // on the shown tile, over its picture
  b.hidden = !want;
  b.classList.toggle("busy", busy);
  if (busy) { clearTimeout(st.playT); b.classList.remove("off"); }
  else if (wasBusy && want) { clearTimeout(st.playT); b.classList.remove("off"); }   // the wait ended (cancelled): the plain glyph, held
  if (!busy && want !== was) {
    clearTimeout(st.playT);
    b.classList.remove("off");
    // Find full screen pausing the hidden pane (or bringing it back) isn't
    // a pause by hand: no glyph shown then faded (it would flash both ways).
    // Only once something has played: before that the glyph is the tap-to-play hint and stays.
    if (want && st.played && performance.now() < (st.glyphQuiet || 0)) b.classList.add("off");
    else if (want && st.played) st.playT = setTimeout(() => { if (el.vpPlay === b) b.classList.add("off"); }, Motion.wait("play-hint"));
  }
  b.setAttribute("aria-label", busy ? "Cancel preview" : st.ap && st.ap.paused && apFresh() ? "Resume preview" : "Play preview");
}

// Seek the video to source time t for an edge frame: one seek at a time,
// the latest wanted time taken up when the previous one lands.
function vpEdgeSeek(t) {
  const v = st.vpLoaded, vid = el.vpVid;
  if (!v || !st.vpEdge) return;
  st.edgeWant = t;
  // The video is also the player: showing an edge frame moves its clock,
  // so the paused place is gone. Without this, dragging an edge back onto
  // the exact range it had (common with snap points) would count the
  // preview as current again, with the playhead where the last edge frame
  // left it, outside the selection, and play on from there.
  if (vpIsPlayer() && st.ap) st.ap.range = null;
  if (!vid.paused) vid.pause();
  if (vid.seeking) return;
  // After a stop at End the seek always goes out: the pause
  // lands a frame early, so the clock can sit within the tolerance while
  // the picture is a frame behind it; the seek puts the End frame up.
  const force = st.ap && st.ap.edgeForce;
  if (st.ap) st.ap.edgeForce = false;
  if (force || Math.abs(vid.currentTime - (t - v.start)) > .02) vpSeek(vid, t - v.start, "edge");
}

function vpFollow(t) {
  if (!el.vpLayer || el.vpLayer.hidden || t == null) return;
  const v = st.vpLoaded, vid = el.vpVid;
  if (!st.ap || !st.ap.playing) syncSaveFrame();      // paused or swiped: Save frame follows the playhead
  // The video is the player: it is the clock, nothing to keep in step.
  if (vpIsPlayer() && !st.apScrub) { vid.classList.add("on"); return; }
  // Otherwise (a swipe across the button, or a tap waiting for the
  // render): a loaded video that isn't playing shows the frame itself;
  // else the edge frame under the layer stays (stepping through Plex's
  // thumbnails instead would never match the sound).
  // (A swipe across the button shows real frames too, unless the video is
  // the player and playing: seeking it would jump the sound.)
  const ok = !!v && v.key === vpKey() && t >= v.start - .05 && t <= v.end + .05
    && !(vpIsPlayer() && st.ap.playing);
  vid.classList.toggle("on", ok);
  if (ok) {
    const vt = Math.max(0, Math.min(t - v.start, (vid.duration || 1e9) - .05));
    if (!vid.paused) vid.pause();
    if (!vid.seeking && Math.abs(vid.currentTime - vt) > .04) vpSeek(vid, vt, "follow");
  }
}

// Save frame (Clip options): the exact frame (up to 1080p, image
// subtitles drawn in when burned in, attribution as set) at the Preview
// playhead, or the edge the pane shows. Saved as a JPEG.
const fmtTenth = t => { const x = r10(t); return `${shortTime(x)}.${Math.round(x * 10) % 10}`; };
function frameTime() {
  const ap = st.ap || {};
  if (ap.playing && apFresh()) return r10(apT());
  const pf = paneFrame();
  return pf.tile === "end" ? Math.min(endFrameT(st.end), st.dur - 1) : pf.mid ? r10(pf.t) : st.start;
}
function syncSaveFrame() {
  if (!el.sfDesc) return;
  el.sfDesc.textContent = st.unset ? "" : `${fmtTenth(frameTime())} · up to 1080p`;
  el.sfBtn.disabled = !!st.unset || !!st.sfBusy;
}
async function saveFrame() {
  if (st.unset || st.sfBusy) return;
  const mine = st, t = frameTime(), p = new URLSearchParams(stillUrl(t).split("?")[1]);
  const a = attribOpts();
  if (a) { p.set("at_parts", a.parts.join(",")); p.set("at_start", st.start); }
  st.sfBusy = true;
  el.sfBtn.innerHTML = `Saving${DOTS}`;
  syncSaveFrame();
  try {
    const r = await fetch(`/api/still?${p}`, {credentials: "same-origin"});
    if (!r.ok) throw new Error(`Server error ${r.status}`);
    const blob = await r.blob();
    if (st !== mine) return;
    const ep = st.d.media_type === "episode" ? ` - ${st.d.label.split(" · ")[0]}` : "";
    const name = `${st.d.title}${ep} - ${fmtTenth(t).replace(/:/g, ".")}.jpg`.replace(/[\\/:*?"<>|]/g, "-");
    const url = URL.createObjectURL(blob), link = document.createElement("a");
    link.href = url; link.download = name;
    document.body.appendChild(link); link.click(); link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
    el.sfBtn.textContent = "✓ Saved";
    setTimeout(() => { if (st === mine && el.sfBtn) el.sfBtn.textContent = "Save"; }, 2000);
  } catch (e) {
    if (st === mine) { el.sfBtn.textContent = "Save"; el.saveErr.textContent = `Couldn't save the frame: ${e.message}`; }
  } finally {
    if (st === mine) { st.sfBusy = false; syncSaveFrame(); }
  }
}

// Dialogue mode: the line being spoken at t is marked. While swiping, the
// line playback will start in (or the next one, in a silence), kept in view.
// The wash is only there while a preview plays or the picture is swiped
// (left on after a stop, it would jump around as an edge moves and read
// as random).
function dSpeakOff() {
  if (!el.dlist || (st.ap && st.ap.playing && !st.drag && !st.ddrag && !st.fdrag) || st.phHeld) return;
  el.dlist.querySelectorAll("li.speaking").forEach(li => li.classList.remove("speaking"));
}
function dSpeak(t, scrubbing) {
  if (!scrubbing && (!(st.ap && st.ap.playing) || st.drag || st.ddrag || st.fdrag)) return;   // a paused seek's timeupdate isn't a line being said
  const D = dlgMode() && dlgData();
  if (!D || !el.dlist) return;
  let i = D.lines.findIndex(l => l.s <= t && t < l.e);
  if (i < 0 && scrubbing) i = D.lines.findIndex(l => l.s >= t && l.s < st.end);
  let hit = null;
  el.dlist.querySelectorAll("li.speaking").forEach(li => { if (+li.dataset.i !== i) li.classList.remove("speaking"); });
  if (i >= 0) { hit = el.dlist.querySelector(`li[data-i="${i}"]`); if (hit) hit.classList.add("speaking"); }
  if (hit && scrubbing) {
    const sc = el.dscroll, top = hit.offsetTop + el.dwrap.offsetTop, h = hit.offsetHeight;
    if (top < sc.scrollTop || top + h > sc.scrollTop + sc.clientHeight) sc.scrollTop = top - (sc.clientHeight - h) / 2;
  }
}

// The summary line says what comes out: `720p`,
// the size class of the output (the source's own when it's smaller than
// the pick), no ≤ (the Resolution picker keeps it: a cap).
function outRes() {
  const {width: sw = 0, height: sh = 0} = st.d.size || {};
  const R = [[480, 854], [720, 1280], [1080, 1920], [2160, 3840]], [h, w] = R.find(([x]) => x === st.res) || [st.res, 0];
  if (!sw || !sh || !w) return st.res === 2160 ? "4K" : `${st.res}p`;
  const k = Math.min(1, w / sw, h / sh), ow = sw * k, oh = sh * k;
  const c = (R.find(([y, x]) => x >= ow - 1 && y >= oh - 1) || R[R.length - 1])[0];
  return c === 2160 ? "4K" : `${c}p`;
}
function renderAdvSum() {
  if (!el.advSum || st.res == null) return;
  if (isGif()) {             // "GIF" is on the chip beside it
    const c = captionBody(), n = c ? c.length : 0;
    el.advSum.textContent = n ? `${n} caption${n === 1 ? "" : "s"}` : "No caption";
    if (el.estSum && st.end != null && !st.unset) el.estSum.textContent = estimate(st.end - st.start).size;
    defSync();
    return;
  }
  const bits = [outRes()];
  const a = audioTrack();
  if ((st.d.audio.tracks || []).length > 1 && a) bits.push(`${langName(a.lang)} audio`);
  if (burnTracks().length) {
    const code = subsOn() ? langCode(textLang(curTrack())) : "";
    bits.push(!subsOn() ? "Subtitles off" : code ? `${code} subtitles` : "Subtitles on");
  }
  if (attribOpts()) bits.push("Attribution");
  if (splitTracks()) bits.push("tracks differ");
  el.advSum.textContent = bits.join(" · ");
  if (el.estSum && st.end != null && !st.unset) el.estSum.textContent = estimate(st.end - st.start).size;
  defSync();
}

// Set as default: in Clip options, under Attribution, only while this
// clip's subtitles (on / off), resolution or attribution differ from what
// a fresh open gives. Orange text, not a boxed button, so it doesn't read as another
// action on this clip like Save frame; the grey line under it says what
// new clips would start with. One tap saves those to the gear's Editor
// settings, then the row reads "✓ Defaults updated" with Settings ›.
// Video only (a GIF's export has its own fixed rules).
function defDiff() {
  if (!st || !st.d || isGif()) return [];
  const out = [], bt = Settings.get("burnIn");
  if (curTrack() && !st.burnOffAuto) {      // Off because nothing fits the voices: not a choice to save
    const want = bt === "on" ? true : bt === "off" ? false : !!st.d.subtitles.default_on;
    if (subsOn() !== want) out.push({k: "burnIn", v: subsOn() ? "on" : "off", t: subsOn() ? "Subtitles on" : "Subtitles off"});
  }
  if (st.res != null && st.res !== Math.min(resPref(), maxRes(st.d))) out.push({k: "resDefault", v: String(st.res), t: `≤${st.res}p`});
  if (!!st.attrib !== (Settings.get("attrib") === "on")) out.push({k: "attrib", v: st.attrib ? "on" : "off", t: st.attrib ? "Attribution on" : "Attribution off"});
  return out;
}
function defSync() {
  const row = el.defRow;
  if (!row) return;
  const diff = defDiff();
  if (st.defSaved && !diff.length && !isGif()) {
    row.hidden = false;
    if (row.dataset.s !== "saved") {
      row.dataset.s = "saved";
      row.innerHTML = `<span class="opt-text"><b>✓ Defaults updated</b><a class="setdef-go" href="#/settings">Settings ›</a></span>`;
    }
    return;
  }
  st.defSaved = false;
  row.hidden = !diff.length;
  if (!diff.length) { row.dataset.s = ""; return; }
  const desc = `New clips: ${diff.map(x => x.t).join(" · ")}`;
  if (row.dataset.s !== desc) {
    row.dataset.s = desc;
    row.innerHTML = `<span class="opt-text"><button type="button" class="setdef-b" id="defBtn">Set as default</button><span>${esc(desc)}</span></span>`;
    row.querySelector("#defBtn").addEventListener("click", () => {
      for (const x of defDiff()) Settings.set(x.k, x.v);
      st.defSaved = true;
      defSync();
    });
  }
}

// Clip options: always the sheet (OptSheet), phone and wide, Video and
// GIF (a popover card with a tail like the Timeline / Dialogue card's
// reads as part of that card and disorients).
function bindOptCard() {
  el.optSum.addEventListener("click", () => { if (OptSheet.isOpen()) OptSheet.close(false, {fade: true}); else OptSheet.open(); });
  onScreen(document, "keydown", e => {
    if (e.key !== "Escape" || !OptSheet.isOpen()) return;
    if (document.querySelector("dialog.tpsheet[open]")) return;    // a picker on top closes first
    OptSheet.close(false, {fade: true});
    el.optSum.focus();
  });
}

export {
  apCheck, apPlay, apStop, apSync, apT, bindFilm, bindOptCard, bindPaneSwipe, paneFrame, phSync,
  renderAdvSum, saveFrame, syncSaveFrame, seekLanded, seekWatch, Trim, trimSettle, vpCoverLanded, vpSeek, vpSync, xpPaneTick
};
